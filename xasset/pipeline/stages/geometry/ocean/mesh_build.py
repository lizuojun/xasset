# xasset/pipeline/stages/geometry/ocean/mesh_build.py
"""geometry 层 Stage —— 轮廓阶段：把海域轮廓拉成 3D 几何（ocean 海洋）。

契约见 `xasset/pipeline/schemas/geometry.py`。

与 house 的差别（**符号是核心**）
---------------------------------
house 的区域是「房间」，把轮廓沿竖直方向拉成**带墙带 + 顶板**的封闭体，
`elevation = (0, 2.8)` 是层高。ocean 的区域是**海域分区**（深海 / 浅滩 /
礁盘 / 航道 / 岸线 / 岛屿），`elevation` 是**水深**，水下为负：

    契约 ElevationRange 注释：  ocean | -120 | 0 | 水深（水下为负）

所以：

| | house | ocean |
|---|-------|-------|
| y 轴 | 0 以上为正（层高） | 0 是海平面，**水下为负** |
| floor | y = elevation.low（房间地面） | y = elevation.low（**海底**，常为负） |
| ceiling | y = elevation.high（天花板） | 水面 = elevation.high（通常 0；high=None 也按海平面 0，不造海平面以上的面） |
| 墙 | 房间共享墙带（有厚度） | 区域边界的竖直**界壁**（侧壁，零厚度），不含共享墙带 |

网格 role（契约 geometry.py 注释：海洋 = ``water_plane`` / ``seabed``）：
本实现水面取 ``water_surface``（水面，与契约注释的 ``water_plane`` 同义），
海底取 ``seabed``：

- ``seabed``（RegionGeometry.floor）：海底面，y = elevation.low，法线 +Y（朝上）。
- ``water_surface``（RegionGeometry.ceiling）：水面，y = elevation.high
  （通常是 0 = 海平面），法线 −Y（朝下，从水面上方看）。
  ``high=None``（开阔水域「无明确上界」）按 0.0（海平面）落地（见下）。
- ``seabed_face``（RegionGeometry.walls，每条轮廓边一段）：区域边界从海底
  拉到水面的竖直界壁，用 `extrude_wall(p0, p1, y_low, y_high)`。

y 取值范围小结
--------------
- 海底 = ``elevation.low``（负值，如 -120 表示 120m 深）；
- 水面 = ``elevation.high``（通常 0 = 海平面）；
- ``elevation.high`` 为 None（契约：无明确上界，如开阔水域）→ 按 **0.0（海平面）**
  落地：ocean 的 elevation 是水深，high 的语义就是海平面 0（见契约
  ElevationRange 注释 ``ocean | -120 | 0 | 水深（水下为负）``）。即「开阔水域」
  在水面上方没有可拉的东西，水面仍是 0，不凭空造高度。
- 若 ``high <= low``（如水深为 0 的岸线/水面区域）→ 只有海底面，不出水面/界壁。
- ``data/ocean/scene.json`` 的 ``default_room_height``（50m）**不参与 y 计算**：
  它是「水面之上开口」的兜底高度语义（配置注释首句），在 ocean 里没有对应的
  geometry 用法；stage 的 attrs 里记下来（``default_room_height``）供下游
  （layout / surface / stylize）参考。

退化输入
--------
- 轮廓 < 3 点 / 面积为零 → `extrude_flat` 返回空，返回 None（不产出空壳）；
- ``y_high <= y_low``（如水深为 0 的岸线/水面区域）→ 只有海底面，不出水面/界壁。

分组：`level` / `building_id` 原样透传（海洋里无实际意义），`level_base_y` = 0
（顶点已按绝对 y 摆放，不按楼层叠加）。

复用
----
`tools/geometry/extrude` 的 `extrude_flat` / `extrude_wall`（与 house 同源）；
不 import house 的实现类（契约 1.1 节）；共享小工具（`_submesh` / `_count_*`
等）在本文件里各有一份等价实现，避免跨场景耦合。
"""
from __future__ import annotations

import json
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

#: data/ocean/scene.json 的 `default_room_height` 读不到时的兜底（米）。
#: 注意：ocean 的 y 完全由 elevation.low/high 决定，这个值**不参与 y 计算**，
#: 只记进 stage attrs（语义是「水面之上开口」的兜底高度）。
DEFAULT_OCEAN_HEIGHT = 50.0


def _count_levels(regions: list[RegionGeometry]) -> int:
    """统计楼层总数：从 0 号楼层数到最高楼层（没有几何时返回 1）。

    海洋没有楼层概念，通常全是 level=0 → 返回 1（契约默认值）。
    """
    if not regions:
        return 1
    levels = {int(r.level) for r in regions}
    return max(1, max(levels) + 1)


def _count_buildings(regions: list[RegionGeometry]) -> int:
    """统计「建筑」数：不同 building_id 的个数（没有几何时返回 1）。"""
    if not regions:
        return 1
    return max(1, len({r.building_id for r in regions}))


