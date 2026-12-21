# xasset/pipeline/stages/geometry/desert/mesh_build.py
"""geometry 层 Stage —— 轮廓阶段：把沙漠的 2D 地貌轮廓拉成 3D 几何。

契约见 `xasset/pipeline/schemas/geometry.py`。

与 house 的差异（量过的）
------------------------
house 的区域是「房间」，要拉成**带墙带 + 顶板**的封闭体：
floor 在低处、ceiling 在层高、walls 是共享墙带（有厚度）。

desert 的区域是**地貌分区**（沙丘 / 砾漠 / 绿洲 / 干河床 / 岩区，词表见
`data/desert/scene.json`），自然边界是渐变的，**没有墙、没有天花板**。
所以本 Stage 每个区域只产出：

- ``floor``（role=``sand_plane``）：区域底面（法线 +Y），位于 ``elevation.low``
  （沙漠里是绝对海拔的底面；缺省 0）；
- 没有 ``ceiling``（户外没有天花板）；
- 没有 ``walls``（自然边界不拉竖直墙）；
- ``SceneMesh.walls`` 为空（沙漠没有房间级共享墙带）。

高度（沙丘起伏高度）
--------------------
desert 的 elevation 语义是**沙丘起伏高度**（数米–百余米）：
``low`` 是底面海拔，``high`` 是沙丘顶部海拔（understand 已按
``low + height`` 算好；缺省由 understand 用 ``data/desert/scene.json`` 的
``default_room_height`` = 20m 补上）。

本阶段**只把底面（low）拉成地面网格**——「好几米到百余米」的起伏体现在
``elevation`` 的数值上（``high`` 不参与 mesh，因为线性拉伸的顶面在沙漠里
没有意义：那不是「沙丘顶」，而是「区域边界上的竖直峭壁」）。真实的沙丘
曲面属于下游的地形网格 / surface，本阶段不做。

兜底
----
``elevation.high`` 为 None 时用 ``data/desert/scene.json`` 的
``default_room_height`` 补 ``high = low + 兜底``，并记到
``GeometryOutput.attrs["default_room_height"]``（与 house 同名同义：
geometry 阶段兜底高度）。

分组字段（level / building_id）
------------------------------
契约的 ``level`` / ``building_id`` 默认 = 单层单房，对沙漠语义上无意义，
原样透传（默认 0 / ``"building_0"``），不强行按沙丘高度排楼层。

复用
----
- ``xasset.tools.geometry.extrude.extrude_flat``（与 house 同源，不重复造轮子）；
- 本文件**不 import house 的实现类**（契约 1.1 节）；``_submesh`` /
  ``_count_levels`` / ``_count_buildings`` 在本文件各有一份等价实现
  （代码量小、避免跨场景耦合）。

已知局限
--------
- 只做单环多边形（带洞的轮廓不支持，洞会被忽略）——与 extrude 工具一致；
- 起伏只体现在 elevation 的数值上，不生成沙丘曲面（下游 surface 负责）；
- 不处理区域之间的边界衔接（相邻分区各自成面）。
"""
from __future__ import annotations

import json
from pathlib import Path

from xasset.pipeline.schemas import (
    GeometryOutput,
    RegionGeometry,
    SceneMesh,
    SubMesh,
)
from xasset.pipeline.schemas.understand import SceneRegion
from xasset.pipeline.stage import StageInputs
from xasset.scene.config import load_scene_config
from xasset.tools.geometry.extrude import extrude_flat

#: 兜底沙丘起伏高度（米）。`data/desert/scene.json` 读不到时才用。
DEFAULT_DESERT_HEIGHT = 20.0


def _load_default_room_height(scene_type: str) -> float:
    """尝试从 data/<scene>/scene.json 读取 default_room_height，读不到用兜底值。

    场景知识外置（见 docs/workflow.md）：代码里不写死 20 这个数。读配置失败
    （无配置文件 / 键不存在 / 非正数）不能影响 mesh 构建。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return DEFAULT_DESERT_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return DEFAULT_DESERT_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_DESERT_HEIGHT
    value = raw.get("default_room_height")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT_DESERT_HEIGHT
    return value if value > 0 else DEFAULT_DESERT_HEIGHT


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


def _region_y_bounds(
    region: SceneRegion,
    *,
    default_height: float,
) -> tuple[float, float]:
    """该区域的垂直范围 (y_low, y_high)：绝对高度。

    ``elevation.low`` 是底面海拔；``elevation.high`` 为 None 时按沙丘起伏
    高度的兜底补 ``low + default_height``（与 house 的「high 缺省用层高兜底」
    同一个约定，只是这里的兜底值是 ``data/desert/scene.json`` 的 20m）。
    """
    y_low = float(region.elevation.low or 0.0)
    if region.elevation.high is None:
        return y_low, y_low + default_height
    return y_low, float(region.elevation.high)


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_DESERT_HEIGHT,
) -> RegionGeometry | None:
    """把单个沙漠区域拉成 RegionGeometry；轮廓退化（<3 点 / 面积为零）返回 None。

    - 地面：``elevation.low`` 高度处、法线朝上的水平面（role=``sand_plane``）；
    - 没有顶板、没有墙（沙漠的自然边界不拉竖直面）；
    - 分组：``region.level`` / ``region.building_id`` 原样透传到 RegionGeometry。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    y_low, _y_high = _region_y_bounds(region, default_height=default_height)

    floor_mesh = extrude_flat(points, y_low, up=True)
    floor = _submesh("sand_plane", region.region_id, floor_mesh)
    if floor is None:
        return None

    return RegionGeometry(
        region_id=region.region_id,
        floor=floor,
        level=int(region.level),
        building_id=str(region.building_id),
        level_base_y=0.0,
        # 沙漠没有楼层概念：level_base_y 保持契约默认 0（地面顶点已按
        # elevation.low 抬好，不按沙丘高度排楼层）。
    )


class DesertMeshBuildStage:
    """geometry 层 Stage（desert）—— 地貌轮廓 → 地面网格（无墙、无顶板）。"""

    name = "mesh_build"
    layer = "geometry"
    scene_types = ["desert"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(
        self,
        wall_thickness: float = 0.2,
        orchestrator=None,
    ) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        default_height = _load_default_room_height(understand.scene_type)

        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(
                region,
                default_height=default_height,
            )
            if geometry is not None:
                regions.append(geometry)

        return GeometryOutput(
            scene_type=understand.scene_type,
            scene_mesh=SceneMesh(
                regions=regions,
                level_count=_count_levels(regions),
                building_count=_count_buildings(regions),
                # 沙漠的「层高」= 沙丘起伏高度的兜底（与 house 的 level_height 同义）。
                level_height=default_height,
                walls=[],   # 沙漠没有墙（自然边界渐变）
            ),
            wall_thickness=self._wall_thickness,
            attrs={
                "default_room_height": default_height,
                # 自然边界（渐变）：轮廓是地貌分区范围，不是物理硬边。
                "boundary_mode": "no_hard_boundary",
            },
        )


__all__ = [
    "DesertMeshBuildStage",
    "build_region_geometry",
    "DEFAULT_DESERT_HEIGHT",
]
