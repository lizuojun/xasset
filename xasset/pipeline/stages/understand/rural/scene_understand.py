# xasset/pipeline/stages/understand/rural/scene_understand.py
"""understand 层 Stage —— 乡村（rural）场景：地块轮廓 + 地形起伏语义。

契约见 `xasset/pipeline/schemas/understand.py`。**与 house 共用同一套契约**：
rural 只是 region_type 的取值与 elevation 语义不同，字段完全一样
（见 docs/stage-io-contract-spec.md 0.1 节）。

## rural 与 house 的差异（量过的）

| | house | rural |
|---|-------|-------|
| region_type | living_room / bedroom …（data/house/scene.json） | farmland / orchard / village_block / threshing_ground / farmhouse / pond / barn / country_road（data/rural/scene.json） |
| elevation | 层高（low=0 → high=2.8） | **地形起伏**（数十厘米–数米）+ 建筑高度：low = 地面高程；height = 地面以上高度 → high = low + height；都缺省 → high=None（geometry 兜底） |
| 轮廓 | 房间（闭合，墙是硬边） | 地块（**可能不封闭**：田埂口 / 小路口 / 场院门）；固定边是地界 / 水渠 |

## elevation 语义（与 house 的落点差异）

`elevation` 是中性字段（契约 0.2 节）。rural 的 `low` / `high` 都是
**米制高程**（单位 m，Y 向上）：
- `low`：区域的地面高度（地形起伏：数十厘米–数米）；
- `high`：该区域顶面高度。三种给法（优先级从高到低）：
  1. ``elevation: {low, high}`` 对象 / ``high`` 字段 → 绝对高程，原样落；
  2. ``height`` → 「地面以上的高度」：``high = low + height``
     （与 house 同一换算，只是 low 本身是地形高程）；
  3. 都没有 → ``high = None``，交给 geometry 用 `data/rural/scene.json` 的
     `default_room_height`（建物高度，4.0 m）兜底。
- 地块类区域（farmland / country_road / pond …）通常只写 `low`（地面高度），
  high 保持 None，由 geometry 按 `low` 出地面。

> 与 house 的 `elevation_high_is_absolute = False` 不同：给了 high 就按
> **绝对高程**落（rural 的 `elevation_high_is_absolute = True`），不二次加
> low；给了 height 才按 low + height 换算。

## multi-body（多体块）

`data/rural/scene.json` 的 `external_groups` 列出「一个区域覆盖多个分离地块」
的 region_type（village_block / orchard）。对这些类型，scene_vector 的 room
可以写 `rings`（或 `bodies`）—— 多个环；understand 把全部环放进
`attrs["rings"]`，`boundary` 取面积最大的一环（保证 Polygon ≥3 点），
`area` 是所有环的总面积。几何仍是一个 `SceneRegion`（契约不新增字段），
由 geometry 阶段逐环拉 mesh。

## 其它场景特有信息（契约不新增字段 → 一律进 attrs）

| scene_vector 字段 | 落到 |
|---|---|
| `attrs`（dict） | `SceneRegion.attrs`（原样透传） |
| `rings` / `bodies` | `attrs["rings"]`（仅 external_groups 类型） |
| `semantics` / `features` | `SceneRegion.semantics.features`（开口 / 固定边） |

## 与 house 的关系

继承 `SceneUnderstandStage`，复用同一套 scene_vector 解析、规范化与
UnderstandOutput 契约。**不改 house 的行为**：基类对 scene_vector 的解析
对 house 完全不变（house 的 `_from_scene_vector` 仍走原逻辑），rural 只
覆盖 scene_types、`elevation_high_is_absolute = True`（给了 high 即绝对高程）
以及 `_from_scene_vector` 里的多体块 / 语义 / attrs 处理。

本事 Stage 的 scene_types 是 ["rural"]，按 scene_type 由 registry 分发。

当前支持（如实声明）
--------------------
| 输入 | 支持 |
|------|------|
| 结构化 SceneVector（region_types 词表 + 地形高程） | ✅ 直接解析 |
| 图片（航拍 / GIS 图等） | ❌ 未实现：没有针对乡村的分割器 |
"""
from __future__ import annotations

from typing import Any

