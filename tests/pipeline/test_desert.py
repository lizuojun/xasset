# tests/pipeline/test_desert.py
"""desert（沙漠）场景的 understand + geometry 端到端测试。

覆盖：
1. understand（scene_vector 路线）：dune + oasis + dry_riverbed → SceneRegion 列表；
2. geometry：地貌轮廓 → 地面网格（role=sand_plane，无墙、无顶板、不拉高度）；
3. 端到端：Pipeline(create_registry()) 跑 understand → geometry；
4. 兜底：height 缺省用 data/desert/scene.json 的 default_room_height(20m)；
5. 契约：不新增字段、不改 house 的行为。
"""
from __future__ import annotations

import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.schemas import (
    GeometryOutput,
    RegionGeometry,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.schemas.common import ElevationRange, Polygon
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.desert.mesh_build import (
    DEFAULT_DESERT_HEIGHT,
    DesertMeshBuildStage,
    build_region_geometry,
)
from xasset.pipeline.stages.understand.desert import DesertUnderstandStage
from xasset.tools.geometry.extrude import quad_area


# ── 测试用的 desert scene_vector（沙丘 + 绿洲 + 干河床）──

DUNE_RECT = [[0.0, 0.0], [120.0, 0.0], [120.0, 80.0], [0.0, 80.0]]
OASIS_RECT = [[200.0, 0.0], [240.0, 0.0], [240.0, 40.0], [200.0, 40.0]]
WADI_RECT = [[0.0, 100.0], [200.0, 100.0], [200.0, 130.0], [0.0, 130.0]]

DESERT_VECTOR = {
    "rooms": [
        {"id": "sunset_dune", "type": "dune", "floor": DUNE_RECT, "height": 35.0},
        {"id": "oasis_1", "type": "oasis", "floor": OASIS_RECT, "height": 0.2},
        {"id": "wadi_1", "type": "dry_riverbed", "floor": WADI_RECT},
    ]
}


def _vector_input(scene_vector=None, **kw):
    return PipelineInput(
        input_type="text",
        scene_type="desert",
        scene_vector=scene_vector if scene_vector is not None else DESERT_VECTOR,
        **kw,
    )


def _understand(scene_vector=None, **kw) -> UnderstandOutput:
    inp = _vector_input(scene_vector, **kw)
    return DesertUnderstandStage().run(StageInputs(inp, {}))


def _run_geometry(understand: UnderstandOutput) -> GeometryOutput:
    inp = PipelineInput(input_type="text", scene_type="desert")
    return DesertMeshBuildStage().run(StageInputs(inp, {"understand": understand}))


# ── 1. understand：scene_vector → SceneRegion 列表 ─────────────────────


def test_understand_produces_region_list():
    out = _understand()
    assert isinstance(out, UnderstandOutput)
    assert out.scene_type == "desert"
    assert len(out.regions) == 3
    assert [r.region_id for r in out.regions] == ["sunset_dune", "oasis_1", "wadi_1"]
    assert [r.region_type for r in out.regions] == ["dune", "oasis", "dry_riverbed"]


def test_understand_keeps_region_types_from_scene_vocabulary():
    """region_type 直接取 scene.json 的词表值（开放字符串，不硬编码）。"""
    from xasset.scene.config import load_scene_config

    cfg = load_scene_config("desert")
    out = _understand()
    for r in out.regions:
        assert cfg.has_region_type(r.region_type)


def test_understand_area_matches_polygon():
    """area 由 boundary 多边形算出（米²）：沙丘 120×80、绿洲 40×40、干河床 200×30。"""
    out = _understand()
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["sunset_dune"].area == pytest.approx(120.0 * 80.0)
    assert by_id["oasis_1"].area == pytest.approx(40.0 * 40.0)
    assert by_id["wadi_1"].area == pytest.approx(200.0 * 30.0)
    for r in out.regions:
        assert [tuple(p) for p in r.boundary.points] == [tuple(p) for p in _room_floor(out, r.region_id)]


def _room_floor(out, region_id):
    for room in DESERT_VECTOR["rooms"]:
        if room["id"] == region_id:
            return room["floor"]
    raise AssertionError(f"unknown region {region_id}")


def test_understand_elevation_is_dune_relief_height_relative_to_low():
    """desert 的 elevation 语义是沙丘起伏高度：height 是 low 以上的相对高度。"""
    out = _understand()
    by_id = {r.region_id: r for r in out.regions}
    dune = by_id["sunset_dune"]
    assert dune.elevation.low == pytest.approx(0.0)
    assert dune.elevation.high == pytest.approx(35.0)
    assert by_id["oasis_1"].elevation.high == pytest.approx(0.2)


def test_understand_low_plus_height():
    sv = {"rooms": [{"id": "d", "type": "dune", "floor": DUNE_RECT, "low": 20.0, "height": 30.0}]}
    out = _understand(sv)
    assert out.regions[0].elevation.low == pytest.approx(20.0)
    assert out.regions[0].elevation.high == pytest.approx(50.0)


def test_understand_missing_height_uses_scene_default():
    """height 缺省：用 data/desert/scene.json 的 default_room_height(20m) 补齐。"""
    out = _understand()
    wadi = [r for r in out.regions if r.region_id == "wadi_1"][0]
    assert wadi.elevation.low == pytest.approx(0.0)
    assert wadi.elevation.high == pytest.approx(DEFAULT_DESERT_HEIGHT)
    assert DEFAULT_DESERT_HEIGHT == pytest.approx(20.0)


def test_understand_no_hard_boundary_mode():
    """自然边界（渐变）：记录 boundary_mode，不编造固定边/开口。"""
    out = _understand()
    assert out.attrs["boundary_mode"] == "no_hard_boundary"
    for r in out.regions:
        assert r.semantics.features == []
        assert r.semantics.openings == []
        assert r.semantics.fixed_edges == []


def test_understand_region_type_fallback_from_input():
    sv = {"rooms": [{"id": "x", "floor": DUNE_RECT, "height": 10.0}]}
    out = _understand(sv, region_type="gravel_plain")
    assert out.regions[0].region_type == "gravel_plain"


def test_understand_empty_scene_vector():
    out = _understand({"rooms": []})
    assert out.scene_type == "desert"
    assert out.regions == []


def test_understand_skips_degenerate_floor():
    sv = {"rooms": [
        {"id": "bad", "type": "dune", "floor": [[0.0, 0.0], [1.0, 0.0]], "height": 10.0},
        {"id": "good", "type": "dune", "floor": DUNE_RECT, "height": 10.0},
    ]}
    out = _understand(sv)
    assert [r.region_id for r in out.regions] == ["good"]


def test_understand_image_route_empty_regions_with_stub_segmenter():
    """图片路线：不注入分割器（没有针对沙漠的分割器）；注入空分割器时产出空区域。"""
    from xasset.pipeline.stages.understand.interfaces import StubSegmenter

    stage = DesertUnderstandStage(
        use_multimodal_brain=False,
        segmenter=StubSegmenter(),
    )
    inp = PipelineInput(
        input_type="image",
        scene_type="desert",
        image_url="fake://desert.png",
        constraints={"input_kind": "photo"},
    )
    out = stage.run(StageInputs(inp, {}))
    assert isinstance(out, UnderstandOutput)
    assert out.scene_type == "desert"
    assert out.regions == []


# ── 2. geometry：轮廓 → 地面网格（用 extrude，无墙无顶板）──


def _region(region_id="dune_1", points=None, height=35.0, low=0.0, region_type="dune"):
    return SceneRegion(
        region_id=region_id,
        region_type=region_type,
        boundary=Polygon(points=[tuple(p) for p in (points or DUNE_RECT)]),
        area=9600.0,
        elevation=ElevationRange(low=low, high=height),
    )


def test_geometry_sand_plane_only():
    """geometry：每个地貌分区只有地面（role=sand_plane），没有墙/天花板。"""
    out = _run_geometry(_understand())
    assert isinstance(out, GeometryOutput)
    assert out.scene_type == "desert"
    assert len(out.scene_mesh.regions) == 3
    assert out.scene_mesh.walls == []
    for geom in out.scene_mesh.regions:
        assert geom.floor is not None
        assert geom.floor.role == "sand_plane"
        assert geom.ceiling is None
        assert geom.walls == []
        assert geom.level_base_y == pytest.approx(0.0)


def test_geometry_floor_lies_at_elevation_low():
    out = _run_geometry(_understand())
    for geom in out.scene_mesh.regions:
        assert all(v[1] == pytest.approx(0.0) for v in geom.floor.vertices)


def test_geometry_floor_vertices_and_normals():
    out = _run_geometry(_understand())
    dune = out.scene_mesh.regions[0]
    floor = dune.floor
    assert len(floor.vertices) == 4
    assert len(floor.faces) == 2
    assert len(floor.uvs) == 4
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in floor.normals)


