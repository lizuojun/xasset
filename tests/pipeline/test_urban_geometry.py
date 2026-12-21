# tests/pipeline/test_urban_geometry.py
"""urban（城市/室外）geometry 测试：轮廓 → 3D 地面 / 体块。

覆盖：
1. 贴地区域（road/plaza/green_space/…）：只有地面（role=ground），无 ceiling、无墙；
   地面放在 elevation.low（通常 0）；
2. 立体区域（building_footprint）：floor（ground）+ ceiling（building_top）+
   每条轮廓边一个竖直面（building_face，WallSegmentMesh），上下沿 = [y_low, y_high]；
3. elevation 语义（urban = 建筑高度）：
   - height 给了 → 顶面在 height；
   - 没给 → 用 data/urban/scene.json 的 default_room_height = 15；
   - 贴地区域 → high=0 → 只有地面；
4. 分组（level / building_id）透传；building_count / level_count；
5. 退化输入（<3 点 / 零面积 / 空输入）不崩；
6. 阶段契约（requires / output_type / scene_types）与 house 的回归。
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
from xasset.pipeline.stages.geometry.urban.mesh_build import (
    ROLE_BUILDING_FACE,
    ROLE_BUILDING_TOP,
    ROLE_GROUND,
    UrbanMeshBuildStage,
    build_region_geometry,
)
from xasset.scene.config import load_scene_config

RECT = [(0.0, 0.0), (20.0, 0.0), (20.0, 12.0), (0.0, 12.0)]
L_SHAPE = [(0.0, 0.0), (20.0, 0.0), (20.0, 6.0), (8.0, 6.0), (8.0, 12.0), (0.0, 12.0)]


# ── 素材 ────────────────────────────────────────────────────────────────

def _region(region_id="r1", points=RECT, *, region_type="building_footprint",
            height=30.0, low=0.0, level=0, building_id="building_0"):
    return SceneRegion(
        region_id=region_id,
        region_type=region_type,
        boundary=Polygon(points=points),
        area=20.0,
        elevation=ElevationRange(low=low, high=height),
        level=level,
        building_id=building_id,
    )


def _run_mesh(regions, *, scene_type="urban", **stage_kwargs):
    understand = UnderstandOutput(scene_type=scene_type, regions=regions)
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    return UrbanMeshBuildStage(**stage_kwargs).run(
        StageInputs(inp, {"understand": understand})
    )


# ── 贴地区域：只有地面 ───────────────────────────────────────────────────

def test_ground_region_has_floor_only():
    """road（贴地）：只有 floor（ground），没有 ceiling、没有墙。"""
    out = _run_mesh([_region("road_1", region_type="road")])
    assert isinstance(out, GeometryOutput)
    assert out.scene_type == "urban"
    geom = out.scene_mesh.regions[0]
    assert geom.floor is not None
    assert geom.floor.role == ROLE_GROUND
    assert geom.ceiling is None
    assert geom.walls == []
    # 地面在 elevation.low = 0
    assert all(v[1] == pytest.approx(0.0) for v in geom.floor.vertices)
    assert len(geom.floor.faces) == 2
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in geom.floor.normals)


@pytest.mark.parametrize("rt", ["plaza", "green_space", "parking",
                                "courtyard", "water_feature", "playground"])
def test_all_ground_types_only_floor(rt):
    out = _run_mesh([_region("g", region_type=rt, height=0.0)])
    geom = out.scene_mesh.regions[0]
    assert geom.floor is not None
    assert geom.ceiling is None
    assert geom.walls == []


def test_ground_region_high_is_none_treated_as_no_height():
    """贴地区域 elevation.high=None（如直接构造）→ 仍按「只有地面」处理。"""
    geom = build_region_geometry(
        _region("g", region_type="road", height=None),
        scene_config=load_scene_config("urban"),
    )
    assert geom.floor is not None
    assert geom.ceiling is None
    assert geom.walls == []


def test_ground_region_low_is_floor_height():
    """贴地区域给了 low（地面高度）：地面放在 low。"""
    geom = build_region_geometry(
        _region("g", region_type="playground", height=0.5, low=0.5),
        scene_config=load_scene_config("urban"),
    )
    assert all(v[1] == pytest.approx(0.5) for v in geom.floor.vertices)


# ── 立体区域：体块 ───────────────────────────────────────────────────────

def test_building_footprint_is_extruded_block():
    out = _run_mesh([_region("b1", height=30.0)])
    geom = out.scene_mesh.regions[0]
    # floor：ground，y=0
    assert geom.floor is not None and geom.floor.role == ROLE_GROUND
    assert all(v[1] == pytest.approx(0.0) for v in geom.floor.vertices)
    # ceiling：building_top，y=30
    assert geom.ceiling is not None and geom.ceiling.role == ROLE_BUILDING_TOP
    assert all(v[1] == pytest.approx(30.0) for v in geom.ceiling.vertices)
    assert all(n == pytest.approx((0.0, -1.0, 0.0)) for n in geom.ceiling.normals)
    # walls：矩形 4 条边 → 4 段竖直面
    assert len(geom.walls) == 4
    for i, wall in enumerate(geom.walls):
        assert wall.edge_index == i
        assert wall.kind == ROLE_BUILDING_FACE
        assert len(wall.submeshes) == 1
        sm = wall.submeshes[0]
        assert sm.role == ROLE_BUILDING_FACE
        assert sm.region_id == "b1"
        ys = [v[1] for v in sm.vertices]
        assert min(ys) == pytest.approx(0.0)
        assert max(ys) == pytest.approx(30.0)
        # 竖直面法线是水平的
        assert all(abs(n[1]) < 1e-9 for n in sm.normals)
        assert len(sm.faces) == 2


def test_building_without_height_uses_scene_default():
    """building_footprint 没给 height：顶面用 data/urban/scene.json 的 15m。"""
    out = _run_mesh([_region("b1", height=None)])
    geom = out.scene_mesh.regions[0]
    assert geom.ceiling is not None
    assert all(v[1] == pytest.approx(15.0) for v in geom.ceiling.vertices)
    assert out.attrs["default_room_height"] == pytest.approx(15.0)
    assert out.scene_mesh.level_height == pytest.approx(15.0)
    # 墙面上下沿同样到 15
    for wall in geom.walls:
        ys = [v[1] for v in wall.submeshes[0].vertices]
        assert min(ys) == pytest.approx(0.0)
        assert max(ys) == pytest.approx(15.0)


def test_concave_building_extruded():
    """凹多边形建筑基底：floor 6 点 / 4 三角形，6 段竖直面。"""
    geom = build_region_geometry(
        _region("b1", points=L_SHAPE, height=30.0),
        scene_config=load_scene_config("urban"),
    )
    assert geom.floor is not None
    assert len(geom.floor.vertices) == 6
    assert len(geom.floor.faces) == 4
    assert geom.ceiling is not None
    assert len(geom.ceiling.faces) == 4
    assert len(geom.walls) == 6
    from xasset.tools.geometry.extrude import quad_area
    assert quad_area(
        [tuple(v) for v in geom.floor.vertices],
        [tuple(f) for f in geom.floor.faces],
    ) == pytest.approx(20.0 * 12.0 - 12.0 * 6.0)   # L 形面积 = 240 - 72 = 168


def test_signed_indices_reference_valid_vertices():
    out = _run_mesh([_region("b1", height=30.0)])
    geom = out.scene_mesh.regions[0]
    meshes = [geom.floor, geom.ceiling] + [w.submeshes[0] for w in geom.walls]
    for sm in meshes:
        for face in sm.faces:
            assert len(face) == 3
            for idx in face:
                assert 0 <= idx < len(sm.vertices)


def test_no_shared_wall_pool():
    """urban 没有 house 的房间级共享墙带：SceneMesh.walls 为空。"""
    out = _run_mesh([
        _region("b1", height=30.0),
        _region("b2", points=[(30.0, 0.0), (50.0, 0.0), (50.0, 12.0), (30.0, 12.0)],
                height=20.0),
    ])
    assert out.scene_mesh.walls == []
    # 每个体块的竖直面挂在各自的 RegionGeometry.walls
    for geom in out.scene_mesh.regions:
        assert len(geom.walls) == 4


# ── 分组 ────────────────────────────────────────────────────────────────

def test_grouping_passthrough_and_counts():
    out = _run_mesh([
        _region("a1", height=30.0, building_id="tower_A"),
        _region("a2", points=[(30.0, 0.0), (50.0, 0.0), (50.0, 12.0), (30.0, 12.0)],
                height=20.0, building_id="tower_B"),
    ])
    mesh = out.scene_mesh
    assert mesh.building_count == 2
    assert mesh.level_count == 1
    assert [g.region_id for g in mesh.regions_of_building("tower_A")] == ["a1"]
    assert [g.region_id for g in mesh.regions_of_building("tower_B")] == ["a2"]


def test_region_order_preserved():
    out = _run_mesh([
        _region("road_1", region_type="road", height=0.0),
        _region("b1", height=30.0),
        _region("park_1", region_type="green_space", height=0.0),
    ])
    assert [g.region_id for g in out.scene_mesh.regions] == ["road_1", "b1", "park_1"]


def test_level_multiplier_matches_house_semantics():
    """多层：等级 N 的基准 = N × level_height（与 house 同语义）。"""
    out = _run_mesh([_region("b1", height=30.0, level=1)], level_height=3.0)
    geom = out.scene_mesh.regions[0]
    assert geom.level == 1
    assert geom.level_base_y == pytest.approx(3.0)
    assert all(v[1] == pytest.approx(3.0) for v in geom.floor.vertices)
    assert all(v[1] == pytest.approx(33.0) for v in geom.ceiling.vertices)


# ── 退化输入 ─────────────────────────────────────────────────────────────

def test_empty_regions():
    out = _run_mesh([])
    assert out.scene_mesh.regions == []
    assert out.scene_mesh.level_count == 1
    assert out.scene_mesh.building_count == 1
    assert isinstance(out, GeometryOutput)


def test_invalid_polygon_skipped():
    """<3 点的轮廓（绕过契约校验的脏数据）不产出几何、不崩。"""
    bad = _region("bad", height=30.0)
    bad = bad.model_copy(
        update={"boundary": Polygon.model_construct(points=[(0.0, 0.0), (1.0, 0.0)])}
    )
    out = _run_mesh([bad])
    assert out.scene_mesh.regions == []


def test_degenerate_polygon_skipped():
    out = _run_mesh([_region("bad", points=[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)],
                             height=30.0)])
    assert out.scene_mesh.regions == []


def test_zero_height_building_only_floor():
    """building_footprint 高度为 0（high == low）：只有地面，不出墙/顶。"""
    out = _run_mesh([_region("b", height=0.0)])
    geom = out.scene_mesh.regions[0]
    assert geom.floor is not None
    assert geom.ceiling is None
    assert geom.walls == []


# ── 阶段契约 ─────────────────────────────────────────────────────────────

def test_stage_contract():
    assert UrbanMeshBuildStage.layer == "geometry"
    assert UrbanMeshBuildStage.scene_types == ["urban"]
    assert UrbanMeshBuildStage.requires == ["understand"]
    assert UrbanMeshBuildStage.output_type is GeometryOutput


def test_house_mesh_build_unchanged():
    """不改 house：house 的 MeshBuildStage 仍走共享墙带 + 层高语义。"""
    house_in = UnderstandOutput(scene_type="house", regions=[
        SceneRegion(
            region_id="r1", region_type="living_room",
            boundary=Polygon(points=[(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]),
            area=12.0, elevation=ElevationRange(low=0.0, high=2.8),
        )
    ])
    inp = PipelineInput(input_type="text", scene_type="house")
    out = MeshBuildStage().run(StageInputs(inp, {"understand": house_in}))
    geom = out.scene_mesh.regions[0]
    # house 仍产出共享墙带（墙池非空），顶面 2.8
    assert len(out.scene_mesh.walls) > 0
    assert all(v[1] == pytest.approx(2.8) for v in geom.ceiling.vertices)
    assert out.scene_mesh.level_height == pytest.approx(2.8)
