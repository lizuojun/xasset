# xasset/pipeline/stages/geometry/mountain/mesh_build.py
"""geometry 层 Stage —— 轮廓阶段：把 2D 轮廓拉成 3D 几何（mountain 山林）。

契约见 `xasset/pipeline/schemas/geometry.py`。

与 house 的差别
---------------
house 的区域是「房间」，把轮廓沿竖直方向拉成**带墙带 + 顶板**的封闭体。
mountain 的区域是**山地自然类别**（山脊 / 林块 / 草坡 / 溪谷 / 溪流 /
林间空地 / 崖壁），没有墙，边界是渐变的。所以这里**不生成墙**，
每个区域只产出：

- ``terrain``（RegionGeometry.floor）：区域底面上的地形面
  （法线 +Y，位于 elevation.low）。契约里 floor 就是「区域底面」，
  山地叫 terrain —— role 是开放字符串（见 schemas/geometry.py）。
- ``ceiling``（可选）：只给**单个崖壁 / 山脊**这类四面陡立的区域
  （见 `_CLOSED_TOP_TYPES`），其余自然区域没有顶板（没有天花板的户外）。
- ``walls``：空 —— 自然边界不拉竖直墙。

海拔语义
--------
mountain 的 elevation 是**海拔跨度**（low / high 都是绝对海拔，米）。
所以地形面就直接放在 ``elevation.low``（例如 900m 的山脊底面在 y=900），
不需要再叠加任何层高基准。

每个区域一块它自己范围内的地形面；区域之间的衔接（把相邻区域的地形
缝起来）属于下游 surface / 地形网格，不在本阶段做。

高度来源
--------
`elevation.high` 为 None 时用 `data/mountain/scene.json` 的
`default_room_height`（山林海拔跨度兜底，代码里不写死）补 high = low + 兜底。
注意：「多高」只体现在 elevation 的数值上；地形面在 low 高度，high 只在
需要封闭顶面（崖壁/山脊）时参与。

分组字段（level / building_id）
-------------------------------
契约的 `level` / `building_id` 默认 = 单层单房，对山林语义上无意义，原样
透传（默认 0 / "building_0"），不强行按海拔排楼层。
"""
from __future__ import annotations

import json
from pathlib import Path

from xasset.pipeline.schemas import (
    GeometryOutput,
    RegionGeometry,
    SceneMesh,
)
from xasset.pipeline.schemas.understand import SceneRegion
from xasset.pipeline.stage import StageInputs
from xasset.scene.config import load_scene_config
from xasset.tools.geometry.extrude import extrude_flat

#: 四面陡立的区域类型：除地形面外再补一块顶面（模拟「体块」）。
#: 这是**行为选择**而非场景知识（场景知识在 data/mountain/scene.json）：
#: 自然区域默认是「一块地表」而不是封闭体，只有崖壁/山脊按体块处理。
_CLOSED_TOP_TYPES = frozenset({"cliff", "ridge"})

#: 兜底海拔高差（`data/mountain/scene.json` 读不到时才用）。
FALLBACK_ELEVATION_SPAN = 300.0


def _load_elevation_span(scene_type: str) -> float:
    """`data/<scene>/scene.json` 的 `default_room_height`（读不到用兜底）。"""
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return FALLBACK_ELEVATION_SPAN
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return FALLBACK_ELEVATION_SPAN
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        value = float(raw.get("default_room_height"))
    except (OSError, ValueError, TypeError):
        return FALLBACK_ELEVATION_SPAN
    return value if value > 0 else FALLBACK_ELEVATION_SPAN


def _region_elevation(
    region: SceneRegion,
    *,
    default_span: float,
) -> tuple[float, float]:
    """该区域的垂直范围 (y_low, y_high)：海拔绝对值的低/高。

    `elevation.high` 为 None 时按兜底高差补：high = low + default_span。
    """
    y_low = float(region.elevation.low or 0.0)
    if region.elevation.high is None:
        return y_low, y_low + default_span
    return y_low, float(region.elevation.high)


def _submesh_or_none(role: str, region_id: str, mesh: dict):
    """把 extrude 工具返回的网格字典包成契约里的 SubMesh；空网格返回 None。

    直接复用 house 的 `_submesh`（同一份契约封装，不重复造轮子）。
    """
    from xasset.pipeline.stages.geometry.house.mesh_build import _submesh

    return _submesh(role, region_id, mesh)


def build_region_geometry(
    region: SceneRegion,
    *,
    default_span: float = FALLBACK_ELEVATION_SPAN,
) -> RegionGeometry | None:
    """把单个山地区域拉成 RegionGeometry；轮廓退化返回 None。

    - 地形面（floor）：elevation.low 高度处、法线朝上的区域底面，role="terrain"；
    - 顶面（ceiling）：仅崖壁 / 山脊（四面陡立），位于 elevation.high，
      role="terrain_top"；其余类型没有顶面；
    - 不生成墙（自然边界不拉竖直墙）。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    y_low, y_high = _region_elevation(region, default_span=default_span)

    terrain_mesh = extrude_flat(points, y_low, up=True)
    terrain = _submesh_or_none("terrain", region.region_id, terrain_mesh)
    if terrain is None:
        return None

    geometry = RegionGeometry(
        region_id=region.region_id,
        floor=terrain,
        level=int(region.level),
        building_id=str(region.building_id),
        level_base_y=0.0,
    )

    # 顶点已经按海拔抬到 y_low；契约的 level_base_y 是「该层基准」，
    # 山地没有楼层概念，保持 0（不按海拔排楼层）。
    if region.region_type in _CLOSED_TOP_TYPES and y_high > y_low:
        top_mesh = extrude_flat(points, y_high, up=False)
        geometry.ceiling = _submesh_or_none("terrain_top", region.region_id, top_mesh)

    return geometry


class MountainMeshBuildStage:
    """山林场景的 geometry：把每个类型区域拉成地形面（+ 崖壁/山脊的顶面）。"""

    name = "mesh_build"
    layer = "geometry"
    scene_types = ["mountain"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(self, wall_thickness: float = 0.2) -> None:
        self._wall_thickness = wall_thickness

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        span = _load_elevation_span(understand.scene_type)

        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(region, default_span=span)
            if geometry is not None:
                regions.append(geometry)

        return GeometryOutput(
            scene_type=understand.scene_type,
            scene_mesh=SceneMesh(
                regions=regions,
                # 山地没有楼层 / 建筑：按契约默认值（1 / 1），不按海拔排楼层。
                level_count=1,
                building_count=1,
                level_height=span,
                walls=[],
            ),
            wall_thickness=self._wall_thickness,
            attrs={
                "default_elevation_span": span,
                "boundary_mode": "no_hard_boundary",
            },
        )


__all__ = ["MountainMeshBuildStage", "build_region_geometry"]