def test_geometry_triangulation_area_matches_region():
    """三角形面积和 = 多边形面积（耳切剖分正确，面积对账）。"""
    out = _run_geometry(_understand())
    for geom in out.scene_mesh.regions:
        floor = geom.floor
        assert quad_area(
            [tuple(v) for v in floor.vertices],
            [tuple(f) for f in floor.faces],
        ) == pytest.approx(geom_area(out, geom.region_id))


def geom_area(out, region_id):
    for room in DESERT_VECTOR["rooms"]:
        if room["id"] == region_id:
            xs = [p[0] for p in room["floor"]]
            zs = [p[1] for p in room["floor"]]
            return (max(xs) - min(xs)) * (max(zs) - min(zs))
    raise AssertionError(region_id)


def test_geometry_concave_polygon_uses_extrude():
    l_shape = [[0.0, 0.0], [4.0, 0.0], [4.0, 2.0], [2.0, 2.0], [2.0, 4.0], [0.0, 4.0]]
    geom = build_region_geometry(_region("l", points=l_shape, height=10.0))
    assert geom is not None
    assert len(geom.floor.vertices) == 6
    assert len(geom.floor.faces) == 4
    assert geom.ceiling is None
    assert geom.walls == []


def test_geometry_height_not_extruded_into_walls():
    """沙丘起伏高度只体现在 elevation 上：不生成竖直面（没有「沙丘顶」侧壁）。"""
    out = _run_geometry(_understand())
    dune = out.scene_mesh.regions[0]
    assert out.scene_mesh.walls == []
    ys = {round(v[1], 6) for v in dune.floor.vertices}
    assert ys == {0.0}
    # 没有任何顶点被抬到 elevation.high（35m）
    assert all(abs(v[1] - 35.0) > 1e-6 for v in dune.floor.vertices)


