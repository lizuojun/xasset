# tests/pipeline/test_multilevel.py
"""「多层多个房子」的 geometry 阶段支持测试（③）。

层高规则（用户已确认）：**第 N 层的底面高度 = N × 层高**。

    level 0:  y ∈ [0,   2.8]
    level 1:  y ∈ [2.8, 5.6]
    level 2:  y ∈ [5.6, 8.4]

覆盖：
1. 2 层 × 每层 2 个房间：各层顶点 y 正确错开、level_base_y 正确、level_count == 2；
2. 3 层：level 2 的 y 更高（8.4 顶）；
3. 同层多建筑 + 多层（2 栋 × 2 层）的排列组合；
4. 默认（单层）行为不变：level=0 时 y 不变；
5. 层高可配置（MeshBuildStage 构造参数 / 几何生成函数参数）；
6. 空输入、level 不连续、level 为负等边界行为；
7. understand（scene_vector 路线）→ geometry 端到端透传 level。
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
from xasset.pipeline.stages.geometry.house.mesh_build import (
    DEFAULT_ROOM_HEIGHT,
    MeshBuildStage,
    build_region_geometry,
)
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

#: 一层里每个房间的层高（与默认兜底层高一致）。
ROOM_HEIGHT = 2.8
#: 默认层高（data/house/scene.json 的 default_room_height）。
LEVEL_HEIGHT = 2.8

#: 一栋 2 层的房子的平面轮廓：各层共享同一平面坐标（房间位置相同）。
HOUSE_RECTS = [
    ("living", [(0.0, 0.0), (6.0, 0.0), (6.0, 4.0), (0.0, 4.0)]),
    ("bedroom", [(6.0, 0.0), (10.0, 0.0), (10.0, 4.0), (6.0, 4.0)]),
]


def _region(
    region_id="r1",
    points=None,
    *,
    building_id="building_0",
    level=0,
    height=ROOM_HEIGHT,
    low=0.0,
):
    """构造一个带分组字段的 SceneRegion。

    elevation 是**本层的局部高度**（low=0、high=层高），绝对高度由
    geometry 阶段按 level × 层高 抬上去。
    """
    if points is None:
        points = [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]
    return SceneRegion(
        region_id=region_id,
        region_type="living_room",
        boundary=Polygon(points=points),
        area=12.0,
        elevation=ElevationRange(low=low, high=height),
        building_id=building_id,
        level=level,
    )


def _run_mesh(regions, *, scene_type="house", level_height=None, **stage_kwargs):
    """跑 geometry stage；level_height 给定时走 MeshBuildStage 构造参数。"""
    understand = UnderstandOutput(scene_type=scene_type, regions=regions)
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    stage = MeshBuildStage(level_height=level_height, **stage_kwargs)
    return stage.run(StageInputs(inp, {"understand": understand}))


def _ys(submesh) -> list[float]:
    """一个 SubMesh 的全部顶点 y 坐标。"""
    return [v[1] for v in submesh.vertices]


def _floor_y(region: RegionGeometry) -> float:
    """地板面的 y（本层底面）。"""
    return region.floor.vertices[0][1]


def _ceiling_y(region: RegionGeometry) -> float:
    """天花板面的 y（本层顶面）。"""
    return region.ceiling.vertices[0][1]


def _two_layer_house_regions():
    """一栋房子、2 层、每层 2 个房间（各层平面坐标相同）。"""
    regions = []
    for level in (0, 1):
        for name, pts in HOUSE_RECTS:
            regions.append(
                _region(f"L{level}_{name}", pts, building_id="house_1", level=level)
            )
    return regions


# ── 2 层 × 每层 2 个房间 ─────────────────────────────────────────────────

def test_two_levels_two_rooms_each_vertically_staggered():
    out = _run_mesh(_two_layer_house_regions())
    mesh = out.scene_mesh

    assert len(mesh.regions) == 4
    assert mesh.level_count == 2
    assert mesh.building_count == 1
    assert mesh.level_height == pytest.approx(LEVEL_HEIGHT)

    level0 = mesh.regions_of_level(0)
    level1 = mesh.regions_of_level(1)
    assert [r.region_id for r in level0] == ["L0_living", "L0_bedroom"]
    assert [r.region_id for r in level1] == ["L1_living", "L1_bedroom"]

    # level_base_y = level × 层高
    for geom in level0:
        assert geom.level_base_y == pytest.approx(0.0)
    for geom in level1:
        assert geom.level_base_y == pytest.approx(2.8)

    # level 0：y ∈ [0, 2.8]
    for geom in level0:
        assert _floor_y(geom) == pytest.approx(0.0)
        assert _ceiling_y(geom) == pytest.approx(2.8)
        assert all(y == pytest.approx(0.0) for y in _ys(geom.floor))
        assert all(y == pytest.approx(2.8) for y in _ys(geom.ceiling))

    # level 1：y ∈ [2.8, 5.6]（整层抬高 2.8）
    for geom in level1:
        assert _floor_y(geom) == pytest.approx(2.8)
        assert _ceiling_y(geom) == pytest.approx(5.6)
        assert all(y == pytest.approx(2.8) for y in _ys(geom.floor))
        assert all(y == pytest.approx(5.6) for y in _ys(geom.ceiling))

    # 墙面也一起错开：每段墙的上下沿分别等于本层的地板/天花板高度
    for geom in mesh.regions:
        base = geom.level_base_y
        assert len(geom.walls) > 0
        for wall in geom.walls:
            sm = wall.submeshes[0]
            ys = _ys(sm)
            assert min(ys) == pytest.approx(base)
            assert max(ys) == pytest.approx(base + ROOM_HEIGHT)


def test_two_levels_stacked_not_overlapping():
    """几何真正错开：上一层地板高度 = 下一层天花板高度（墙/顶不塌到一层里）。"""
    mesh = _run_mesh(_two_layer_house_regions()).scene_mesh
    bottom = mesh.regions_of_level(0)[0]
    top = mesh.regions_of_level(1)[0]
    assert min(_ys(top.floor)) == pytest.approx(max(_ys(bottom.ceiling)))
    assert max(_ys(top.ceiling)) > max(_ys(bottom.ceiling))
    # 平面坐标不变（同建筑各层共享平面轮廓）
    assert sorted(v[0] for v in top.floor.vertices) == sorted(
        v[0] for v in bottom.floor.vertices
    )


# ── 3 层 ────────────────────────────────────────────────────────────────

def test_three_levels_higher_levels_have_higher_y():
    regions = []
    for level in (0, 1, 2):
        for name, pts in HOUSE_RECTS:
            regions.append(
                _region(f"L{level}_{name}", pts, building_id="house_1", level=level)
            )
    mesh = _run_mesh(regions).scene_mesh

    assert len(mesh.regions) == 6
    assert mesh.level_count == 3
    assert mesh.building_count == 1

    expected_base = {0: 0.0, 1: 2.8, 2: 5.6}
    for level, base in expected_base.items():
        geoms = mesh.regions_of_level(level)
        assert len(geoms) == 2
        for geom in geoms:
            assert geom.level_base_y == pytest.approx(base)
            assert _floor_y(geom) == pytest.approx(base)
            assert _ceiling_y(geom) == pytest.approx(base + ROOM_HEIGHT)

    # level 2 比 level 0 / 1 都高
    y0 = _ceiling_y(mesh.regions_of_level(0)[0])
    y1 = _ceiling_y(mesh.regions_of_level(1)[0])
    y2 = _ceiling_y(mesh.regions_of_level(2)[0])
    assert y0 < y1 < y2
    assert y2 == pytest.approx(8.4)
    assert y2 - y1 == pytest.approx(LEVEL_HEIGHT)


# ── 同层多建筑 + 多层（2 栋 × 2 层）──────────────────────────────────────

def test_two_buildings_times_two_levels():
    regions = []
    for building in ("building_A", "building_B"):
        ox = 0.0 if building == "building_A" else 20.0
        for level in (0, 1):
            for name, pts in HOUSE_RECTS:
                shifted = [(x + ox, z) for x, z in pts]
                regions.append(
                    _region(
                        f"{building}_L{level}_{name}",
                        shifted,
                        building_id=building,
                        level=level,
                    )
                )
    mesh = _run_mesh(regions).scene_mesh

    assert len(mesh.regions) == 8
    assert mesh.building_count == 2
    assert mesh.level_count == 2
    # regions_of_level 跨建筑返回全部
    assert len(mesh.regions_of_level(0)) == 4
    assert len(mesh.regions_of_level(1)) == 4

    for building in ("building_A", "building_B"):
        geoms = mesh.regions_of_building(building)
        assert len(geoms) == 4
        for level in (0, 1):
            for geom in [g for g in geoms if g.level == level]:
                assert geom.level_base_y == pytest.approx(level * LEVEL_HEIGHT)
                assert _floor_y(geom) == pytest.approx(level * LEVEL_HEIGHT)
                assert _ceiling_y(geom) == pytest.approx(level * LEVEL_HEIGHT + ROOM_HEIGHT)

    # 两栋建筑各自在自己的平面坐标范围内（垂直错开不影响平面）
    xs_a = [v[0] for g in mesh.regions_of_building("building_A") for v in g.floor.vertices]
    xs_b = [v[0] for g in mesh.regions_of_building("building_B") for v in g.floor.vertices]
    assert max(xs_a) <= 10.0
    assert min(xs_b) >= 20.0
    # level 1 的顶点比 level 0 高
    a0 = [g for g in mesh.regions_of_building("building_A") if g.level == 0][0]
    a1 = [g for g in mesh.regions_of_building("building_A") if g.level == 1][0]
    assert _ceiling_y(a1) > _ceiling_y(a0)


# ── 默认（单层）行为不变 ─────────────────────────────────────────────────

def test_single_level_default_geometry_unchanged():
    """level=0 时 y 不变：地板 y=0、天花板 y=层高，level_base_y=0。"""
    out = _run_mesh([_region("r1"), _region("r2", [(5.0, 0.0), (8.0, 0.0), (8.0, 3.0), (5.0, 3.0)])])
    mesh = out.scene_mesh
    assert mesh.level_count == 1
    assert mesh.level_height == pytest.approx(LEVEL_HEIGHT)
    for geom in mesh.regions:
        assert geom.level == 0
        assert geom.level_base_y == pytest.approx(0.0)
        assert _floor_y(geom) == pytest.approx(0.0)
        assert _ceiling_y(geom) == pytest.approx(2.8)
        assert all(v[1] == pytest.approx(0.0) for v in geom.floor.vertices)
        assert all(v[1] == pytest.approx(2.8) for v in geom.ceiling.vertices)


def test_single_level_without_level_height_uses_scene_config_default():
    """不传层高参数时用场景配置的默认层高（data/house/scene.json = 2.8）。"""
    out = _run_mesh([_region("r1")])
    assert out.scene_mesh.level_height == pytest.approx(2.8)
    assert out.attrs["default_room_height"] == pytest.approx(2.8)
    assert out.scene_mesh.regions[0].level_base_y == pytest.approx(0.0)


def test_level_zero_offset_matches_build_region_geometry_directly():
    """直接调 build_region_geometry：level=0 不偏移，level=1 抬一个层高。"""
    r0 = _region("r0", level=0)
    r1 = _region("r1", level=1)
    g0 = build_region_geometry(r0)
    g1 = build_region_geometry(r1)
    assert g0.level_base_y == pytest.approx(0.0)
    assert g0.floor.vertices[0][1] == pytest.approx(0.0)
    assert g1.level_base_y == pytest.approx(2.8)
    assert g1.floor.vertices[0][1] == pytest.approx(2.8)
    assert g1.ceiling.vertices[0][1] == pytest.approx(5.6)


# ── 层高可配置 ──────────────────────────────────────────────────────────

def test_level_height_configured_on_stage():
    """MeshBuildStage(level_height=3.0) → 第 N 层底面 = N × 3.0。"""
    out = _run_mesh(_two_layer_house_regions(), level_height=3.0)
    mesh = out.scene_mesh
    assert mesh.level_height == pytest.approx(3.0)
    for geom in mesh.regions_of_level(0):
        assert geom.level_base_y == pytest.approx(0.0)
        assert _floor_y(geom) == pytest.approx(0.0)
    for geom in mesh.regions_of_level(1):
        assert geom.level_base_y == pytest.approx(3.0)
        assert _floor_y(geom) == pytest.approx(3.0)
        assert _ceiling_y(geom) == pytest.approx(3.0 + ROOM_HEIGHT)


def test_level_height_configured_on_build_region_geometry():
    """几何生成函数参数 level_height 同样可配。"""
    geom = build_region_geometry(_region("r1", level=2), level_height=3.2)
    assert geom.level_base_y == pytest.approx(6.4)
    assert _floor_y(geom) == pytest.approx(6.4)
    assert _ceiling_y(geom) == pytest.approx(6.4 + ROOM_HEIGHT)

    geom3 = build_region_geometry(_region("r1", level=2), level_height=4.0)
    assert geom3.level_base_y == pytest.approx(8.0)
    assert _floor_y(geom3) == pytest.approx(8.0)


def test_invalid_level_height_rejected():
    with pytest.raises(ValueError):
        MeshBuildStage(level_height=0)
    with pytest.raises(ValueError):
        MeshBuildStage(level_height=-2.8)


# ── 空输入 / level 不连续 / 负 level ────────────────────────────────────

def test_empty_input_defaults():
    out = _run_mesh([])
    mesh = out.scene_mesh
    assert mesh.regions == []
    assert mesh.level_count == 1
    assert mesh.building_count == 1
    assert mesh.level_height == pytest.approx(LEVEL_HEIGHT)
    assert mesh.regions_of_level(0) == []


def test_non_contiguous_levels_span_count_and_offset():
    """level 不连续（只有 0 和 2）：偏移仍按 N × 层高；level_count = max + 1；
    中间楼层（level 1）查不到区域但仍计入层数。"""
    out = _run_mesh([
        _region("l0", level=0),
        _region("l2", [(5.0, 0.0), (8.0, 0.0), (8.0, 3.0), (5.0, 3.0)], level=2),
    ])
    mesh = out.scene_mesh
    assert mesh.level_count == 3           # 0..2 共 3 层（level 1 缺失）
    assert mesh.regions_of_level(1) == []
    l0 = mesh.regions_of_level(0)[0]
    l2 = mesh.regions_of_level(2)[0]
    assert l0.level_base_y == pytest.approx(0.0)
    assert l2.level_base_y == pytest.approx(5.6)
    assert _ceiling_y(l2) == pytest.approx(5.6 + ROOM_HEIGHT)


def test_level_starting_from_one():
    """首层缺失（只有 level 1、2）：计数按 max + 1，level 0 查不到但计数仍含它。"""
    out = _run_mesh([
        _region("l1", level=1),
        _region("l2", [(5.0, 0.0), (8.0, 0.0), (8.0, 3.0), (5.0, 3.0)], level=2),
    ])
    mesh = out.scene_mesh
    assert mesh.level_count == 3
    assert mesh.regions_of_level(0) == []
    assert mesh.regions_of_level(1)[0].level_base_y == pytest.approx(2.8)
    assert mesh.regions_of_level(2)[0].level_base_y == pytest.approx(5.6)


def test_negative_level_basement_offset():
    """level 为负（地下室语义）：按 N × 层高 向下错开。"""
    out = _run_mesh([_region("b1", level=-1), _region("g", level=0)])
    mesh = out.scene_mesh
    # level_count = max(level) + 1：最高为 0 → 1 层（地下室不计入楼层总数）
    assert mesh.level_count == 1
    basement = mesh.regions_of_level(-1)[0]
    ground = mesh.regions_of_level(0)[0]
    assert basement.level_base_y == pytest.approx(-2.8)
    assert _floor_y(basement) == pytest.approx(-2.8)
    assert _ceiling_y(basement) == pytest.approx(0.0)
    assert _floor_y(ground) == pytest.approx(0.0)


def test_missing_elevation_high_uses_default_height_above_base():
    """elevation.high 为 None：以上层基准 + 默认层高兜底。"""
    out = _run_mesh([_region("l1", level=1, height=None)])
    geom = out.scene_mesh.regions[0]
    assert _floor_y(geom) == pytest.approx(2.8)
    assert _ceiling_y(geom) == pytest.approx(2.8 + DEFAULT_ROOM_HEIGHT)


def test_regions_without_level_field_stay_level_zero():
    """旧数据（不写 level 字段）仍在 level 0，不产生偏移。"""
    out = _run_mesh([_region("r1")])
    geom = out.scene_mesh.regions[0]
    assert geom.level == 0
    assert geom.level_base_y == pytest.approx(0.0)
    assert _floor_y(geom) == pytest.approx(0.0)


def test_floor_uvs_not_shifted_by_level():
    """抬高层只改几何 y，不把 UV 也按高度平移（水平面 UV 仍为 x/z）。"""
    mesh = _run_mesh(_two_layer_house_regions()).scene_mesh
    top = mesh.regions_of_level(1)[0]
    assert [tuple(u) for u in top.floor.uvs] == [
        tuple(u) for u in mesh.regions_of_level(0)[0].floor.uvs
    ]


# ── understand（scene_vector）→ geometry 端到端 ─────────────────────────

def test_scene_vector_multilevel_route_to_geometry():
    """scene_vector 里给 level → understand 透传 → geometry 垂直错开。"""
    sv = {"rooms": [
        {"id": "l0_living", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]], "height": 2.8,
         "building_id": "tower", "level": 0},
        {"id": "l1_living", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]], "height": 2.8,
         "building_id": "tower", "level": 1},
        {"id": "l2_living", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]], "height": 2.8,
         "building_id": "tower", "level": "2"},
    ]}
    inp = PipelineInput(input_type="vector", scene_type="house", scene_vector=sv)
    understand = SceneUnderstandStage().run(StageInputs(inp, {}))
    out = MeshBuildStage().run(StageInputs(inp, {"understand": understand}))

    mesh = out.scene_mesh
    assert len(mesh.regions) == 3
    assert mesh.level_count == 3
    assert mesh.building_count == 1
    by_id = {r.region_id: r for r in mesh.regions}
    assert by_id["l0_living"].level_base_y == pytest.approx(0.0)
    assert by_id["l1_living"].level_base_y == pytest.approx(2.8)
    assert by_id["l2_living"].level_base_y == pytest.approx(5.6)
    assert _ceiling_y(by_id["l2_living"]) == pytest.approx(8.4)


def test_contract_defaults_on_schema():
    """契约字段默认值 = 0.0 / 2.8（单层单房）。"""
    geom = RegionGeometry(region_id="r1")
    assert geom.level_base_y == 0.0
    assert geom.level == 0
    from xasset.pipeline.schemas import SceneMesh
    mesh = SceneMesh()
    assert mesh.level_height == 2.8
    assert mesh.level_count == 1
    assert mesh.regions_of_level(0) == []
