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
    """沿轮廓某条边的网格（室内=墙段，城市=路缘，海洋=岸线）。

    有厚度墙带（geometry/house 的共享墙）也用它表达：
    此时 ``edge_index`` = 该墙带轮廓里的边序号（0 起），
    ``kind`` = "outer" / "inner"，``building_id`` / ``level`` 指明所属场景层。
    """

    edge_index: int
    submeshes: list[SubMesh] = Field(default_factory=list)

    # ── 墙段的场景归属（默认值 = 旧「每房间自带墙」的形态，不破坏旧数据）──
    #: 场景级共享墙带时：墙段种类，"outer" 外墙 / "inner" 内墙。
    kind: str = "wall_inner"
    #: 场景级共享墙带时：所属建筑（缺省 = 单栋 building_0）。
    building_id: str = "building_0"
    #: 场景级共享墙带时：所属楼层（缺省 = 首层 0）。
    level: int = 0


class RegionGeometry(BaseModel):
    """一个区域的完整几何。"""

    region_id: str
    floor: SubMesh | None = None
    ceiling: SubMesh | None = None
    #: 墙引用。共享墙带（见 SceneMesh.walls）时，这里是**指向共享池同一对象的引用**，
    #: 不是每房间独立生成的副本 —— 相邻房间查到的是同一份共用墙。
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

    #: **场景级共享墙池**：有厚度的墙带（内墙 + 外墙）。
    #:
    #: 共享墙不是「属于某个房间」的 —— 它是两个房间轮廓之间夹着的带
    #: （整栋内墙实体区域，共用墙只算一次、厚度 = 内墙厚度）。
    #: 每个建筑每层一份，挂在墙带所属的 building_id / level 上；
    #: RegionGeometry.walls 是**指向这里同一对象的引用**（不是副本），
    #: 所以相邻房间查到的共用墙是同一份。
    #: 空列表 = 旧形态（每房间自带零厚度墙，兼容旧数据）。
    walls: list[WallSegmentMesh] = Field(default_factory=list)

    def regions_of_level(self, level: int) -> list[RegionGeometry]:
        """取某层的所有区域几何。"""
        return [r for r in self.regions if r.level == level]

    def regions_of_building(self, building_id: str) -> list[RegionGeometry]:
        """取某栋建筑的所有区域几何。"""
        return [r for r in self.regions if r.building_id == building_id]

    def walls_of_building(self, building_id: str, level: int | None = None) -> list[WallSegmentMesh]:
        """取某栋建筑（可选某层）的共享墙段。"""
        return [
            w for w in self.walls
            if w.building_id == building_id and (level is None or w.level == level)
        ]


class GeometryOutput(BaseModel):
    """geometry 阶段的阶段产物。"""

    scene_type: str
    scene_mesh: SceneMesh = Field(default_factory=SceneMesh)
    wall_thickness: float = Field(default=0.2, gt=0)
    attrs: dict = Field(default_factory=dict)
