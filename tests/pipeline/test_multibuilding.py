# tests/pipeline/test_multibuilding.py
"""「同层多个房子」的 geometry 阶段支持测试。

覆盖三件事：
1. understand（structured 路线）从 scene_vector 读 building_id / level 并透传；
2. geometry：同一层的多个建筑各自生成 mesh，SceneMesh 的建筑/楼层计数正确，
   regions_of_building / regions_of_level 能查到对应区域；
3. 默认值不破坏旧的「单层单房」：不写分组字段时仍落在 0 / "building_0"。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import (
    GeometryOutput,
    RegionGeometry,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.schemas.common import ElevationRange, Polygon
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

RECT = [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]


def _region(
    region_id="r1",
    points=RECT,
    *,
    building_id="building_0",
    level=0,
    height=2.8,
):
    """构造一个带分组字段的 SceneRegion（默认值 = 单层单房）。"""
    return SceneRegion(
        region_id=region_id,
        region_type="living_room",
        boundary=Polygon(points=points),
        area=12.0,
        elevation=ElevationRange(low=0.0, high=height),
        building_id=building_id,
        level=level,
    )


def _run_mesh(regions, scene_type="house"):
    understand = UnderstandOutput(scene_type=scene_type, regions=regions)
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    return MeshBuildStage().run(StageInputs(inp, {"understand": understand}))


def _run_understand(scene_vector):
    inp = PipelineInput(input_type="vector", scene_type="house", scene_vector=scene_vector)
    return SceneUnderstandStage().run(StageInputs(inp, {}))


# ── 同层 2 个房子，各自 2-3 个房间 ──────────────────────────────────────

HOUSE_A = [
    _region("a_living", [(0.0, 0.0), (5.0, 0.0), (5.0, 4.0), (0.0, 4.0)],
            building_id="building_A", height=2.8),
    _region("a_bedroom", [(5.0, 0.0), (9.0, 0.0), (9.0, 4.0), (5.0, 4.0)],
            building_id="building_A", height=2.8),
]
HOUSE_B = [
    _region("b_living", [(20.0, 0.0), (24.0, 0.0), (24.0, 3.0), (20.0, 3.0)],
            building_id="building_B", height=2.8),
    _region("b_bedroom", [(24.0, 0.0), (27.0, 0.0), (27.0, 3.0), (24.0, 3.0)],
            building_id="building_B", height=2.8),
    _region("b_kitchen", [(27.0, 0.0), (30.0, 0.0), (30.0, 3.0), (27.0, 3.0)],
            building_id="building_B", height=2.8),
]


def test_two_buildings_same_level_both_get_mesh():
    out = _run_mesh(HOUSE_A + HOUSE_B)
    assert isinstance(out, GeometryOutput)
    mesh = out.scene_mesh

    # 5 个房间都生成 mesh，一个不丢
    assert len(mesh.regions) == 5
    assert [r.region_id for r in mesh.regions] == [
        "a_living", "a_bedroom", "b_living", "b_bedroom", "b_kitchen",
    ]
    # 每个区域都有 floor / ceiling / walls
    for geom in mesh.regions:
        assert geom.floor is not None
        assert geom.ceiling is not None
        assert len(geom.walls) > 0


def test_two_buildings_counts_and_grouping():
    out = _run_mesh(HOUSE_A + HOUSE_B)
    mesh = out.scene_mesh

    # 同层：2 个建筑、1 层
    assert mesh.building_count == 2
    assert mesh.level_count == 1

    # regions_of_building 能查到各自建筑的房间
    a_ids = [r.region_id for r in mesh.regions_of_building("building_A")]
    b_ids = [r.region_id for r in mesh.regions_of_building("building_B")]
    assert a_ids == ["a_living", "a_bedroom"]
    assert b_ids == ["b_living", "b_bedroom", "b_kitchen"]

    # 同层查：全部 5 个都在 level 0
    assert len(mesh.regions_of_level(0)) == 5
    assert mesh.regions_of_level(1) == []

    # 每个 RegionGeometry 的 building_id / level 透传正确
    for geom in mesh.regions:
        assert geom.building_id in ("building_A", "building_B")
        assert geom.level == 0


def test_building_geometry_is_spatially_separate():
    """两个房子的 mesh 各自落在自己的坐标范围（不互相串位）。"""
    out = _run_mesh(HOUSE_A + HOUSE_B)
    mesh = out.scene_mesh
    for geom in mesh.regions_of_building("building_A"):
        xs = [v[0] for v in geom.floor.vertices]
        assert max(xs) <= 10.0
    for geom in mesh.regions_of_building("building_B"):
        xs = [v[0] for v in geom.floor.vertices]
        assert min(xs) >= 20.0


# ── 默认值：单层单房不破坏 ─────────────────────────────────────────────

def test_single_building_default_values_unchanged():
    """不写分组字段时：building_id=building_0、level=0、计数都是 1。"""
    out = _run_mesh([_region("r1"), _region("r2", [(5.0, 0.0), (8.0, 0.0), (8.0, 3.0), (5.0, 3.0)])])
    mesh = out.scene_mesh
    assert mesh.building_count == 1
    assert mesh.level_count == 1
    assert all(r.building_id == "building_0" for r in mesh.regions)
    assert all(r.level == 0 for r in mesh.regions)
    assert len(mesh.regions_of_building("building_0")) == 2
    assert len(mesh.regions_of_level(0)) == 2


def test_contract_defaults_on_schema():
    """契约字段默认值 = 0 / "building_0" / 1（单层单房）。"""
    region = SceneRegion(
        region_id="r1",
        boundary=Polygon(points=RECT),
        area=12.0,
    )
    assert region.level == 0
    assert region.building_id == "building_0"
    geom = RegionGeometry(region_id="r1")
    assert geom.level == 0
    assert geom.building_id == "building_0"
    # 空场景：计数保持默认 1
    out = _run_mesh([])
    assert out.scene_mesh.level_count == 1
    assert out.scene_mesh.building_count == 1


# ── understand：scene_vector 带 building_id / level ────────────────────

def test_understand_scene_vector_reads_building_and_level():
    sv = {"rooms": [
        {"id": "a1", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]], "height": 2.8,
         "building_id": "building_A"},
        {"id": "b1", "type": "bedroom",
         "floor": [[20, 0], [24, 0], [24, 3], [20, 3]], "height": 2.6,
         "building_id": "building_B"},
    ]}
    out = _run_understand(sv)
    assert len(out.regions) == 2
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["a1"].building_id == "building_A"
    assert by_id["b1"].building_id == "building_B"
    assert by_id["a1"].level == 0 and by_id["b1"].level == 0
    # height 进了 elevation（旧代码用 height= 传参会被 pydantic 静默丢弃）
    assert by_id["a1"].elevation.high == pytest.approx(2.8)
    assert by_id["b1"].elevation.high == pytest.approx(2.6)


def test_understand_scene_vector_room_level_and_defaults():
    sv = {"rooms": [
        {"id": "r1", "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
        {"id": "r2", "floor": [[5, 0], [8, 0], [8, 3], [5, 3]], "level": 1},
        {"id": "r3", "floor": [[9, 0], [12, 0], [12, 3], [9, 3]], "level": "2"},
    ]}
    out = _run_understand(sv)
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["r1"].building_id == "building_0"
    assert by_id["r1"].level == 0
    assert by_id["r2"].level == 1
    assert by_id["r3"].level == 2


def test_scene_vector_route_to_geometry_end_to_end():
    """scene_vector → understand → geometry：同层 2 个房子端到端打通。"""
    sv = {"rooms": [
        {"id": "a1", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]], "height": 2.8,
         "building_id": "small_house"},
        {"id": "a2", "type": "bedroom",
         "floor": [[4, 0], [8, 0], [8, 3], [4, 3]], "height": 2.8,
         "building_id": "small_house"},
        {"id": "b1", "type": "living_room",
         "floor": [[30, 0], [34, 0], [34, 3], [30, 3]], "height": 2.8,
         "building_id": "big_house"},
    ]}
    inp = PipelineInput(input_type="vector", scene_type="house", scene_vector=sv)
    understand = SceneUnderstandStage().run(StageInputs(inp, {}))
    out = MeshBuildStage().run(StageInputs(inp, {"understand": understand}))

    mesh = out.scene_mesh
    assert len(mesh.regions) == 3
    assert mesh.building_count == 2
    assert mesh.level_count == 1
    assert [r.region_id for r in mesh.regions_of_building("small_house")] == ["a1", "a2"]
    assert [r.region_id for r in mesh.regions_of_building("big_house")] == ["b1"]

    # 每个房间的高度正确（elevation 透传）
    for geom in mesh.regions:
        assert geom.ceiling is not None
        assert all(v[1] == pytest.approx(2.8) for v in geom.ceiling.vertices)


def test_scene_vector_without_group_fields_reproduces_old_single_house():
    """旧数据（rooms 不带 building_id / level）仍是单层单房。"""
    sv = {"rooms": [
        {"id": "r1", "type": "bedroom",
         "floor": [[0, 0], [4, 0], [4, 4], [0, 4]], "height": 2.8},
    ]}
    out = _run_understand(sv)
    assert len(out.regions) == 1
    assert out.regions[0].building_id == "building_0"
    assert out.regions[0].level == 0


# ── 楼层计数（未来多层场景的稳健性）────────────────────────────────────

def test_level_count_spans_highest_level():
    """level 从 0 数到最高楼层；只有 1 层时仍是 1。"""
    out = _run_mesh([
        _region("l0", building_id="building_0", level=0),
        _region("l1", [(5.0, 0.0), (8.0, 0.0), (8.0, 3.0), (5.0, 3.0)],
                building_id="building_0", level=1),
    ])
    assert out.scene_mesh.level_count == 2
    assert out.scene_mesh.building_count == 1
    assert [r.region_id for r in out.scene_mesh.regions_of_level(1)] == ["l1"]


# ── 单建筑时行为与旧版一致 ─────────────────────────────────────────────

def test_single_building_geometry_unchanged():
    """单建筑：floor / ceiling 不变，墙改由场景级共享墙带提供（每段仍为竖直墙面）。"""
    out = _run_mesh([_region("r1", height=2.8)])
    geom = out.scene_mesh.regions[0]
    assert geom.region_id == "r1"
    assert geom.building_id == "building_0"
    assert geom.level == 0
    assert len(geom.floor.vertices) == 4
    assert len(geom.floor.faces) == 2
    # 墙带：单房 = 外环 4 边 + 洞 4 边；引用场景级共享池（同一批对象）
    assert len(geom.walls) == 8
    assert len(out.scene_mesh.walls) == 8
    assert geom.walls[0] is out.scene_mesh.walls[0]
    assert [w.edge_index for w in geom.walls] == list(range(8))
