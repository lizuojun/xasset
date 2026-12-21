# xasset/pipeline/stages/geometry/urban/mesh_build.py
"""geometry 层 Stage（urban）—— 把城市/室外轮廓拉成 3D 几何。

契约见 `xasset/pipeline/schemas/geometry.py`。**与 house 共用同一套契约**：
urban 只是 region_type 的 elevation 语义与网格 role 不同，字段完全一样。

## urban 与 house 的差异（量过的）

| | house | urban |
|---|-------|-------|
| elevation | 层高：high 缺省 → 默认 2.8 | **建筑高度**：building_footprint 高；贴地区域只有地面 |
| 轮廓 | 房间（闭合，墙是硬边） | 用地 / 建筑轮廓（**可能不封闭**）；不做 house 的共享墙带 |
| 墙体 | 有厚度的共享墙带（并集+偏移） | **不生成墙带**：每个体块每条边一段竖直面；贴地区域没有竖直面 |
| 网格 role | floor / ceiling / wall_inner / wall_outer | ground（地面）/ building_top（顶）/ building_face（竖直面） |

**elevation 语义由场景配置决定，不写死在本文件**：`data/urban/scene.json`
的 ``ground_region_types`` 列出「贴地区域」（road / plaza / green_space /
parking / courtyard / water_feature / playground）——它们只有地面、不拉高度。
未配置该键的场景一律按「立体体块」处理（与 house 同）。

## 两种网格形态

1. **贴地区域**（`SceneConfig.is_ground_region_type` 为真，或 elevation.high <= low）：
   只产出 `floor`（role=``ground``，法线 +Y），**没有 ceiling、没有墙**。
   - ``floor`` 放在 elevation.low（通常是 0 —— 地面）。
   - 道路 / 广场只是平面范围，不围合、不出侧面（轮廓「可能不封闭」的落点）。
2. **立体区域**（如 building_footprint）：
   - `floor`（role=``ground``）在 low；
   - `ceiling`（role=``building_top``）在 high（缺省用 ``default_room_height``）；
   - `walls`：每条轮廓边一段竖直面（role=``building_face``），用
     ``extrude_wall`` 拉出、贴上下沿 [y_low, y_high]；**不生成 house 的
     共享墙带**（城市里建筑体块之间没有「内墙」概念）。

   > 说明：契约把「沿轮廓某条边的网格」用 `WallSegmentMesh` 表达（见
   > geometry.py 的 WallSegmentMesh docstring：「室内=墙段，城市=路缘」）。
   > 所以建筑的每个竖直面就是一个 `WallSegmentMesh`（kind=``building_face``）。

## elevation 兜底（urban 专用）

- 贴地区域：``elevation.high`` 为 None 时按 **low** 处理（只有地面）；
- 立体区域：``elevation.high`` 为 None 时用场景配置的
  ``default_room_height``（data/urban/scene.json = 15.0）兜底；
- ``high <= low``（如贴地区域 high=0）→ 只有地面，不出墙/顶；
- 多层：整体抬高 level × level_height（与 house 相同语义；urban 的 level
  通常都是 0）。

## 分组

与 house 一致：`region.level` / `region.building_id` 原样透传到
`RegionGeometry`；`SceneMesh.building_count` / `level_count` 按实际产出统计；
区域顺序与 understand 同序。

## 复用

- `xasset.tools.geometry.extrude` 的 `extrude_flat` / `extrude_wall`（与
  house 同源）；
- 本文件**不 import house 的实现类**（契约 1.1 节）；共享的小工具
  （`_submesh` / `_count_levels` / `_count_buildings` 等）在本文件里各有一份
  等价实现，避免跨场景耦合。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from xasset.pipeline.schemas import (
    GeometryOutput,
    RegionGeometry,
    SceneMesh,
    SubMesh,
    WallSegmentMesh,
)
from xasset.pipeline.schemas.understand import SceneRegion
from xasset.pipeline.stage import StageInputs
from xasset.scene.config import SceneConfig, load_scene_config
from xasset.tools.geometry.extrude import extrude_flat, extrude_wall

#: evaluate ``default_room_height`` 读不到时的兜底高度（米）。
#: data/urban/scene.json 的值为 15.0（建筑高度兜底），地面类区域不用它。
DEFAULT_URBAN_HEIGHT = 15.0

#: 网格 role（开放字符串，契约 0.2 节）
ROLE_GROUND = "ground"
ROLE_BUILDING_TOP = "building_top"
ROLE_BUILDING_FACE = "building_face"


# ── 小工具（与 house 的 mesh_build 等价，不跨场景 import）────────────────


def _count_levels(regions: list[RegionGeometry]) -> int:
    """统计楼层总数：从 0 号楼层数到最高楼层（没有几何时返回 1）。"""
    if not regions:
        return 1
    levels = {int(r.level) for r in regions}
    return max(1, max(levels) + 1)


def _count_buildings(regions: list[RegionGeometry]) -> int:
    """统计建筑数量：不同 building_id 的个数（没有几何时返回 1）。"""
    if not regions:
        return 1
    return max(1, len({r.building_id for r in regions}))


def _load_default_room_height(scene_type: str) -> float:
    """从 data/<scene>/scene.json 读取 `default_room_height`（读不到用兜底）。

    场景知识外置（见 docs/workflow.md）：代码里不硬编码具体数值。
    读配置失败（无配置文件 / 键不存在 / 非正数）不能影响 mesh 构建。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return DEFAULT_URBAN_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return DEFAULT_URBAN_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_URBAN_HEIGHT
    try:
        value = float(raw.get("default_room_height"))
    except (TypeError, ValueError):
        return DEFAULT_URBAN_HEIGHT
    return value if value > 0 else DEFAULT_URBAN_HEIGHT


