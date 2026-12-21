# tests/pipeline/test_ocean_geometry.py
"""ocean（海洋）场景 geometry 阶段 + 端到端测试。

覆盖：
1. **负 elevation（水深为负）→ 几何 y 坐标正确**：海底 y = elevation.low（负），
   水面 y = elevation.high（通常 0）；
2. 海域分区 → mesh：海底面（role=seabed，+Y）+ 水面（role=water_surface，−Y）
   + 边界界壁（role=seabed_face，每条轮廓边一段）；**无 house 共享墙带**；
3. 退化：水深为 0（y_high <= y_low）→ 只有海底面；退化轮廓 → None；
4. high=None → 水面按海平面 0 落地；
5. scene_vector → understand → geometry 端到端（Pipeline + registry 分发）。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.schemas import (
    GeometryOutput,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.schemas.common import ElevationRange, Polygon
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.ocean.mesh_build import (
    OceanMeshBuildStage,
    build_region_geometry,
)
from xasset.pipeline.stages.understand.ocean.ocean_understand import (
    OceanUnderstandStage,
)
from xasset.tools.geometry.extrude import quad_area

RECT = [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (0.0, 5.0)]   # 50 m²
L_SHAPE = [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (5.0, 5.0),
           (5.0, 10.0), (0.0, 10.0)]


def _region(region_id="r1", points=RECT, *, low=-120.0, high=0.0,
            region_type="deep_water"):
    return SceneRegion(
        region_id=region_id,
        region_type=region_type,
        boundary=Polygon(points=points),
        area=50.0,
        elevation=ElevationRange(low=low, high=high),
    )


def _run(regions, scene_type="ocean"):
    understand = UnderstandOutput(scene_type=scene_type, regions=regions)
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    return OceanMeshBuildStage().run(StageInputs(inp, {"understand": understand}))


# ── 负 elevation（水深为负）→ 几何 ────────────────────────────────────

def test_deep_water_negative_elevation_geometry():
    """深海 low=-120 → 海底 y=-120（负值），水面 y=0，界壁从 -120 拉到 0。"""
    out = _run([_region(low=-120.0, high=0.0)])
    assert isinstance(out, GeometryOutput)
    assert out.scene_type == "ocean"
    assert len(out.scene_mesh.regions) == 1
    geom = out.scene_mesh.regions[0]
    assert geom.region_id == "r1"

    # 海底面（floor 槽位，role=seabed）：y = -120，法线 +Y
    seabed = geom.floor
    assert seabed is not None
    assert seabed.role == "seabed"
    assert len(seabed.vertices) == 4
    assert len(seabed.faces) == 2
    assert all(v[1] == pytest.approx(-120.0) for v in seabed.vertices)
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in seabed.normals)

    # 水面（ceiling 槽位，role=water_surface）：y = 0（海平面），法线 −Y
    water = geom.ceiling
    assert water is not None
    assert water.role == "water_surface"
    assert all(v[1] == pytest.approx(0.0) for v in water.vertices)
    assert all(n == pytest.approx((0.0, -1.0, 0.0)) for n in water.normals)

    # 轴：4 条边 → 4 段界壁，上下沿 = [-120, 0]
    assert len(geom.walls) == 4
    for w in geom.walls:
        assert w.kind == "seabed_face"
        sm = w.submeshes[0]
        assert sm.role == "seabed_face"
        ys = sorted({round(v[1], 6) for v in sm.vertices})
        assert ys == [-120.0, 0.0]
        assert len(sm.vertices) == 4 and len(sm.faces) == 2

    # 面覆盖面积 = 50 m²
    assert quad_area(
        [tuple(v) for v in seabed.vertices],
        [tuple(f) for f in seabed.faces],
    ) == pytest.approx(50.0)


def test_shallow_and_reef_negative_elevation():
    """浅滩 -5 / 礁盘 -2：海底 y 分别为 -5 / -2，水面 0。"""
    out = _run([
        _region("shoal", low=-5.0, high=0.0, region_type="shoal"),
        _region("reef", low=-2.0, high=0.0, region_type="reef"),
    ])
    by_id = {r.region_id: r for r in out.scene_mesh.regions}
    assert all(v[1] == pytest.approx(-5.0) for v in by_id["shoal"].floor.vertices)
    assert all(v[1] == pytest.approx(-2.0) for v in by_id["reef"].floor.vertices)
    assert all(v[1] == pytest.approx(0.0) for v in by_id["shoal"].ceiling.vertices)
    assert all(v[1] == pytest.approx(0.0) for v in by_id["reef"].ceiling.vertices)


def test_deep_channel_thousand_meters():
    """水深可达千余米：low=-1200 → 海底 y=-1200。"""
    out = _run([_region("trench", low=-1200.0, high=0.0)])
    seabed = out.scene_mesh.regions[0].floor
    assert all(v[1] == pytest.approx(-1200.0) for v in seabed.vertices)


def test_high_is_above_low_and_in_expected_y_order():
    """所有几何 y 满足 y_high >= y_low；界壁下沿在海底、上沿在水面。"""
    out = _run([_region(low=-120.0, high=0.0)])
    geom = out.scene_mesh.regions[0]
    floor_y = geom.floor.vertices[0][1]
    ceil_y = geom.ceiling.vertices[0][1]
    assert floor_y < ceil_y
    for w in geom.walls:
        sm = w.submeshes[0]
        ys = [v[1] for v in sm.vertices]
        assert min(ys) == pytest.approx(floor_y)
        assert max(ys) == pytest.approx(ceil_y)


def test_island_above_sea_level_high_positive():
    """岛屿 low=0, high=20：海底/底面 y=0，顶面 y=20（露出水面）。"""
    out = _run([_region("island", low=0.0, high=20.0, region_type="island")])
    geom = out.scene_mesh.regions[0]
    assert all(v[1] == pytest.approx(0.0) for v in geom.floor.vertices)
    assert all(v[1] == pytest.approx(20.0) for v in geom.ceiling.vertices)
    for w in geom.walls:
        ys = sorted({round(v[1], 6) for v in w.submeshes[0].vertices})
        assert ys == [0.0, 20.0]


# ── high=None → 水面按海平面 0 落地 ─────────────────────────────────────

def test_high_none_water_surface_at_sea_level():
    """high=None（无明确上界）→ 水面按 0（海平面）落地，不凭空造高度。"""
    out = _run([_region(low=-1000.0, high=None)])
    geom = out.scene_mesh.regions[0]
    assert all(v[1] == pytest.approx(-1000.0) for v in geom.floor.vertices)
    assert geom.ceiling is not None
    assert all(v[1] == pytest.approx(0.0) for v in geom.ceiling.vertices)
    for w in geom.walls:
        ys = sorted({round(v[1], 6) for v in w.submeshes[0].vertices})
        assert ys == [-1000.0, 0.0]


# ── 退化 ──────────────────────────────────────────────────────────────

def test_zero_depth_only_seabed():
    """水深为 0 的岸线（low=0, high=0）：只有海底面，不出水面/界壁。"""
    out = _run([_region("shore", low=0.0, high=0.0, region_type="shoreline")])
    geom = out.scene_mesh.regions[0]
    assert geom.floor is not None
    assert geom.ceiling is None
    assert geom.walls == []


def test_degenerate_polygon_returns_none():
    """轮廓 <3 点 → 不产出 RegionGeometry（不产出空壳）。"""
    region = SceneRegion(
        region_id="tiny",
        region_type="reef",
        boundary=Polygon(points=[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)]),
        area=0.0,
        elevation=ElevationRange(low=-2.0, high=0.0),
    )
    # 三点共线 → 面积 0 → extrude_flat 返回空 → None
    assert build_region_geometry(region) is None


def test_empty_regions():
    out = _run([])
    assert out.scene_mesh.regions == []
    assert out.scene_mesh.walls == []
    assert out.scene_mesh.level_count == 1
    assert out.scene_mesh.building_count == 1


def test_concave_polygon():
    """凹多边形（L 形）：海底面三角化正确（面积 = 75 m²）。"""
    out = _run([_region(points=L_SHAPE, low=-10.0, high=0.0)])
    geom = out.scene_mesh.regions[0]
    assert len(geom.floor.vertices) == 6
    assert len(geom.floor.faces) == 4
    assert quad_area(
        [tuple(v) for v in geom.floor.vertices],
        [tuple(f) for f in geom.floor.faces],
    ) == pytest.approx(75.0)
    assert len(geom.walls) == 6


# ── 契约 / attrs ──────────────────────────────────────────────────────

def test_no_house_shared_walls():
    """海洋没有 house 的共享墙带：SceneMesh.walls 为空，RegionGeometry.walls 是界壁。"""
    out = _run([_region(low=-120.0, high=0.0)])
    assert out.scene_mesh.walls == []
    assert len(out.scene_mesh.regions[0].walls) == 4


def test_stage_attrs_and_contract():
    out = _run([_region(low=-120.0, high=0.0)])
    assert out.attrs["elevation_semantics"] == "depth_below_sea_level"
    assert out.attrs["default_room_height"] == pytest.approx(50.0)
    assert OceanMeshBuildStage.layer == "geometry"
    assert OceanMeshBuildStage.scene_types == ["ocean"]
    assert OceanMeshBuildStage.requires == ["understand"]
    assert OceanMeshBuildStage.output_type is GeometryOutput


def test_indices_valid():
    out = _run([_region(low=-120.0, high=0.0)])
    geom = out.scene_mesh.regions[0]
    meshes = [geom.floor, geom.ceiling] + [w.submeshes[0] for w in geom.walls]
    for sm in meshes:
        for face in sm.faces:
            for idx in face:
                assert 0 <= idx < len(sm.vertices)


# ── 端到端：scene_vector → understand → geometry ──────────────────────

def _ocean_scene_vector():
    return {"rooms": [
        {"id": "deep", "type": "deep_water",
         "floor": [[0, 0], [200, 0], [200, 150], [0, 150]],
         "low": -120, "height": 120},
        {"id": "shoal", "type": "shoal",
         "floor": [[200, 0], [300, 0], [300, 100], [200, 100]],
         "low": -5, "height": 5},
        {"id": "reef", "type": "reef",
         "floor": [[200, 100], [300, 100], [300, 150], [200, 150]],
         "low": -2, "height": 2},
        {"id": "channel", "type": "channel",
         "floor": [[0, 150], [300, 150], [300, 180], [0, 180]],
         "low": -30, "height": 30},
    ]}


def test_scene_vector_end_to_end_understand_geometry():
    """scene_vector → understand（OceanUnderstandStage）→ geometry（OceanMeshBuildStage）。"""
    inp = PipelineInput(
        input_type="vector", scene_type="ocean",
        scene_vector=_ocean_scene_vector(),
    )
    understand = OceanUnderstandStage().run(StageInputs(inp, {}))
    out = OceanMeshBuildStage().run(StageInputs(inp, {"understand": understand}))

    assert len(understand.regions) == 4
    assert len(out.scene_mesh.regions) == 4
    by_id = {r.region_id: r for r in out.scene_mesh.regions}

    # 深海海底 y=-120，水面 y=0
    assert all(v[1] == pytest.approx(-120.0) for v in by_id["deep"].floor.vertices)
    assert all(v[1] == pytest.approx(0.0) for v in by_id["deep"].ceiling.vertices)
    # 浅滩、礁盘、航道
    assert all(v[1] == pytest.approx(-5.0) for v in by_id["shoal"].floor.vertices)
    assert all(v[1] == pytest.approx(-2.0) for v in by_id["reef"].floor.vertices)
    assert all(v[1] == pytest.approx(-30.0) for v in by_id["channel"].floor.vertices)
    # 所有海底都在水面之下（负 elevation 的语义）
    for geom in out.scene_mesh.regions:
        assert all(v[1] < 0 for v in geom.floor.vertices)
        assert all(v[1] == pytest.approx(0.0) for v in geom.ceiling.vertices)


def test_pipeline_registry_routes_ocean():
    """registry 按 scene_type='ocean' 分发到 ocean 的 understand 与 geometry。"""
    registry = create_registry()
    assert registry.get("understand", "ocean").scene_types == ["ocean"]
    assert registry.get("geometry", "ocean").scene_types == ["ocean"]

    inp = PipelineInput(
        input_type="vector", scene_type="ocean",
        scene_vector=_ocean_scene_vector(),
    )
    ctx = Pipeline(registry).run(
        inp, PipelineConfig(scene_type="ocean", stages=["understand", "geometry"])
    )
    assert ctx.status == "done"
    assert sorted(ctx.stage_outputs) == ["geometry", "understand"]
    assert len(ctx.stage_outputs["geometry"].scene_mesh.regions) == 4
