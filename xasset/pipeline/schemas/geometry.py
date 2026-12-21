# xasset/pipeline/schemas/geometry.py
"""geometry 层契约 —— 轮廓阶段产物：把 2D 轮廓拉成 3D 几何。

**跨场景统一**：一切场景都是"平面轮廓 + 垂直范围 → 三角网格"。

| 场景 | 网格 role 示例 |
|------|---------------|
| 室内 | floor / ceiling / wall_inner / wall_outer |
| 城市 | road_surface / building_face / ground |
| 海洋 | water_plane / seabed |
| 沙漠 | sand_plane / dune_face |
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from xasset.pipeline.schemas.common import Vec2, Vec3


class SubMesh(BaseModel):
    """一个可渲染的子网格。"""

    role: str                              # 开放字符串，按 scene 定义
    region_id: str
    vertices: list[Vec3] = Field(default_factory=list)
    normals: list[Vec3] = Field(default_factory=list)
    uvs: list[Vec2] = Field(default_factory=list)
    faces: list[tuple[int, int, int]] = Field(default_factory=list)


class WallSegmentMesh(BaseModel):
    """沿轮廓某条边的网格（室内=墙段，城市=路缘，海洋=岸线）。"""

    edge_index: int
    submeshes: list[SubMesh] = Field(default_factory=list)


class RegionGeometry(BaseModel):
    """一个区域的完整几何。"""

    region_id: str
    floor: SubMesh | None = None
    ceiling: SubMesh | None = None
    walls: list[WallSegmentMesh] = Field(default_factory=list)

    # ── 分组（同层多房 / 多层多房）──────────────────────────────
    # 按契约原则「场景特有信息一律进 attrs」，
    # 楼层/建筑归属用**显式字段**（常用、要排序）+ attrs（其余）。
    #
    # 默认值 = 单层单房（已有数据的形态不破坏）。
    level: int = 0                  # 楼层序号，0 = 首层
    building_id: str = "building_0"  # 所属建筑
    #: 本层底面的绝对高度（米）。多层时 = level × 层高；单层恒 0。
    #: **几何顶点已经按这个高度抬过了** —— 这里记的是"这一层的基准"。
    level_base_y: float = 0.0
    attrs: dict = Field(default_factory=dict)  # 场景特有信息


class SceneMesh(BaseModel):
    """整个场景的几何集合。"""

    regions: list[RegionGeometry] = Field(default_factory=list)
    floor_offset: float = 0.0

    # 场景级信息（同样默认值兼容单层单房）
    level_count: int = 1            # 楼层总数
    building_count: int = 1         # 建筑数量
    #: 层高（米）。多层时第 N 层底面高度 = N × level_height。
    level_height: float = 2.8

    def regions_of_level(self, level: int) -> list[RegionGeometry]:
        """取某层的所有区域几何。"""
        return [r for r in self.regions if r.level == level]

    def regions_of_building(self, building_id: str) -> list[RegionGeometry]:
        """取某栋建筑的所有区域几何。"""
        return [r for r in self.regions if r.building_id == building_id]


class GeometryOutput(BaseModel):
    """geometry 阶段的阶段产物。"""

    scene_type: str
    scene_mesh: SceneMesh = Field(default_factory=SceneMesh)
    wall_thickness: float = Field(default=0.2, gt=0)
    attrs: dict = Field(default_factory=dict)