def _submesh(role: str, region_id: str, mesh: dict) -> SubMesh | None:
    """把 extrude 工具返回的网格字典包成契约里的 SubMesh。

    vertices 为空（退化多边形 / 零长边）时返回 None，不产出空壳网格。
    """
    vertices = mesh.get("vertices") or []
    if not vertices:
        return None
    return SubMesh(
        role=role,
        region_id=region_id,
        vertices=[tuple(v) for v in vertices],
        normals=[tuple(n) for n in (mesh.get("normals") or [])],
        uvs=[tuple(u) for u in (mesh.get("uvs") or [])],
        faces=[tuple(f) for f in (mesh.get("faces") or [])],
    )


# ── elevation 语义（urban 专用）──────────────────────────────────────────


@dataclass(frozen=True)
class _UrbanElevationPolicy:
    """elevation 的 urban 语义策略（贴地区域 / 立体区域的兜底高度）。

    由 ``SceneConfig`` 派生：贴地区域名单来自 data/urban/scene.json 的
    ``ground_region_types``，**不硬编码任何 region_type 名**。
    """

    default_height: float
    level_height: float
    scene_config: SceneConfig

    def is_ground(self, region_type: str) -> bool:
        return self.scene_config.is_ground_region_type(region_type)

    def resolve(self, region: SceneRegion) -> tuple[float, float, float, bool]:
        """(base_y, y_low, y_high, is_ground)。

        - 贴地区域且 elevation.high=None → y_high = y_low（没有高度）；
        - 立体区域且 elevation.high=None → y_high = y_low + default_height；
        - 其余 → y_high = elevation.high + base_y；
        - 多层：整体抬高 level × level_height（与 house 同语义）。
        """
        level = int(region.level)
        base_y = float(level) * float(self.level_height)
        y_low = float(region.elevation.low or 0.0) + base_y
        is_ground = self.is_ground(region.region_type)
        high = region.elevation.high
        if high is None:
            y_high = y_low if is_ground else y_low + self.default_height
        else:
            y_high = float(high) + base_y
        return base_y, y_low, y_high, is_ground


def _region_y_range(
    region: SceneRegion,
    *,
    default_height: float,
    level_height: float,
    scene_config: SceneConfig,
) -> tuple[float, float, float, bool]:
    """该区域的垂直范围 (base_y, y_low, y_high, is_ground)。

    是 `_UrbanElevationPolicy.resolve` 的模块级便捷入口（同一套语义）。
    """
    return _UrbanElevationPolicy(
        default_height=float(default_height),
        level_height=float(level_height),
        scene_config=scene_config,
    ).resolve(region)