def test_geometry_default_when_elevation_high_missing():
    """elevation.high 为 None：用 scene.json 的 default_room_height 兜底并记录。"""
    region = SceneRegion(
        region_id="d",
        region_type="dune",
        boundary=Polygon(points=[tuple(p) for p in DUNE_RECT]),
        area=9600.0,
        elevation=ElevationRange(low=0.0, high=None),
    )
    out = _run_geometry(UnderstandOutput(scene_type="desert", regions=[region]))
    assert out.attrs["default_room_height"] == pytest.approx(20.0)
    assert len(out.scene_mesh.regions) == 1


def test_geometry_empty_regions():
    out = _run_geometry(UnderstandOutput(scene_type="desert", regions=[]))
    assert out.scene_mesh.regions == []
    assert out.scene_mesh.walls == []
    assert isinstance(out, GeometryOutput)


def test_geometry_invalid_polygon_skipped_without_crash():
    bad = _region("bad")
    bad = bad.model_copy(
        update={"boundary": Polygon.model_construct(points=[(0.0, 0.0), (1.0, 0.0)])}
    )
    out = _run_geometry(UnderstandOutput(scene_type="desert", regions=[bad]))
    assert out.scene_mesh.regions == []


def test_geometry_degenerate_polygon_skipped():
    out = _run_geometry(UnderstandOutput(
        scene_type="desert",
        regions=[_region("deg", points=[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)], height=10.0)],
    ))
    assert out.scene_mesh.regions == []


# ── 3. 端到端：Pipeline(create_registry()) understand → geometry ────────


def test_end_to_end_desert_pipeline():
    inp = _vector_input()
    ctx = Pipeline(create_registry()).run(
        inp, PipelineConfig(scene_type="desert", stages=["understand", "geometry"])
    )
    assert ctx.status == "done"
    u = ctx.stage_outputs["understand"]
    g = ctx.stage_outputs["geometry"]
    assert isinstance(u, UnderstandOutput)
    assert isinstance(g, GeometryOutput)
    assert len(u.regions) == 3
    assert len(g.scene_mesh.regions) == 3
    assert [x.region_id for x in g.scene_mesh.regions] == [r.region_id for r in u.regions]
    # 每个区域的地面都落在 elevation.low 上
    for rg, sr in zip(g.scene_mesh.regions, u.regions):
        assert all(v[1] == pytest.approx(float(sr.elevation.low)) for v in rg.floor.vertices)


def test_end_to_end_registry_does_not_hijack_house():
    """注册 desert 不影响 house 的分发（house 仍是 MeshBuildStage / house understand）。"""
    registry = create_registry()
    from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage
    from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

    assert isinstance(registry.get("geometry", "house"), MeshBuildStage)
    assert isinstance(registry.get("understand", "house"), SceneUnderstandStage)
    assert not isinstance(registry.get("geometry", "house"), DesertMeshBuildStage)
    assert registry.get("geometry", "desert").scene_types == ["desert"]


def test_stage_contracts():
    assert DesertUnderstandStage.layer == "understand"
    assert DesertUnderstandStage.scene_types == ["desert"]
    assert DesertUnderstandStage.requires == []
    assert DesertUnderstandStage.output_type is UnderstandOutput
    assert DesertMeshBuildStage.layer == "geometry"
    assert DesertMeshBuildStage.scene_types == ["desert"]
    assert DesertMeshBuildStage.requires == ["understand"]
    assert DesertMeshBuildStage.output_type is GeometryOutput


# ── 4. 契约不新增字段 ───────────────────────────────────────────────────


def test_contract_fields_unchanged():
    """契约不新增字段：UnderstandOutput / SceneRegion / GeometryOutput 的字段集合不变。"""
    from xasset.pipeline.schemas import GeometryOutput as G
    from xasset.pipeline.schemas import SceneRegion as R
    from xasset.pipeline.schemas import UnderstandOutput as U

    assert set(U.model_fields) == {"scene_type", "regions", "style", "constraints", "attrs"}
    assert set(R.model_fields) == {
        "region_id", "region_type", "boundary", "area", "elevation",
        "semantics", "priority", "level", "building_id", "attrs",
    }
    assert set(G.model_fields) == {"scene_type", "scene_mesh", "wall_thickness", "attrs"}
    # RegionGeometry 也没有被改
    assert set(RegionGeometry.model_fields) == {
        "region_id", "floor", "ceiling", "walls", "level", "building_id",
        "level_base_y", "attrs",
    }


def test_geometry_output_serializable_json():
    out = _run_geometry(_understand())
    dumped = out.model_dump_json()
    assert '"scene_type":"desert"' in dumped
    assert '"sand_plane"' in dumped
