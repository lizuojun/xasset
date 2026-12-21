# xasset/pipeline/stages/geometry/house/mesh_build.py
"""geometry 层 Stage —— 轮廓阶段：把 2D 轮廓线拉成 3D 几何（house）。

契约见 xasset/pipeline/schemas/geometry.py。

输入：understand 产出的每个区域（SceneRegion，含 boundary 多边形 + elevation）。
输出：每个区域一个 RegionGeometry：

    floor    水平面（法线 +Y），位于 elevation.low
    ceiling  水平面（法线 −Y），位于 elevation.high
    walls    每条轮廓边一段 WallSegmentMesh{edge_index}，墙面竖直、
             法线朝外（离开房间内部）

底层算法在 tools/geometry/extrude.py（耳切三角剖分复用 mesh.ear_cut_triangulation）。

高度来源
--------
取 `region.elevation`（low/high）。understand 的 SceneRegion 目前没有显式
高度字段，high 可能为 None —— 此时「无明确上界」按 house 的默认层高兜底
（见 DEFAULT_ROOM_HEIGHT）。不同场景的 elevation 语义见 schemas/understand.py。

分组（同层多房 / 多建筑）
--------------------------
understand 的 SceneRegion 带 `level`（楼层，0=首层）与 `building_id`
（所属建筑）两个分组字段，这里**原样透传**到 RegionGeometry：

- 每栋建筑的房间各自成一段几何（`RegionGeometry.building_id` 区分）；
- SceneMesh 的 `building_count` / `level_count` 按实际产出的几何统计：
  建筑数 = 不同 building_id 的个数，楼层数 = 不同 level 的个数（上限 +
  起点：从 0 号楼层数到最高楼层，首层缺失也计 1 层）；
- 没有任何几何产出时两个计数都按 1（契约默认值，兼容单层单房）。

区域顺序保持不变（与 understand 的 regions 同序），重排/摆放属于下游。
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
from xasset.scene.config import load_scene_config
from xasset.tools.geometry.extrude import extrude_flat, extrude_wall

#: understand / 用户约束都没给高度时的兜底层高（米）。
#: 真实户型统计里层高常见 2.4~2.8m；也可在 data/house/scene.json 里
#: 配置 `default_room_height` 覆盖。
DEFAULT_ROOM_HEIGHT = 2.8


def _count_levels(regions: list[RegionGeometry]) -> int:
    """统计楼层总数：从 0 号楼层数到最高楼层（首层缺失也计 1 层）。

    只为「多建筑同层」时各楼层的房间都在，`level_count` = 不同 level 数；
    将来多层场景里 level 不连续（例如只有 2 层）也能给出「到顶层为止的
    层数」。没有任何几何时返回 1（契约默认值）。
    """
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
    """尝试从 data/<scene>/scene.json 读取 default_room_height，读不到用兜底值。

    场景知识外置（见 docs/workflow.md）：代码里不硬编码具体数值，但
    读配置失败（无配置文件 / 键不存在）不能影响 mesh 构建。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return DEFAULT_ROOM_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return DEFAULT_ROOM_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_ROOM_HEIGHT
    value = raw.get("default_room_height")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT_ROOM_HEIGHT
    return value if value > 0 else DEFAULT_ROOM_HEIGHT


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


def _level_base_y(level: int, level_height: float) -> float:
    """第 N 层的底面绝对高度 = N × 层高。"""
    return float(level) * float(level_height)


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_ROOM_HEIGHT,
    level_height: float = DEFAULT_ROOM_HEIGHT,
) -> RegionGeometry | None:
    """把单个区域拉成 RegionGeometry；轮廓退化（<3 点 / 面积为零）返回 None。

    高度：elevation.high 为 None 时用 default_height 兜底；
    elevation.high <= elevation.low（高度为零的退化体）时只出 floor，不出墙/顶。
     multilayer：本层所有顶点整体抬高 level × level_height（第 N 层底面 = N × 层高）。
    分组：`region.level` / `region.building_id` 原样透传到 RegionGeometry
    （缺省即单层单房：0 / "building_0"）。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    level = int(region.level)
    base_y = _level_base_y(level, level_height)

    y_low = float(region.elevation.low or 0.0) + base_y
    y_high = region.elevation.high
    if y_high is None:
        y_high = y_low + default_height
    else:
        y_high = float(y_high) + base_y

    floor_mesh = extrude_flat(points, y_low, up=True)
    floor = _submesh("floor", region.region_id, floor_mesh)
    if floor is None:
        return None

    geometry = RegionGeometry(
        region_id=region.region_id,
        floor=floor,
        level=level,
        building_id=str(region.building_id),
        level_base_y=base_y,
    )

    # 高度退化（零层高）：只有地板，不是错误
    if y_high <= y_low:
        return geometry

    ceiling_mesh = extrude_flat(points, y_high, up=False)
    geometry.ceiling = _submesh("ceiling", region.region_id, ceiling_mesh)

    walls: list[WallSegmentMesh] = []
    n = len(points)
    for edge_index in range(n):
        p0 = points[edge_index]
        p1 = points[(edge_index + 1) % n]
        wall = _submesh(
            "wall_inner",
            region.region_id,
            extrude_wall(p0, p1, y_low, y_high),
        )
        if wall is None:
            continue  # 零长边（去重后不应出现）不产出墙段
        walls.append(WallSegmentMesh(edge_index=edge_index, submeshes=[wall]))
    geometry.walls = walls
    return geometry


class MeshBuildStage:
    name = "mesh_build"
    layer = "geometry"
    scene_types = ["house"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(
        self,
        wall_thickness: float = 0.2,
        orchestrator=None,
        level_height: float | None = None,
    ) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator
        if level_height is not None:
            level_height = float(level_height)
            if level_height <= 0:
                raise ValueError(f"level_height 必须为正数（米），得到 {level_height}")
        self._level_height = level_height

    def _resolve_level_height(self, default_height: float) -> float:
        """层高：显式参数优先，否则跟随场景配置的兜底层高。"""
        return self._level_height if self._level_height is not None else default_height

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        default_height = _load_default_room_height(understand.scene_type)
        level_height = self._resolve_level_height(default_height)

        # 同层多个房子：每个区域都独立成 mesh，建筑/楼层归属由
        # RegionGeometry 的 building_id / level 透传（来自 understand）。
        # 区域互不依赖（不合并、不裁剪），所以多建筑只是「多了几组区域」，
        # 不需要按建筑分叉处理。
        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(
                region,
                default_height=default_height,
                level_height=level_height,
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
            ),
            wall_thickness=self._wall_thickness,
            attrs={"default_room_height": default_height},
        )
