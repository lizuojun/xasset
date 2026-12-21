# tests/pipeline/test_rural_geometry.py
"""rural（乡村）geometry 阶段测试 —— 轮廓 → 3D mesh。

覆盖：
1. 贴地区域（farmland / country_road / pond / orchard / threshing_ground）只出地面；
2. 立体区域（farmhouse / barn / village_block）出 floor + ceiling + 每条边竖直面；
3. elevation 语义：low 是地面高程（地形起伏），high 缺省时立体区域用场景默认高度
   （data/rural/scene.json 的 default_room_height=4.0）兜底，贴地区域贴地不出高度；
4. 多体块（attrs["rings"]）逐环拉 mesh；
5. 无 house 的共享墙带（SceneMesh.walls 为空）；
6. 分组 / 计数与 house 一致。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import (
    GeometryOutput,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.schemas.common import ElevationRange, Polygon
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.rural.mesh_build import (
    DEFAULT_RURAL_HEIGHT,
    RuralMeshBuildStage,
    build_region_geometry,
)
from xasset.scene.config import SceneConfig

RECT = [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]
FIELD = [(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0)]


def _run(regions, scene_type="rural"):
    understand = UnderstandOutput(scene_type=scene_type, regions=regions)
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    return RuralMeshBuildStage().run(StageInputs(inp, {"understand": understand}))


def _region(
    region_id="r1",
    region_type="farmland",
    points=RECT,
    *,
    low=0.0,
    high=None,
    level=0,
    building_id="building_0",
    attrs=None,
):
    return SceneRegion(
        region_id=region_id,
        region_type=region_type,
        boundary=Polygon(points=points),
        area=1.0,
        elevation=ElevationRange(low=low, high=high),
        level=level,
        building_id=building_id,
        attrs=attrs or {},
    )


def _scene_config(**kwargs):
    """构造一个 rural SceneConfig（可指定 ground_region_types）。"""
    return SceneConfig(scene="rural", **kwargs)


# ── 1. 贴地区域：只出地面 ──────────────────────────────────────────────

def test_farmland_ground_region_has_ground_only():
    cfg = _scene_config(ground_region_types=frozenset({"farmland", "country_road", "pond"}))
    geom = build_region_geometry(
        _region("field", "farmland", FIELD, low=0.5, high=None),
        default_height=4.0,
        level_height=4.0,
        scene_config=cfg,
    )
    assert geom is not None
    assert geom.floor is not None
    assert geom.floor.role == "ground"
    assert all(v[1] == pytest.approx(0.5) for v in geom.floor.vertices)   # 地形地面高程
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in geom.floor.normals)
    assert geom.ceiling is None
    assert geom.walls == []


def test_farmland_without_ground_config_is_solid():
    """未配 ground_region_types 时按立体体块处理（与 house 同语义）。"""
    geom = build_region_geometry(
        _region("field", "farmland", FIELD, low=0.5, high=None),
        default_height=4.0,
        level_height=4.0,
        scene_config=_scene_config(),
    )
    assert geom.ceiling is not None
    assert all(v[1] == pytest.approx(4.5) for v in geom.ceiling.vertices)  # low+4.0
    assert len(geom.walls) == 4


def test_ground_region_with_zero_height_has_ground_only():
    cfg = _scene_config(ground_region_types=frozenset({"country_road"}))
    geom = build_region_geometry(
        _region("road", "country_road", [(0, 0), (40, 0), (40, 4), (0, 4)], low=0.0, high=0.0),
        default_height=4.0, level_height=4.0, scene_config=cfg,
    )
    assert geom.floor is not None and geom.ceiling is None and geom.walls == []


# ── 2. 立体区域：floor + ceiling + 竖直面 ─────────────────────────────

def test_farmhouse_solid_has_floor_ceiling_faces():
    cfg = _scene_config(ground_region_types=frozenset({"farmland"}))
    geom = build_region_geometry(
        _region("house", "farmhouse", RECT, low=0.8, high=5.3),
        default_height=4.0, level_height=4.0, scene_config=cfg,
    )
    assert geom.floor is not None and geom.floor.role == "ground"
    assert all(v[1] == pytest.approx(0.8) for v in geom.floor.vertices)
    assert geom.ceiling is not None and geom.ceiling.role == "building_top"
    assert all(v[1] == pytest.approx(5.3) for v in geom.ceiling.vertices)
    # 每条轮廓边一段竖直面（4 边）
    assert len(geom.walls) == 4
    for w in geom.walls:
        sm = w.submeshes[0]
        assert sm.role == "region_face"
        assert w.kind == "region_face"
        assert len(sm.vertices) == 4 and len(sm.faces) == 2
        assert all(abs(n[1]) < 1e-9 for n in sm.normals)   # 竖直面法线水平
    assert [w.edge_index for w in geom.walls] == [0, 1, 2, 3]


def test_farmhouse_high_default_from_scene_config():
    """high 缺省：立体区域用 data/rural/scene.json 的 default_room_height（4.0）兜底。"""
    out = _run([_region("house", "farmhouse", RECT, low=0.5, high=None)])
    geom = out.scene_mesh.regions[0]
    assert geom.ceiling is not None
    assert all(v[1] == pytest.approx(0.5 + DEFAULT_RURAL_HEIGHT) for v in geom.ceiling.vertices)
    assert out.attrs["default_room_height"] == pytest.approx(4.0)


def test_barn_low_is_terrain_height():
    """barn 的 low 是地形高程：顶点 y 跟着 low 走。"""
    out = _run([_region("barn", "barn", RECT, low=1.5, high=6.0)])
    geom = out.scene_mesh.regions[0]
    assert all(v[1] == pytest.approx(1.5) for v in geom.floor.vertices)
    assert all(v[1] == pytest.approx(6.0) for v in geom.ceiling.vertices)


# ── 3. 无共享墙带（与 house 的差别）──────────────────────────────────

def test_rural_has_no_shared_walls():
    out = _run([
        _region("h1", "farmhouse", RECT, low=0.0, high=4.0),
        _region("h2", "farmhouse", [(5, 0), (9, 0), (9, 3), (5, 3)], low=0.0, high=4.0),
    ])
    assert out.scene_mesh.walls == []
    # 每个区域的竖直面挂在自己身上
    for geom in out.scene_mesh.regions:
        assert all(w.kind == "region_face" for w in geom.walls)


# ── 4. 多体块（attrs["rings"]）─────────────────────────────────────────

def test_multi_ring_region_extrudes_each_ring():
    rings = [
        [[0, 0], [6, 0], [6, 5], [0, 5]],
        [[10, 0], [16, 0], [16, 6], [10, 6]],
    ]
    region = _region(
        "village", "village_block",
        rings[0],
        low=0.2, high=4.2,
        attrs={"rings": rings},
    )
    out = _run([region])
    geom = out.scene_mesh.regions[0]
    # floor 由两个环拼成：4+4 顶点，4 个三角形
    assert len(geom.floor.vertices) == 8
    assert len(geom.floor.faces) == 4
    assert all(v[1] == pytest.approx(0.2) for v in geom.floor.vertices)
    # ceiling 同样
    assert len(geom.ceiling.vertices) == 8
    # 竖直面：4+4 = 8 段，edge_index 连续
    assert len(geom.walls) == 8
    assert [w.edge_index for w in geom.walls] == list(range(8))
    # 每个 face 的索引在各自的子网格内自洽（<4）
    for w in geom.walls:
        for f in w.submeshes[0].faces:
            assert all(0 <= i < len(w.submeshes[0].vertices) for i in f)


def test_multi_ring_indices_valid_on_floor():
    rings = [
        [[0, 0], [6, 0], [6, 5], [0, 5]],
        [[10, 0], [16, 0], [16, 6], [10, 6]],
    ]
    region = _region(
        "village", "village_block", rings[0], low=0.0, high=3.0,
        attrs={"rings": rings},
    )
    geom = build_region_geometry(region, default_height=4.0, level_height=4.0,
                                 scene_config=_scene_config())
    for face in geom.floor.faces:
        assert all(0 <= i < len(geom.floor.vertices) for i in face)


# ── 5. 分组 / 计数 ─────────────────────────────────────────────────────

def test_counts_follow_scene():
    out = _run([
        _region("a", "farmhouse", RECT, building_id="farm_a"),
        _region("b", "barn", [(6, 0), (10, 0), (10, 3), (6, 3)], building_id="farm_b"),
    ])
    mesh = out.scene_mesh
    assert mesh.building_count == 2
    assert mesh.level_count == 1
    assert [g.region_id for g in mesh.regions_of_building("farm_a")] == ["a"]
    assert [g.region_id for g in mesh.regions_of_building("farm_b")] == ["b"]


def test_contract_unchanged():
    assert RuralMeshBuildStage.requires == ["understand"]
    assert RuralMeshBuildStage.output_type is GeometryOutput
    assert RuralMeshBuildStage.layer == "geometry"


# ── 6. 健壮性 ──────────────────────────────────────────────────────────

def test_empty_regions():
    out = _run([])
    assert out.scene_mesh.regions == []
    assert isinstance(out, GeometryOutput)


def test_degenerate_polygon_skipped():
    out = _run([_region("bad", "farmland", [(0, 0), (1, 0), (2, 0)])])
    assert out.scene_mesh.regions == []


def test_signed_indices_valid():
    out = _run([_region("h", "farmhouse", RECT, low=0.0, high=3.0)])
    geom = out.scene_mesh.regions[0]
    for sm in [geom.floor, geom.ceiling] + [w.submeshes[0] for w in geom.walls]:
        for face in sm.faces:
            assert len(face) == 3
            assert all(0 <= i < len(sm.vertices) for i in face)