def _load_default_ocean_height(scene_type: str) -> float:
    """从 data/<scene>/scene.json 读取 `default_room_height`（读不到用兜底）。

    场景知识外置（见 docs/workflow.md）：代码里不硬编码具体数值。
    读配置失败（无配置文件 / 键不存在 / 非正数）不能影响 mesh 构建。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return DEFAULT_OCEAN_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return DEFAULT_OCEAN_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        value = float(raw.get("default_room_height"))
    except (OSError, ValueError, TypeError):
        return DEFAULT_OCEAN_HEIGHT
    return value if value > 0 else DEFAULT_OCEAN_HEIGHT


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


def _region_y_range(region: SceneRegion) -> tuple[float, float]:
    """该区域的垂直范围 (y_low, y_high) —— **水深语义（水下为负）**。

    - ``y_low`` = 海底 = elevation.low（负值，如 -120）；
    - ``y_high`` = 水面/上界 = elevation.high；``high=None``（无明确上界，如
      开阔水域）按 **0.0（海平面）** 落地。

    为什么 high=None 取 0：ocean 的 elevation 是水深（契约 ElevationRange 注释
    ``ocean | -120 | 0 | 水深（水下为负）``，high 的语义就是海平面 0）。
    所以「从海底往上兜底 50m」这个说法对 ocean 不成立——兜底高度不是水深，
    真正的「兜底高度」是水面以上的开口（开阔水域水面之上没有东西可拉）。
    """
    y_low = float(region.elevation.low or 0.0)
    if region.elevation.high is None:
        return y_low, 0.0
    return y_low, float(region.elevation.high)


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_OCEAN_HEIGHT,
    scene_config: SceneConfig | None = None,
) -> RegionGeometry | None:
    """把单个海域分区拉成 RegionGeometry；轮廓退化返回 None。

    - ``seabed``（floor）：y = elevation.low（海底，负值），法线 +Y；
    - ``water_surface``（ceiling）：y = elevation.high（水面，通常 0），
      法线 −Y；``y_high <= y_low``（如水深为 0 的岸线/水面）时不出；
    - ``walls``：每条轮廓边一段 `WallSegmentMesh`（kind=``seabed_face``，
      role=``seabed_face``），用 `extrude_wall(p0, p1, y_low, y_high)` 从海底
      拉到水面；不生成 house 的共享墙带（海域之间没有「内墙」概念）。
    - ``level`` / ``building_id`` 原样透传；``level_base_y`` = 0.0。
    - ``default_height`` 当前不参与 y 计算（ocean 的 y 完全由 elevation 的
      低/高决定）；保留参数是为了与 house 的 `build_region_geometry` 签名对齐，
      并作为「水面之上开口」的语义占位——见 `_region_y_range` 的说明。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    y_low, y_high = _region_y_range(region)

    seabed_mesh = extrude_flat(points, y_low, up=True)
    seabed = _submesh("seabed", region.region_id, seabed_mesh)
    if seabed is None:
        return None

    geometry = RegionGeometry(
        region_id=region.region_id,
        floor=seabed,
        level=int(region.level),
        building_id=str(region.building_id),
        level_base_y=0.0,
    )

    # 退化（水深为 0：y_high <= y_low）：只有海底面，不出水面 / 界壁。
    if y_high <= y_low:
        return geometry

    # 水面（ceiling 槽位）：法线朝下（从水面上方看）。海平面通常是 0。
    water_mesh = extrude_flat(points, y_high, up=False)
    geometry.ceiling = _submesh("water_surface", region.region_id, water_mesh)

    # 区域边界的竖直界壁：每条轮廓边一段，从海底（y_low）拉到水面（y_high）。
    walls: list[WallSegmentMesh] = []
    n = len(points)
    for i in range(n):
        p0 = points[i]
        p1 = points[(i + 1) % n]
        face = _submesh(
            "seabed_face",
            region.region_id,
            extrude_wall(p0, p1, y_low, y_high),
        )
        if face is None:
            continue  # 零长边不产出
        walls.append(WallSegmentMesh(
            edge_index=i,
            submeshes=[face],
            kind="seabed_face",
            building_id=str(region.building_id),
            level=int(region.level),
        ))
    geometry.walls = walls
    return geometry


class OceanMeshBuildStage:
    """海洋场景的 geometry：海域轮廓 → 海底面 + 水面 + 边界竖直界壁。"""

    name = "mesh_build_ocean"
    layer = "geometry"
    scene_types = ["ocean"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(
        self,
        wall_thickness: float = 0.2,
        orchestrator=None,
        scene_config: SceneConfig | None = None,
    ) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator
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
        default_height = _load_default_ocean_height(understand.scene_type)

        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(
                region,
                default_height=default_height,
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
                level_height=default_height,
                walls=[],   # 海洋没有房间级共享墙带；界壁挂在 RegionGeometry.walls
            ),
            wall_thickness=self._wall_thickness,
            attrs={
                "default_room_height": default_height,
                "elevation_semantics": "depth_below_sea_level",
            },
        )


__all__ = ["OceanMeshBuildStage", "build_region_geometry"]