# ── 区域几何 ────────────────────────────────────────────────────────────


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_URBAN_HEIGHT,
    level_height: float = DEFAULT_URBAN_HEIGHT,
    scene_config: SceneConfig | None = None,
) -> RegionGeometry | None:
    """把单个 urban 区域拉成 RegionGeometry；轮廓退化返回 None。

    - 贴地区域 / 零高度：只出 floor（role=``ground``），不出墙/顶；
    - 立体区域：floor + ceiling（``building_top``）+ 每条边一个竖直面
      （``WallSegmentMesh``，kind=``building_face``，贴上下沿 [y_low, y_high]）；
    - 分组：`region.level` / `region.building_id` 原样透传。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    cfg = scene_config or SceneConfig(scene="urban")
    policy = _UrbanElevationPolicy(
        default_height=float(default_height),
        level_height=float(level_height),
        scene_config=cfg,
    )
    level = int(region.level)
    base_y, y_low, y_high, is_ground = policy.resolve(region)

    floor_mesh = extrude_flat(points, y_low, up=True)
    floor = _submesh(ROLE_GROUND, region.region_id, floor_mesh)
    if floor is None:
        return None

    geometry = RegionGeometry(
        region_id=region.region_id,
        floor=floor,
        level=level,
        building_id=str(region.building_id),
        level_base_y=base_y,
    )

    # 贴地（道路/广场/绿地…）或零高度：只有地面，没有墙/顶。
    if is_ground or y_high <= y_low:
        return geometry

    ceiling_mesh = extrude_flat(points, y_high, up=False)
    ceiling = _submesh(ROLE_BUILDING_TOP, region.region_id, ceiling_mesh)
    if ceiling is None:
        # 顶面退化（三角形剖分失败）：不产出顶面，也不产出竖直面，
        # 避免「有墙无顶」的破面体块。
        return geometry
    geometry.ceiling = ceiling

    # 体块的每个竖直面：轮廓每条边一段，法线=平面外法线（离开轮廓内部）。
    walls: list[WallSegmentMesh] = []
    n = len(points)
    for i in range(n):
        p0 = points[i]
        p1 = points[(i + 1) % n]
        face = _submesh(
            ROLE_BUILDING_FACE,
            region.region_id,
            extrude_wall(p0, p1, y_low, y_high),
        )
        if face is None:
            continue  # 零长边不产出
        walls.append(WallSegmentMesh(
            edge_index=i,
            submeshes=[face],
            kind=ROLE_BUILDING_FACE,
            building_id=str(region.building_id),
            level=level,
        ))
    geometry.walls = walls
    return geometry


# ── Stage ───────────────────────────────────────────────────────────────


class UrbanMeshBuildStage:
    """geometry 层 Stage（urban）—— 轮廓 → 3D 体块 / 地面。"""

    name = "mesh_build_urban"
    layer = "geometry"
    scene_types = ["urban"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(
        self,
        wall_thickness: float = 0.2,
        orchestrator=None,
        level_height: float | None = None,
        scene_config: SceneConfig | None = None,
    ) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator
        if level_height is not None:
            level_height = float(level_height)
            if level_height <= 0:
                raise ValueError(f"level_height 必须为正数（米），得到 {level_height}")
        self._level_height = level_height
        self._scene_config = scene_config

    def _resolve_scene_config(self, scene_type: str) -> SceneConfig:
        if self._scene_config is not None:
            return self._scene_config
        try:
            return load_scene_config(scene_type)
        except FileNotFoundError:
            return SceneConfig(scene=scene_type)

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        scene_config = self._resolve_scene_config(understand.scene_type)
        default_height = _load_default_room_height(understand.scene_type)
        level_height = (
            self._level_height
            if self._level_height is not None
            else default_height
        )

        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(
                region,
                default_height=default_height,
                level_height=level_height,
                scene_config=scene_config,
            )
            if geometry is not None:
                regions.append(geometry)

        return GeometryOutput(
            scene_type=understand.scene_type,
            scene_mesh=SceneMesh(
                regions=regions,
                level_count=_count_levels(regions),
                building_count=_count_buildings(regions),
                level_height=level_height,
                # urban 没有房间级共享墙带；体块的竖直面挂在
                # RegionGeometry.walls 上（每条轮廓边一段）。
                walls=[],
            ),
            wall_thickness=self._wall_thickness,
            attrs={
                "default_room_height": default_height,
                "ground_region_types": sorted(scene_config.ground_region_types),
            },
        )


__all__ = ["UrbanMeshBuildStage", "build_region_geometry"]
