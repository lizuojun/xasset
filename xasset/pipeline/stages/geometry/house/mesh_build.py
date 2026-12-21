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


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_ROOM_HEIGHT,
) -> RegionGeometry | None:
    """把单个区域拉成 RegionGeometry；轮廓退化（<3 点 / 面积为零）返回 None。

    高度：elevation.high 为 None 时用 default_height 兜底；
    elevation.high <= elevation.low（高度为零的退化体）时只出 floor，不出墙/顶。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    y_low = float(region.elevation.low or 0.0)
    y_high = region.elevation.high
    if y_high is None:
        y_high = y_low + default_height
    else:
        y_high = float(y_high)

    floor_mesh = extrude_flat(points, y_low, up=True)
    floor = _submesh("floor", region.region_id, floor_mesh)
    if floor is None:
        return None

    geometry = RegionGeometry(region_id=region.region_id, floor=floor)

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

    def __init__(self, wall_thickness: float = 0.2, orchestrator=None) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        default_height = _load_default_room_height(understand.scene_type)

        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(region, default_height=default_height)
            if geometry is not None:
                regions.append(geometry)

        return GeometryOutput(
            scene_type=understand.scene_type,
            scene_mesh=SceneMesh(regions=regions),
            wall_thickness=self._wall_thickness,
            attrs={"default_room_height": default_height},
        )
