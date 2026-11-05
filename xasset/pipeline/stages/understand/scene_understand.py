# xasset/pipeline/stages/understand/scene_understand.py
"""understand 层 Stage —— 轮廓阶段。

契约见 `pipeline/schemas/understand.py`。
视觉路线见 `docs/stages/understand-vision-route.md`。

## Artist 形状：大脑 × 手 × 技法

本 Stage 完整实现了"每一个步骤每一个层次互相加强"：

```
    ┌────────────────────────────────────────────────┐
    │ ① 大脑（ImageUnderstander）                     │
    │    看整张图 → 语义先验：                         │
    │    "这是户型图、大概 7 个房间、左侧是厨房"          │
    └────────────────┬───────────────────────────────┘
                     ↓ 指导
    ┌────────────────────────────────────────────────┐
    │ ② 手（RegionSegmenter）                         │
    │    在先验指导下精确分割 → mask[]                  │
    └────────────────┬───────────────────────────────┘
                     ↓
    ┌────────────────────────────────────────────────┐
    │ ③ 几何后处理（tools/geometry，确定性）            │
    │    mask → 轮廓 → 简化 → 正交化 → 米制多边形        │
    └────────────────┬───────────────────────────────┘
                     ↓
    ┌────────────────────────────────────────────────┐
    │ ④ 三源校准（calibration + Technique）            │
    │    LLM先验 vs 像素统计 vs 算法输出                │
    └────────────────┬───────────────────────────────┘
                     ↓ 不一致 → 让大脑重出先验，再迭代
    ┌────────────────────────────────────────────────┐
    │ ⑤ 大脑复核（ResultReviewer）                     │
    │    看轮廓叠加图 → 指出"这块把墙吃进去了"            │
    └────────────────────────────────────────────────┘
```

迭代与收敛由通用「技法」（`pipeline/technique.py`）负责，
本 Stage 只提供三个钩子——**技法不是每个 Stage 重写一遍的流程**。

## 能力边界（必须明确）

| 输入 | 当前支持 |
|------|---------|
| 黑白线条户型图 | ✅ 阈值分割可用 |
| 彩色图纸 | ❌ 需换分割器 |
| 实景照片 | ❌ 需换分割器（SAM 类） |
| 结构化 SceneVector | ✅ 直接解析 |
"""
from __future__ import annotations

from typing import Any