from xasset.pipeline.schemas import (
    BoundaryFeature,
    ContourSemantics,
    ElevationRange,
    Polygon,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.stages.understand.interfaces import (
    ImageUnderstander,
    RegionSegmenter,
    ResultReviewer,
    StubSegmenter,
)
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
from xasset.pipeline.technique import (
    Intervention,
    InterventionSource,
)
from xasset.scene.config import SceneConfig
from xasset.tools.geometry.mesh import polygon_area
from xasset.tools.geometry.normalize import normalize_scene_vector


def _region_rings(
    room: dict,
    scene_config: SceneConfig,
    region_type: str,
) -> list[tuple[float, float]]:
    """取该 room 的全部环（多体块）；不需要 / 没有时返回空列表。

    只有 scene.json 的 ``external_groups`` 声明过的 region_type 才接受
    ``rings`` / ``bodies``；未声明的类型（house 的 room）忽略这些字段，
    保持「单环 = floor」的历史行为。
    """
    if not scene_config.is_external_group(region_type):
        return []
    raw = room.get("rings")
    if raw is None:
        raw = room.get("bodies")
    if not isinstance(raw, (list, tuple)) or not raw:
        return []
    rings: list[tuple[float, float]] = []
    for ring in raw:
        if not isinstance(ring, (list, tuple)) or len(ring) < 3:
            continue
        try:
            pts = [(float(p[0]), float(p[1])) for p in ring]
        except (TypeError, IndexError, ValueError):
            continue
        if len(set(pts)) >= 3:
            rings.append(pts)
    return rings


def _room_elevation(
    room: dict,
    constraints: dict,
) -> ElevationRange:
    """该 room 的垂直范围（rural 语义：low/high 都是高程，米）。

    - ``elevation`` 为 dict：{low, high} 直接指定（high 可为 None）；
    - ``elevation`` 为数字：等价于 elevation.high（兼容旧数据 / 简写）；
    - ``high`` 显式给了 → 直接当 ``elevation.high``（绝对高程）；
    - ``height`` 给了 → 视作「地面以上的建筑高度」：``high = low + height``
      —— 与 house 的「height 是 low 以上的高度」同一语义，数值来源仍是
      room 的字段；rural 的差异在 low 本身是地形高程（数十厘米–数米）。
    - 都没给 → high = None（由 geometry 用场景默认高度兜底）。
    """
    raw_elevation = room.get("elevation")
    lower = room.get("low")
    low = float(lower) if lower is not None else 0.0

    if isinstance(raw_elevation, dict):
        if raw_elevation.get("low") is not None:
            low = float(raw_elevation["low"])
        high = raw_elevation.get("high")
        return ElevationRange(
            low=low,
            high=float(high) if high is not None else None,
        )
    if isinstance(raw_elevation, (int, float)) and not isinstance(raw_elevation, bool):
        return ElevationRange(low=low, high=float(raw_elevation))

    if room.get("high") is not None:
        return ElevationRange(low=low, high=float(room["high"]))
    height = room.get("height")
    if height is None:
        height = constraints.get("room_height")
    if height is None:
        return ElevationRange(low=low, high=None)
    return ElevationRange(low=low, high=low + float(height))


def _room_semantics(room: dict) -> ContourSemantics:
    """从 scene_vector 的 ``semantics`` / ``features`` 构造轮廓语义。

    允许的写法：
    - ``semantics: {"features": [...]}`` 或 ``semantics: [...]``；
    - ``features: [...]``（room 顶层）。

    每个 feature 是 dict：``{kind, feature_type, id?, pts?, seg_start?,
    seg_end?, width?, connects_to?, attrs?}``；kind 必须是 opening / fixed_edge
    （契约约束，非法值会抛 ValueError —— 交给硬约束门）。
    """
    raw = room.get("semantics")
    features_raw: Any = None
    if isinstance(raw, dict):
        features_raw = raw.get("features")
    elif isinstance(raw, (list, tuple)):
        features_raw = raw
    if features_raw is None and isinstance(room.get("features"), (list, tuple)):
        features_raw = room.get("features")
    if not isinstance(features_raw, (list, tuple)):
        return ContourSemantics()

    features: list[BoundaryFeature] = []
    for idx, item in enumerate(features_raw):
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        ftype = item.get("feature_type") or ""
        if not kind or not ftype:
            continue
        pts = item.get("pts") or []
        try:
            pts2 = [(float(p[0]), float(p[1])) for p in pts]
        except (TypeError, IndexError, ValueError):
            pts2 = []
        seg_start = item.get("seg_start")
        seg_end = item.get("seg_end")
        features.append(BoundaryFeature(
            feature_id=str(item.get("feature_id") or item.get("id") or f"f_{idx}"),
            kind=str(kind),
            feature_type=str(ftype),
            pts=pts2,
            seg_start=(float(seg_start[0]), float(seg_start[1])) if seg_start else None,
            seg_end=(float(seg_end[0]), float(seg_end[1])) if seg_end else None,
            width=float(item["width"]) if item.get("width") is not None else None,
            connects_to=(
                str(item["connects_to"]) if item.get("connects_to") is not None else None
            ),
            attrs=dict(item.get("attrs") or {}),
        ))
    return ContourSemantics(features=features)


class RuralUnderstandStage(SceneUnderstandStage):
    """乡村场景的 understand：地块轮廓 + 地形高程语义。

    继承基类（复用 scene_vector 解析 / 规范化 / 契约），只覆盖
    scene_types、elevation 语义与 `_from_scene_vector` 的 rural 特化字段。
    """

    scene_types = ["rural"]

    #: rural 的 elevation.low/high 都是**米制高程**（地形起伏 + 建筑高度），
    #: 不是 house 的「height 是 low 以上的相对高度」。
    elevation_high_is_absolute = True

    def __init__(
        self,
        *,
        understander: ImageUnderstander | None = None,
        reviewer: ResultReviewer | None = None,
        segmenter: RegionSegmenter | None = None,
        simplify_tolerance_m: float = 0.05,
        orthogonalize_angle_tol_deg: float = 15.0,
        scene_config: SceneConfig | None = None,
        use_multimodal_brain: bool = True,
        interventions: list[Intervention] | None = None,
        intervention_source: InterventionSource | None = None,
    ) -> None:
        super().__init__(
            understander=understander,
            reviewer=reviewer,
            # 手：rural 默认空实现（阈值分割器只对线条户型图有效，不适用于乡村图）
            segmenter=segmenter if segmenter is not None else StubSegmenter(),
            simplify_tolerance_m=simplify_tolerance_m,
            orthogonalize_angle_tol_deg=orthogonalize_angle_tol_deg,
            scene_config=scene_config,
            use_multimodal_brain=use_multimodal_brain,
            interventions=interventions,
            intervention_source=intervention_source,
        )

    # ── 路线 0：结构化输入 ──────────────────────────────────

    def _from_scene_vector(self, inp) -> UnderstandOutput:
        """从 rural 的 scene_vector 解析（不走视觉）。

        scene_vector 形状与 house 统一：``{"rooms": [...]}``，每个 room 是一块
        地（地块 / 建筑 / 道路 / 水体）。rural 在统一形状上多支持：

        - ``rings`` / ``bodies``：多体块（见 data/rural/scene.json 的
          ``external_groups``）；
        - ``semantics`` / ``features``：轮廓语义（田埂口 / 小路口 / 地界 / 水渠）；
        - ``attrs``：场景特有信息（作物、地块类别…）；
        - ``elevation`` / ``low`` / ``high`` / ``height``：高程（见基类 docstring
          的 rural elevation 语义）。

        与 house 一致：``building_id`` / ``level`` 透传；区域顺序与输入同序。
        """
        norm = normalize_scene_vector(inp.scene_vector)
        rv = norm.scene_vector
        constraints = dict(inp.constraints or {})
        scene_config = self._resolve_scene_config(inp.scene_type)

        regions: list[SceneRegion] = []
        for idx, room in enumerate(rv.get("rooms", [])):
            floor = room.get("floor", [])
            if len(floor) < 3:
                continue
            region_type = room.get("type") or inp.region_type or ""

            rings = _region_rings(room, scene_config, region_type)
            if len(rings) > 1:
                # 多体块：boundary 取面积最大的一环（保证合法 Polygon），
                # area 是全部环的总面积，全部环进 attrs["rings"]。
                boundary_points = max(rings, key=polygon_area)
                area = sum(polygon_area(ring) for ring in rings)
            else:
                boundary_points = [tuple(p) for p in floor]
                area = polygon_area(floor)

            elevation = _room_elevation(room, constraints)

            attrs: dict[str, Any] = {}
            room_attrs = room.get("attrs")
            if isinstance(room_attrs, dict):
                attrs.update(room_attrs)
            if len(rings) > 1:
                attrs["rings"] = [[list(p) for p in ring] for ring in rings]

            regions.append(SceneRegion(
                region_id=room.get("id", f"room_{idx}"),
                region_type=region_type,
                boundary=Polygon(points=boundary_points),
                area=area,
                elevation=elevation,
                level=_level_of(room),
                building_id=_building_of(room),
                semantics=_room_semantics(room),
                attrs=attrs,
            ))

        return UnderstandOutput(
            scene_type=inp.scene_type,
            regions=regions,
            style=inp.style,
            constraints=constraints,
        )


def _level_of(room: dict) -> int:
    """房间楼层（rural 无楼层概念，缺省 0；容忍字符串数字）。"""
    value = room.get("level")
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _building_of(room: dict) -> str:
    """所属建筑（缺省 ``building_0``）。"""
    value = room.get("building_id")
    if value is None or str(value).strip() == "":
        return "building_0"
    return str(value)


__all__ = ["RuralUnderstandStage"]
