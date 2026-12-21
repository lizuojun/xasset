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

import math
from typing import Any

from xasset.pipeline.schemas import (
    ContourSemantics,
    ElevationRange,
    Polygon,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.calibration import Calibrator
from xasset.pipeline.stages.understand.contracts import (
    RegionHint,
    RegionMask,
    ReviewResult,
    SemanticPrior,
    empty_prior,
)
from xasset.pipeline.stages.understand.corrections import (
    RegionView,
    StructuredCorrection,
    parse_correction,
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
        unsupported_reason: str | None = None,
    ) -> None:
        self.masks = masks
        self.prior = prior
        self.scale = scale
        self.image_height_px = image_height_px
        # 能力校验未通过的原因（分割器不支持这种输入类型时）
        self.unsupported_reason = unsupported_reason
        # 用户的纠正记录（"最高级大脑"的介入）
        self.user_corrections: list[tuple[str, str]] = []
        # 已理解并应用的结构化纠正（LLM 解析后的结果，落到 SceneRegion 上）
        self.corrections: list[StructuredCorrection] = []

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

    #: elevation.high 是否是**绝对高度**（而不是相对 low 的高度）。
    #: house：层高 2.8 = low(0) 以上的高度；mountain 的 elevation 语义是
    #: **海拔跨度**（可直接写绝对海拔），由子类覆盖。
    elevation_high_is_absolute: bool = False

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

        # 复核：同样跟 use_multimodal_brain 开关走
        if reviewer is not None:
            self._reviewer = reviewer
        elif use_multimodal_brain:
            from xasset.pipeline.stages.understand.multimodal import (
                MultimodalReviewer,
            )
            self._reviewer = MultimodalReviewer()
        else:
            self._reviewer = StubReviewer()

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
            output = self._from_scene_vector(inp)
            # 用户纠正同样要对结构化路线生效（原来只接了图片路线）
            return self._apply_corrections_to_output(output, inp)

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
        # **用户显式指定的优先**；没指定则交给大脑（LLM 看图的 image_kind）判。
        # 为什么不能"默认 drawing"：室内输入也可能是彩图/照片/草图，
        # 不指定的情况下硬当线条图 → 阈值分割器会静默出错。
        user_input_kind = inp.constraints.get("input_kind")
        image = inp.image_url
        image_hpx = _image_height_px(image)
        image_stats = _image_stats(image)

        # 用户纠正的三种入口统一收集（见 `_intervention_list_for`）：
        #   SceneUnderstandStage(interventions=[...])
        #   PipelineInput.constraints["user_instruction"]
        #   intervention_source 回调
        initial = self._intervention_list_for(inp)

        def _resolve_input_kind(prior) -> str:
            """输入类型：用户指定 > LLM 判断 > 未知。

            大脑的 image_kind 是 line_art/color_plan/photo；
            与 input_kind 的 drawing/color_plan/photo 词表不同，要映射。
            """
            if user_input_kind:
                return str(user_input_kind)
            kind = getattr(prior, "image_kind", "") or ""
            return _to_input_kind(kind)

        technique = Technique(
            name="understand",
            produce=lambda seed: self.produce_prior(image, inp),
            execute=lambda prior, seed: self.sketch(
                image, inp, prior,
                input_kind=_resolve_input_kind(prior),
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

        实现分两步：

        1. **记录**：所有纠正都进 `Sketch.user_corrections`（便于追溯），
           不论是什么阶段、有没有目标；
        2. **解析**：自然语言 → `StructuredCorrection`
           （见 `corrections.parse_correction`，目标指代 + 类型归一化都交给 LLM），
           再应用：

           | 目标对象 | 应用方式 |
           |---------|---------|
           | `_Sketch` | 记到匹配的 mask 的 `hint_region_type`（按 mask 位置对 `region_N`） |
           | `UnderstandOutput` | **直接改 `SceneRegion.region_type`** |

        **降级**：LLM 不可用 / 解析不了 / 没有可应用的目标 →
        什么都不改，原有结果保留（纠正失败不应让流程崩）。
        """
        # 1. 有明确 override → 直接替换（跳过 LLM）
        if intervention.override is not None:
            return intervention.override

        instruction = (intervention.instruction or "").strip()
        if not instruction:
            return target

        # 2. 先记录（所有阶段的纠正都留痕）
        if isinstance(target, _Sketch):
            target.user_corrections.append(
                (intervention.target_id or "*", instruction)
            )

        # 3. 解析 + 应用（只在 AFTER_EXECUTE 阶段动结果；别的阶段只留痕）
        if stage is not TechniqueStage.AFTER_EXECUTE:
            return target

        correction = self._parse_intervention(intervention, target)
        if correction is None or not correction.ok:
            # 解析不了 / 对不上号 → 保留原结果
            return target

        return self._apply_correction(target, correction, intervention)

    # ── 纠正解析与应用 ────────────────────────────────────────

    def _parse_intervention(
        self,
        intervention: Intervention,
        target: Any,
    ) -> StructuredCorrection | None:
        """把一条介入解析成 `StructuredCorrection`。

        目标对象是 `_Sketch` → 用 mask 的几何描述（area / 位置）给 LLM 看；
        是 `UnderstandOutput` → 用区域的描述。
        """
        if isinstance(target, _Sketch):
            regions = self._sketch_region_views(target)
        else:
            regions = list(getattr(target, "regions", []) or [])

        if not regions:
            # 还没有区域可改（如分割器没产出）→ 无从解析
            return None

        return parse_correction(
            intervention.instruction,
            regions,
            scene_config=self._scene_config,
            target_id=intervention.target_id,
        )

    @staticmethod
    def _sketch_region_views(sketch: _Sketch) -> list:
        """把 sketch 的 mask 转成给 LLM 看的区域描述（`RegionView`）。

        mask 只有像素，没有"面积"和"米制位置"——用像素统计近似：
        像素面积、mask 中心（相对整图归一化）。这样 LLM 的"那块最大的"
        才能对上号。

        **编号必须和 `_sketch_to_regions` 一致**：那里按 `enumerate(sketch.masks)`
        的**原始下标**生成 `region_{idx}`（空 mask 会跳过但占着编号），
        所以这里也用原始下标，不能先过滤再编号 —— 否则会错位一格。

        注意：这里只是**描述**用的视图，不参与几何。
        """
        masks = list(sketch.masks)
        if not masks:
            return []

        # 只对非空 mask 算中心；空 mask 给 (0.5, 0.5)，但保留原始编号
        non_empty = [(i, m) for i, m in enumerate(masks) if m.mask]
        centers = _mask_centers([m for _, m in non_empty])
        center_by_idx = {
            i: (centers[k] if k < len(centers) else (0.5, 0.5))
            for k, (i, _) in enumerate(non_empty)
        }

        views = []
        for idx, m in enumerate(masks):
            if not m.mask:
                continue
            cx, cz = center_by_idx.get(idx, (0.5, 0.5))
            views.append(RegionView(
                f"region_{idx}",
                region_type=m.hint_region_type or "",
                # 面积用像素数近似（LLM 只需要相对大小；真米制面积落地后才有）
                area=_mask_pixel_area(m.mask),
                center=(cx, cz),
            ))
        return views

    def _apply_correction(
        self,
        target: Any,
        correction: StructuredCorrection,
        intervention: Intervention,
    ) -> Any:
        """把 `StructuredCorrection` 应用到目标对象上。

        - `_Sketch`：改对应 mask 的 `hint_region_type`（落地时写进 region_type），
          同时记录到 `sketch.corrections`；
        - `UnderstandOutput`：**直接改对应 SceneRegion.region_type**。

        只改现有字段的取值（`region_type`），不新增/不改契约字段。
        """
        if isinstance(target, _Sketch):
            for idx, rm in enumerate(target.masks):
                if f"region_{idx}" == correction.target:
                    rm.hint_region_type = correction.value
                    break
            target.corrections.append(correction)
            return target

        # UnderstandOutput 路线（如 scene_vector 输入）
        for region in getattr(target, "regions", []) or []:
            if getattr(region, "region_id", None) == correction.target:
                region.region_type = correction.value
                break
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
        """手在先验指导下分割，产出速写。

        **能力校验**：分割器先声明自己支持哪类输入（`supported_kinds`），
        不匹配就**明确拒绝**，而不是硬切出垃圾结果。

        实测教训：阈值分割器对黑白户型图有效，
        但喂它彩图/照片/卫星图会产出一堆噪声区域（静默出错）。
        「空结果 + 明确原因」比「错结果」安全。
        """
        # ── 能力校验：这个分割器支持这种输入吗？──
        supported = getattr(self._segmenter, "supported_kinds", None)
        if supported and input_kind not in supported:
            # 不匹配 → 不走分割，直接返回空速写（校准会看到 0 区域）
            return _Sketch(
                masks=[],
                prior=prior,
                scale=None,
                image_height_px=image_height_px,
                unsupported_reason=(
                    f"分割器 {type(self._segmenter).__name__} 不支持输入类型 "
                    f"'{input_kind}'（支持的: {list(supported)}）"
                ),
            )

        masks = self._segmenter.segment(
            image, prior=prior, input_kind=input_kind
        )
        # 把大脑的类型猜测分配到具体 mask 上
        masks = self._assign_types(masks, prior)
        scale = self._scene_scale(masks, self._resolve_scene_config(inp.scene_type))
        return _Sketch(
            masks=masks,
            prior=prior,
            scale=scale,
            image_height_px=image_height_px,
        )

    # ── 大脑的类型 → 具体区域 ────────────────────────────────

    @staticmethod
    def _assign_types(
        masks: list[RegionMask],
        prior: SemanticPrior,
    ) -> list[RegionMask]:
        """把大脑给的区域提示，按空间位置分配到具体 mask 上。

        **这是"大脑指导手"的真正落点**：大脑说"左上角是厨房"，
        我们就把最靠左上那个 mask 标成 kitchen。

        做法（刻意保守）：
        1. 忽略无法解析方位的提示（大脑常给"中下部偏左"这类模糊描述）
        2. 按解析出的象限给每个 mask 算分
        3. **只在高置信匹配时才赋值**——宁可留空，也不错标

        为什么不要求数量一致：
        LLM 的计数本身不可靠（官方承认"约数"），
        强行按序号配对会把类型错位到别的房间上。
        """
        if not masks or not prior.region_hints:
            return masks

        # 解析每个 hint 的方位
        parsed: list[tuple[RegionHint, tuple[float, float]]] = []
        for h in prior.region_hints:
            pos = _parse_location(h.location)
            if pos is not None:
                parsed.append((h, pos))

        if not parsed:
            return masks

        # 计算每个 mask 在整图中的相对中心（0~1）
        centers = _mask_centers(masks)
        if not centers:
            return masks

        used: set[int] = set()
        for hint, (hx, hz) in parsed:
            if not hint.region_type:
                continue

            # 找方位最接近且未被占用的 mask
            best_idx, best_d = -1, 1e9
            for idx, (mx, mz) in enumerate(centers):
                if idx in used:
                    continue
                d = math.hypot(mx - hx, mz - hz)
                if d < best_d:
                    best_idx, best_d = idx, d

            # **保守门限**：距离太远说明方位对不上，不赋值
            # 0.35 ≈ 整图对角线的 1/4，再远就是瞎配
            if best_idx >= 0 and best_d < 0.35:
                masks[best_idx].hint_region_type = hint.region_type
                used.add(best_idx)

        return masks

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
        """把手的分割结果落地成米制多边形（确定性几何）。

        分组字段：图片路线没有逐区域采集 level / building_id 的可靠来源
        （阈值分割器只知道自己切了几块，不知道"这是哪栋楼"），所以这里
        **一律落在默认值**（level=0 / building_id="building_0"），与单层
        单房契约一致。多建筑的图片输入由更上游的分组器（或分段调用本阶段）
        负责，不在这里瞎猜。
        """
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
            # 已解析并应用的纠正（LLM 理解后的结构化结果，不在 = 没生效）
            "applied_corrections": [
                {
                    "target": c.target,
                    "operation": c.operation,
                    "value": c.value,
                    "reason": c.reason,
                }
                for c in (sketch.corrections if sketch else [])
            ],
            # 能力校验未通过的原因（分割器不支持这种输入）
            "unsupported_reason": getattr(sketch, "unsupported_reason", None),
        }
        # ── 尺度信息（支撑像素↔米制换算，IoU 评估与叠加渲染都要用）──
        # 之前只留在 Stage 内部，外部渲染只能靠估算凑一个 ppm —— 会让叠加图失真。
        if sketch is not None and sketch.scale is not None:
            output.attrs["scale"] = {
                "pixels_per_meter": sketch.scale.pixels_per_meter,
                "image_height_px": sketch.image_height_px,
            }
        if image_height_px := (sketch.image_height_px if sketch else None):
            output.attrs["image_height_px"] = int(image_height_px)
        return output

    # ── 用户纠正：落到产物（结构化输入路线也要生效）──────────

    def _intervention_list_for(self, inp) -> list[Intervention]:
        """收集本次运行生效的介入列表。

        三个入口合并（顺序：显式 interventions → 回调 → constraints 里的
        user_instruction）：
        - ``SceneUnderstandStage(interventions=[...])``
        - ``PipelineInput.constraints["user_instruction"]``
        - ``intervention_source`` 回调（每个介入点询问一次，这里只问
          ``AFTER_EXECUTE`` 这一种 —— 这是纠正"结果"的介入点）
        """
        items: list[Intervention] = list(self._initial_interventions)

        user_hint = (inp.constraints or {}).get("user_instruction")
        if user_hint:
            items.append(Intervention(
                stage=TechniqueStage.AFTER_EXECUTE,
                instruction=str(user_hint),
            ))

        if self._intervention_source is not None:
            try:
                iv = self._intervention_source(TechniqueStage.AFTER_EXECUTE)
            except Exception:
                iv = None
            if iv is not None:
                items.append(iv)
        return items

    def _apply_corrections_to_output(
        self,
        output: UnderstandOutput,
        inp,
    ) -> UnderstandOutput:
        """把用户纠正应用到已经有 `regions` 的 UnderstandOutput 上。

        图片路线的介入已经由技法（`apply_user_correction`）在 sketch 上应用；
        这里负责**结构化输入路线**（scene_vector —— 不走技法）以及任何
        "产物已成型"之后仍然生效的纠正。

        降级：LLM 不可用 / 解析不了 → 什么都不改，原有结果保留。
        """
        applied: list[StructuredCorrection] = []
        for iv in self._intervention_list_for(inp):
            if iv.override is not None:
                continue
            instruction = (iv.instruction or "").strip()
            if not instruction:
                continue

            correction = parse_correction(
                instruction,
                output.regions,
                scene_config=self._scene_config,
                target_id=iv.target_id,
            )
            if correction is None or not correction.ok:
                continue

            for region in output.regions:
                if region.region_id == correction.target:
                    region.region_type = correction.value
                    break
            applied.append(correction)

        if applied:
            trace = output.attrs.setdefault("technique_trace", {})
            trace.setdefault("user_corrections", [])
            trace["user_corrections"] = list(trace["user_corrections"]) + [
                (c.target or "*", c.instruction) for c in applied
            ]
            trace["applied_corrections"] = list(
                trace.get("applied_corrections", [])
            ) + [
                {
                    "target": c.target,
                    "operation": c.operation,
                    "value": c.value,
                    "reason": c.reason,
                }
                for c in applied
            ]
        return output

    # ── 尺度推断 ────────────────────────────────────────────

    def _scene_scale(
        self,
        masks: list[RegionMask],
        scene_config: SceneConfig,
    ) -> ScaleInfo | None:
        """推断整个场景共用的像素→米尺度。

        **必须共用**：各区域各算各的会抹平大小差异。

        取最大区域、用**"该场景最大区域的典型面积"**反推。
        大区域统计更稳，而且"最大那块大概多大"比"某类房间多大"更抗错。

        **为什么不按 region_type 查典型面积**：
        类型来自 LLM 的**猜测**（它会认错房间）。一旦用错的类型去定全局尺度，
        整个场景被缩放，所有区域都跟着错。
        实测过：把最大区域误标成 hallway 后，整体面积缩了 3 倍多，
        连硬约束都开始报"厨房面积不足"。

        **所以类型只做标签，不参与几何**。

        局限：这仍是估算，不是测量。真正可靠要靠参照物（如标准门宽）。
        """
        if not masks:
            return None
        largest = max(masks, key=lambda m: _mask_pixel_area(m.mask), default=None)
        if largest is None or not largest.mask:
            return None
        px = _mask_pixel_area(largest.mask)
        if px <= 0:
            return None

        # 用"最大区域"的期望面积，**忽略类型**
        return infer_scale_from_area(
            px_area=px,
            expected_area_m2=scene_config.largest_region_area(),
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
        """从 SceneVector 解析（不走视觉）。

        每个 room 支持的分组字段（都可缺省 → 单层单房默认值）：

        - ``building_id``：所属建筑（缺省 ``"building_0"``）；
        - ``level``：楼层序号（缺省 0 = 首层）。

        同一份 scene_vector 里可以混入多个建筑的 rooms —— 每个房间按自己的
        ``building_id`` / ``level`` 落成 SceneRegion，下游 geometry 按
        building_id 分组建 mesh。
        """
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
            low = float(room.get("low", 0.0) or 0.0)
            # height 写进 elevation.high（几何阶段读的是 elevation），
            # 不再用 SceneRegion(height=...) 这个不存在的字段传。
            height = room.get("height") or constraints.get("room_height")
            if self.elevation_high_is_absolute:
                # 绝对高度语义（mountain 海拔）：换算绝对上界
                high = _absolute_high(room, low, height)
            elif height is None:
                high = float(room["high"]) if room.get("high") is not None else None
            else:
                # 相对高度语义（house 层高）：height 是 low 以上的高度。
                high = low + float(height)
            regions.append(SceneRegion(
                region_id=room.get("id", f"room_{idx}"),
                region_type=room.get("type") or inp.region_type or "",
                boundary=Polygon(points=[tuple(p) for p in floor]),
                area=polygon_area(floor),
                elevation=ElevationRange(low=low, high=high),
                level=_room_level(room),
                building_id=_room_building_id(room),
                semantics=ContourSemantics(),
            ))

        return UnderstandOutput(
            scene_type=inp.scene_type,
            regions=regions,
            style=inp.style,
            constraints=constraints,
        )


# ── 辅助 ────────────────────────────────────────────────────────────────

def _absolute_high(room: dict, low: float, height) -> float | None:
    """绝对高度语义（mountain 海拔）下的 elevation.high：

    - 显式 ``high`` 优先（绝对海拔）；
    - 其次 ``height``（同字段名，但 mountain 下语义是绝对海拔）；
    - 都没有 → None（交由子类按 scene.json 的兜底高差补）。
    """
    if room.get("high") is not None:
        return float(room["high"])
    if height is not None:
        return float(height)
    return None

def _room_level(room: dict) -> int:
    """取 room 的楼层序号（缺省 0 = 首层）。

    容忍字符串数字（``"1"``）与 None；解析不了回落到 0，不阻断流程。
    """
    value = room.get("level")
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _room_building_id(room: dict) -> str:
    """取 room 的所属建筑（缺省 ``"building_0"``，单栋默认）。"""
    value = room.get("building_id")
    if value is None or str(value).strip() == "":
        return "building_0"
    return str(value)


def _mask_pixel_area(mask: list[list[bool]]) -> float:
    return float(sum(1 for row in mask for v in row if v))


def _mask_centers(
    masks: list[RegionMask],
) -> list[tuple[float, float]]:
    """每个 mask 的质心，归一化到整图的 [0,1] × [0,1]。

    用所有 mask 的包围盒做参照系，这样不依赖图像实际尺寸。
    """
    if not masks:
        return []

    boxes = []
    for m in masks:
        ys = [i for i, row in enumerate(m.mask) for v in row if v]
        xs = [j for row in m.mask for j, v in enumerate(row) if v]
        if not ys or not xs:
            boxes.append(None)
            continue
        ox, oy = m.origin_px
        boxes.append((
            min(xs) + ox, max(xs) + ox,
            min(ys) + oy, max(ys) + oy,
        ))

    valid = [b for b in boxes if b is not None]
    if not valid:
        return []

    x0 = min(b[0] for b in valid)
    x1 = max(b[1] for b in valid)
    y0 = min(b[2] for b in valid)
    y1 = max(b[3] for b in valid)
    w = max(x1 - x0, 1)
    h = max(y1 - y0, 1)

    centers = []
    for b in boxes:
        if b is None:
            centers.append((0.5, 0.5))
        else:
            cx = ((b[0] + b[1]) / 2 - x0) / w
            # 图像 y 向下，转成"上=0"的直觉坐标
            cy = ((b[2] + b[3]) / 2 - y0) / h
            centers.append((cx, cy))
    return centers


#: 方位词 → 归一化位置（x: 左0→右1, y: 上0→下1）
_LOCATION_WORDS = {
    "左上": (0.2, 0.2), "左上方": (0.2, 0.2), "左上角": (0.2, 0.2),
    "右上": (0.8, 0.2), "右上方": (0.8, 0.2), "右上角": (0.8, 0.2),
    "左下": (0.2, 0.8), "左下方": (0.2, 0.8), "左下角": (0.2, 0.8),
    "右下": (0.8, 0.8), "右下方": (0.8, 0.8), "右下角": (0.8, 0.8),
    "中央": (0.5, 0.5), "中间": (0.5, 0.5), "中心": (0.5, 0.5),
    "中上部": (0.5, 0.25), "中下部": (0.5, 0.75),
    "左侧": (0.2, 0.5), "左边": (0.2, 0.5),
    "右侧": (0.8, 0.5), "右边": (0.8, 0.5),
    "上方": (0.5, 0.2), "上部": (0.5, 0.2),
    "下方": (0.5, 0.8), "下部": (0.5, 0.8),
}


def _parse_location(text: str) -> tuple[float, float] | None:
    """把自然语言方位解析成归一化坐标。

    **刻意保守**：只在能明确匹配时才返回，否则返回 None。
    宁可少标，也不要把类型错配到别的房间上。
    """
    if not text:
        return None
    t = text.strip()

    # 精确词优先
    if t in _LOCATION_WORDS:
        return _LOCATION_WORDS[t]

    # 包含词（"中下部偏左" 里含有 "中下部"）
    # 从长到短匹配，避免 "左侧" 抢了 "左上"
    for word in sorted(_LOCATION_WORDS, key=len, reverse=True):
        if word in t:
            return _LOCATION_WORDS[word]

    return None


#: LLM 的 image_kind 词表 → 我们 input_kind 的词表。
#: 大脑说 "line_art"，分割器认 "drawing" —— 两者词不同，要映射。
_IMAGE_KIND_TO_INPUT_KIND = {
    "line_art": "drawing",
    "color_plan": "color_plan",
    "photo": "photo",
    "sketch": "sketch",
    "concept": "concept",      # 概念图
    "concept_art": "concept",
}


def _to_input_kind(image_kind: str) -> str:
    """把 LLM 的 image_kind 映射成 input_kind。

    **映射不上返回空字符串**——那样能力校验会拒绝（没有分割器支持空类型），
    比"默认成 drawing"安全（默认成 drawing 会把彩图当线条图硬切）。
    """
    if not image_kind:
        return ""
    return _IMAGE_KIND_TO_INPUT_KIND.get(image_kind.strip().lower(), "")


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