from xasset.pipeline.schemas import (
    ContourSemantics,
    Polygon,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.calibration import Calibrator
from xasset.pipeline.stages.understand.contracts import (
    RegionMask,
    ReviewResult,
    SemanticPrior,
    empty_prior,
)
from xasset.pipeline.stages.understand.interfaces import (
    ImageUnderstander,
    RegionSegmenter,
    ResultReviewer,
    StubReviewer,
    StubSegmenter,
    StubUnderstander,
)
from xasset.pipeline.technique import (
    Intervention,
    InterventionSource,
    Outcome,
    Stage as TechniqueStage,
    Technique,
    TechniqueResult,
)
from xasset.scene.config import SceneConfig, load_scene_config
from xasset.tools.constraint import understand_hard_constraints
from xasset.tools.geometry.contour import (
    ScaleInfo,
    infer_scale_from_area,
    mask_to_polygon,
)
from xasset.tools.geometry.mesh import polygon_area
from xasset.tools.geometry.normalize import normalize_scene_vector


class _Sketch:
    """「速写」—— 手在当前先验指导下的中间产物。

    刻意与最终 SceneRegion 分开：
    - Sketch：粗分割结果（还没落地成几何）
    - SceneRegion：落地后带多边形与面积的产物

    这样回拉时可以改 Sketch，而不是改已落地的产物。
    """

    def __init__(
        self,
        masks: list[RegionMask],
        prior: SemanticPrior,
        *,
        scale: ScaleInfo | None = None,
        image_height_px: int | None = None,
    ) -> None:
        self.masks = masks
        self.prior = prior
        self.scale = scale
        self.image_height_px = image_height_px
        # 用户的纠正记录（"最高级大脑"的介入）
        self.user_corrections: list[tuple[str, str]] = []

    def __repr__(self) -> str:
        return (
            f"Sketch({len(self.masks)} masks, "
            f"prior={self.prior.hints_summary()}, "
            f"corrections={len(self.user_corrections)})"
        )


class SceneUnderstandStage:
    name = "scene_understand"
    layer = "understand"
    scene_types = ["*"]
    requires: list[str] = []
    output_type = UnderstandOutput

    #: 技法迭代上限。1 = 单次求解（当前），2+ = 真正迭代
    max_iterations: int = 1

    def __init__(
        self,
        *,
        # 大脑
        understander: ImageUnderstander | None = None,
        reviewer: ResultReviewer | None = None,
        # 手
        segmenter: RegionSegmenter | None = None,
        # 几何参数（约束侧，确定性）
        simplify_tolerance_m: float = 0.05,
        orthogonalize_angle_tol_deg: float = 15.0,
        scene_config: SceneConfig | None = None,
        use_threshold_segmenter: bool = True,
        # 是否启用多模态大脑（默认启用；LLM 不可用时自动降级为空先验）
        use_multimodal_brain: bool = True,
        # 用户介入（最高级大脑）
        interventions: list[Intervention] | None = None,
        intervention_source: InterventionSource | None = None,
    ) -> None:
        # 大脑：默认用多模态 LLM（不可用时内部降级为空先验）
        if understander is not None:
            self._understander = understander
        elif use_multimodal_brain:
            from xasset.pipeline.stages.understand.multimodal import (
                MultimodalUnderstander,
            )
            self._understander = MultimodalUnderstander()
        else:
            self._understander = StubUnderstander()

        self._reviewer = reviewer or StubReviewer()

        # 手（默认阈值分割，对线条图纸有效）
        if segmenter is not None:
            self._segmenter = segmenter
        elif use_threshold_segmenter:
            from xasset.pipeline.stages.understand.segmenters import (
                ThresholdRegionSegmenter,
            )
            self._segmenter = ThresholdRegionSegmenter()
        else:
            self._segmenter = StubSegmenter()

        # 几何参数
        self._simplify_tol = simplify_tolerance_m
        self._ortho_tol = orthogonalize_angle_tol_deg

        # 约束侧校验门
        self._hard_constraints = understand_hard_constraints()
        self._calibrator = Calibrator()
        self._scene_config = scene_config

        # 用户介入
        self._initial_interventions = list(interventions or [])
        self._intervention_source = intervention_source

    # ── Stage 入口 ──────────────────────────────────────────

    def run(self, inputs: StageInputs) -> UnderstandOutput:
        inp = inputs.pipeline_input

        # 路线 0：结构化输入，不走视觉
        if inp.scene_vector:
            return self._from_scene_vector(inp)

        # 路线 1：图片输入，走完整 Artist 技法
        if inp.image_url or inp.input_type in ("image", "concept_art"):
            return self._from_image(inp)

        return UnderstandOutput(
            scene_type=inp.scene_type,
            style=inp.style,
            regions=[],
        )

    # ── 图片路线：用通用技法编排 ─────────────────────────────

    def _from_image(self, inp) -> UnderstandOutput:
        """图片 → 轮廓，走「先验 → 执行 → 校准 → 复核」，支持用户随时介入。"""
        input_kind = inp.constraints.get("input_kind", "drawing")
        image = inp.image_url
        image_hpx = _image_height_px(image)
        image_stats = _image_stats(image)

        # 用户可以通过 PipelineInput.constraints 传指令（最简路径）
        initial = list(self._initial_interventions)
        user_hint = inp.constraints.get("user_instruction")
        if user_hint:
            initial.append(Intervention(
                stage=TechniqueStage.AFTER_PRODUCE,
                instruction=str(user_hint),
            ))

        technique = Technique(
            name="understand",
            produce=lambda seed: self.produce_prior(image, inp),
            execute=lambda prior, seed: self.sketch(
                image, inp, prior,
                input_kind=input_kind,
                image_height_px=image_hpx,
            ),
            calibrate=lambda prior, sketch: self.calibrate(
                prior, sketch, image_stats=image_stats
            ),
            review=lambda sketch, seed: self.review_output(
                image, sketch, inp, image_hpx
            ),
            max_iterations=self.max_iterations,
            # 用户介入
            initial_interventions=initial,
            intervention_source=self._intervention_source,
            apply_intervention=self.apply_user_correction,
        )

        result: TechniqueResult = technique.run(seed=image)
        return self._finalize(result, inp)

    # ── 用户介入：最高级大脑的纠正 ───────────────────────────

    def apply_user_correction(
        self,
        target: Any,
        intervention: Intervention,
        stage: TechniqueStage,
    ) -> Any:
        """把用户的自然语言纠正应用到当前对象上。

        这是"用户随时可以调整 LLM 说法"的落点：

        - 在 `AFTER_PRODUCE` 阶段 → 修正先验（"不是 7 间，是 6 间"）
        - 在 `AFTER_EXECUTE` 阶段 → 修正具体区域（"这块是餐厅不是客厅"）
        - 在 `AFTER_CALIBRATE` 阶段 → 由技法清空误判

        **当前实现**：支持 `override` 直接替换；
        自然语言指令的记录进 `attrs`，等接入 LLM 后再解析成结构化修正。
        """
        # 1. 有明确 override → 直接替换
        if intervention.override is not None:
            return intervention.override

        # 2. 针对具体区域的自然语言纠正
        if stage is TechniqueStage.AFTER_EXECUTE and intervention.target_id:
            if isinstance(target, _Sketch):
                # 用户说"这块是餐厅" → 记在对应 mask 的提示类型上
                for rm in target.masks:
                    if getattr(rm, "_user_target", None) == intervention.target_id:
                        rm.hint_region_type = intervention.instruction
                        break
                target.user_corrections = getattr(target, "user_corrections", [])
                target.user_corrections.append(
                    (intervention.target_id, intervention.instruction)
                )
            return target

        # 3. 记下来（将来交给 LLM 解析成结构化修正）
        if isinstance(target, _Sketch):
            target.user_corrections = getattr(target, "user_corrections", [])
            target.user_corrections.append(
                (intervention.target_id or "*", intervention.instruction)
            )
        return target

    # ── 技法钩子 ① 大脑：出先验 ─────────────────────────────

    def produce_prior(self, image: Any, inp) -> SemanticPrior:
        """让大脑看整张图，产出语义先验。

        当前 `StubUnderstander` 返回空先验——**没有指导**。
        接入多模态后，这里会返回"大概 7 个房间、左侧厨房"这样的先验，
        校准时就能据此发现"算法只分出 5 块"。
        """
        try:
            return self._understander.understand(image, scene_type=inp.scene_type)
        except Exception:
            # 大脑不可用不应阻断流程——降级为无先验
            return empty_prior()

    # ── 技法钩子 ② 手：精确执行 ─────────────────────────────

    def sketch(
        self,
        image: Any,
        inp,
        prior: SemanticPrior,
        *,
        input_kind: str,
        image_height_px: int | None,
    ) -> _Sketch:
        """手在先验指导下分割，产出速写。"""
        masks = self._segmenter.segment(
            image, prior=prior, input_kind=input_kind
        )
        scale = self._scene_scale(masks, self._resolve_scene_config(inp.scene_type))
        return _Sketch(
            masks=masks,
            prior=prior,
            scale=scale,
            image_height_px=image_height_px,
        )

    # ── 技法钩子 ③ 校准 ────────────────────────────────────

    def calibrate(
        self,
        prior: SemanticPrior,
        sketch: _Sketch,
        *,
        image_stats: dict | None,
    ) -> list[str]:
        """三源互校：先验 / 像素统计 / 算法输出。

        这里**只发现问题，不修**——修由技法驱动下一轮。
        """
        report = self._calibrator.calibrate(
            prior=prior,
            region_count=len(sketch.masks),
            image_stats=image_stats,
        )
        return [d.message for d in report.critical]

    # ── 技法钩子 ④ 大脑复核 ────────────────────────────────

    def review_output(
        self,
        image: Any,
        sketch: _Sketch,
        inp,
        image_height_px: int | None,
    ) -> list[str] | None:
        """让大脑看落地的结果，指出问题。

        当前 `StubReviewer` 一律通过。
        接入多模态后能发现"这块把墙吃进去了"这类算法自己不知道的问题。
        """
        regions = self._sketch_to_regions(sketch, inp, image_height_px)
        try:
            review: ReviewResult = self._reviewer.review(
                image, regions, scene_type=inp.scene_type
            )
        except Exception:
            return None
        return review.issues if not review.overall_ok else None

    # ── 落地：速写 → SceneRegion ────────────────────────────

    def _sketch_to_regions(
        self,
        sketch: _Sketch,
        inp,
        image_height_px: int | None,
    ) -> list[SceneRegion]:
        """把手的分割结果落地成米制多边形（确定性几何）。"""
        do_ortho = inp.constraints.get("input_kind", "drawing") == "drawing"
        regions: list[SceneRegion] = []

        for idx, rm in enumerate(sketch.masks):
            if not rm.mask:
                continue
            scale = sketch.scale
            if scale is None:
                continue

            # 统一坐标系：所有区域共享整图左下角作为原点
            origin = (image_height_px, 0) if image_height_px is not None else rm.origin_px

            contour = mask_to_polygon(
                rm.mask,
                scale,
                simplify_tolerance_m=self._simplify_tol,
                orthogonalize_result=do_ortho,
                angle_tolerance_deg=self._ortho_tol,
                origin_px=origin,
                mask_offset_px=rm.origin_px,
            )
            if len(contour.polygon) < 3:
                continue

            regions.append(SceneRegion(
                region_id=f"region_{idx}",
                region_type=rm.hint_region_type or "",
                boundary=Polygon(points=contour.polygon),
                area=contour.area_m2,
                semantics=ContourSemantics(),
            ))
        return regions

    def _finalize(self, result: TechniqueResult, inp) -> UnderstandOutput:
        """把技法结果转成阶段产物。"""
        sketch: _Sketch | None = (
            result.iterations[-1].output if result.iterations else None
        )
        regions = (
            self._sketch_to_regions(sketch, inp, sketch.image_height_px)
            if sketch else []
        )

        # 硬约束校验（强制，无例外）
        output = UnderstandOutput(
            scene_type=inp.scene_type,
            regions=regions,
            style=inp.style,
            constraints=dict(inp.constraints or {}),
        )
        check = self._hard_constraints.validate(None, output)
        if not check.ok and result.outcome is Outcome.CONVERGED:
            # 硬约束才是真正的"不合法"，覆盖技法的收敛判断
            result.outcome = Outcome.MAX_ITERATIONS
            result.remaining_issues = check.reasons

        # 技法轨迹放进产物（便于调试，不影响下游）
        output.attrs["technique_trace"] = {
            "outcome": result.outcome.value,
            "iterations": result.iteration_count,
            "issues": result.remaining_issues[:5],
            # 用户介入（最高级大脑）记录
            "interventions": result.interventions_applied,
            "user_corrections": (
                list(sketch.user_corrections) if sketch else []
            ),
        }
        return output

    # ── 尺度推断 ────────────────────────────────────────────

    def _scene_scale(
        self,
        masks: list[RegionMask],
        scene_config: SceneConfig,
    ) -> ScaleInfo | None:
        """推断整个场景共用的像素→米尺度。

        **必须共用**：各区域各算各的会抹平大小差异。
        取最大区域用其典型面积反推（大区域统计更稳）。

        局限：这是估算，不是测量。真正可靠要靠参照物（如标准门宽）。
        """
        if not masks:
            return None
        largest = max(masks, key=lambda m: _mask_pixel_area(m.mask), default=None)
        if largest is None or not largest.mask:
            return None
        px = _mask_pixel_area(largest.mask)
        if px <= 0:
            return None
        return infer_scale_from_area(
            px_area=px,
            expected_area_m2=scene_config.typical_area(
                largest.hint_region_type or ""
            ),
        )

    def _resolve_scene_config(self, scene_type: str) -> SceneConfig:
        if self._scene_config is not None:
            return self._scene_config
        try:
            return load_scene_config(scene_type)
        except FileNotFoundError:
            return SceneConfig(scene=scene_type)

    # ── 路线 0：结构化输入 ──────────────────────────────────

    def _from_scene_vector(self, inp) -> UnderstandOutput:
        """从 SceneVector 解析（不走视觉）。"""
        norm = normalize_scene_vector(inp.scene_vector)
        rv = norm.scene_vector
        constraints = dict(inp.constraints or {})

        if norm.excluded_room_ids:
            constraints["_excluded_room_ids"] = norm.excluded_room_ids
        if norm.excluded_opening_ids:
            constraints["_excluded_opening_ids"] = norm.excluded_opening_ids

        regions: list[SceneRegion] = []
        for idx, room in enumerate(rv.get("rooms", [])):
            floor = room.get("floor", [])
            if len(floor) < 3:
                continue
            regions.append(SceneRegion(
                region_id=room.get("id", f"room_{idx}"),
                region_type=room.get("type") or inp.region_type or "",
                boundary=Polygon(points=[tuple(p) for p in floor]),
                area=polygon_area(floor),
                height=room.get("height") or constraints.get("room_height"),
                semantics=ContourSemantics(),
            ))

        return UnderstandOutput(
            scene_type=inp.scene_type,
            regions=regions,
            style=inp.style,
            constraints=constraints,
        )


# ── 辅助 ────────────────────────────────────────────────────────────────

def _mask_pixel_area(mask: list[list[bool]]) -> float:
    return float(sum(1 for row in mask for v in row if v))


def _image_height_px(image) -> int | None:
    """取图片高度（像素）。"""
    try:
        from pathlib import Path

        if isinstance(image, (str, Path)):
            from PIL import Image
            with Image.open(image) as im:
                return im.size[1]
    except Exception:
        pass
    return None


def _image_stats(image) -> dict | None:
    """原图像统计 —— 三源校准的"像素"那一源。"""
    try:
        from pathlib import Path

        if not isinstance(image, (str, Path)):
            return None
        from xasset.tools.io import image_to_mask, mask_stats

        mask = image_to_mask(image, threshold=200, invert=True)
        stats = mask_stats(mask)
        return {"foreground_ratio": stats["ratio"], "total_px": stats["total"]}
    except Exception:
        return None
