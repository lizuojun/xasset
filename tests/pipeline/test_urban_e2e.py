# tests/pipeline/test_urban_e2e.py
"""urban 端到端测试：scene_vector → understand → geometry（+ Pipeline 注册）。

场景构造：一个小区 —— 几条道路 + 几块建筑基底 + 绿地 / 广场 / 停车场 / 内院 /
水体 / 活动场地（覆盖 data/urban/scene.json 的 8 个 region_type）。

验证：
- understand 产出 SceneRegion 列表（区域数 / 类型 / 面积 / elevation）；
- geometry 把贴地区域拉成地面、建筑基底拉成体块（floor + ceiling + 竖直面）；
- elevation 语义：建筑高度 vs 地面（high=0）落到几何 y 上；
- 全程不新增契约字段；registry 按 scene_type 分发到 urban 的 stage。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.schemas import GeometryOutput, UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.urban.mesh_build import (
    ROLE_BUILDING_FACE,
    ROLE_BUILDING_TOP,
    ROLE_GROUND,
    UrbanMeshBuildStage,
)
from xasset.pipeline.stages.understand.urban.scene_understand import (
    UrbanUnderstandStage,
)

# ── 小区 scene_vector ────────────────────────────────────────────────────
# 布局（XZ 平面，米）：
#   z=0..6   : 主干道 road_1（横穿小区，60m 长 × 6m 宽）
#   z=10..22 : 两栋住宅 building_a（20×12，高 30m）/ building_b（15×10，高 20m）
#   z=30..50 : 中心绿地 green_1（40×20）
#   z=52..62 : 活动场地 playground_1（10×10）
#   x=70..80 : 竖路 road_2（连主干道）
#   z=44..50 : 停车场 parking_1（紧贴绿地北侧）
#   z=64..72 : 广场 plaza_1
#   z=64..70 : 人工湖 water_1
#   z=10..22 : 内院 courtyard_1（楼间）
URBAN_SCENE_VECTOR = {
    "rooms": [
        # 主干道（贴地：只有地面）
        {"id": "road_main", "type": "road",
         "floor": [[0, 0], [60, 0], [60, 6], [0, 6]]},
        # 竖路（贴地）
        {"id": "road_side", "type": "road",
         "floor": [[70, 0], [80, 0], [80, 40], [70, 40]]},
        # 两栋住宅（立体体块：有建筑高度）
        {"id": "building_a", "type": "building_footprint",
         "floor": [[10, 10], [30, 10], [30, 22], [10, 22]],
         "height": 30.0},
        {"id": "building_b", "type": "building_footprint",
         "floor": [[40, 10], [55, 10], [55, 20], [40, 20]],
         "height": 20.0},
        # 中心绿地（贴地：绿色空间）
        {"id": "green_1", "type": "green_space",
         "floor": [[10, 30], [50, 30], [50, 50], [10, 50]]},
        # 活动场地（贴地）
        {"id": "playground_1", "type": "playground",
         "floor": [[52, 30], [62, 30], [62, 40], [52, 40]]},
        # 停车场（贴地，紧贴绿地北侧）
        {"id": "parking_1", "type": "parking",
         "floor": [[10, 44], [40, 44], [40, 50], [10, 50]]},
        # 广场（贴地）
        {"id": "plaza_1", "type": "plaza",
         "floor": [[10, 60], [40, 60], [40, 72], [10, 72]]},
        # 人工湖（贴地）
        {"id": "water_1", "type": "water_feature",
         "floor": [[45, 60], [60, 60], [60, 70], [45, 70]]},
        # 内院（贴地）
        {"id": "courtyard_1", "type": "courtyard",
         "floor": [[32, 10], [38, 10], [38, 22], [32, 22]]},
    ]
}

BUILDING_IDS = {"building_a", "building_b"}
GROUND_IDS = {
    "road_main", "road_side", "green_1", "playground_1",
    "parking_1", "plaza_1", "water_1", "courtyard_1",
}


def _run(scene_vector=URBAN_SCENE_VECTOR):
    """scene_vector → understand → geometry 端到端。"""
    inp = PipelineInput(
        input_type="vector", scene_type="urban", scene_vector=scene_vector,
    )
    understand = UrbanUnderstandStage(use_multimodal_brain=False).run(
        StageInputs(inp, {})
    )
    geometry = UrbanMeshBuildStage().run(
        StageInputs(inp, {"understand": understand})
    )
    return understand, geometry


# ── understand：区域数 / 类型 / 面积 ─────────────────────────────────────

def test_understand_region_count_and_types():
    understand, _ = _run()
    assert isinstance(understand, UnderstandOutput)
    assert understand.scene_type == "urban"
    regions = understand.regions
    # 10 个区域，一个不丢
    assert len(regions) == 10
    assert {r.region_id for r in regions} == BUILDING_IDS | GROUND_IDS
    # 覆盖 8 个 region_type
    types = {r.region_type for r in regions}
    assert types == {
        "road", "plaza", "green_space", "parking",
        "building_footprint", "courtyard", "water_feature", "playground",
    }


def test_understand_areas_are_metric():
    understand, _ = _run()
    by_id = {r.region_id: r for r in understand.regions}
    assert by_id["building_a"].area == pytest.approx(20.0 * 12.0)
    assert by_id["building_b"].area == pytest.approx(15.0 * 10.0)
    assert by_id["road_main"].area == pytest.approx(60.0 * 6.0)
    assert by_id["green_1"].area == pytest.approx(40.0 * 20.0)
    assert by_id["plaza_1"].area == pytest.approx(30.0 * 12.0)


def test_understand_elevation_semantics():
    """urban 的 elevation = 建筑高度：建筑 high=height；贴地 high=0。"""
    understand, _ = _run()
    by_id = {r.region_id: r for r in understand.regions}
    # 建筑：给多少就是多少
    assert by_id["building_a"].elevation.low == pytest.approx(0.0)
    assert by_id["building_a"].elevation.high == pytest.approx(30.0)
    assert by_id["building_b"].elevation.high == pytest.approx(20.0)
    # 贴地：high 落到 low（0）= 只有地面
    for rid in GROUND_IDS:
        assert by_id[rid].elevation.low == pytest.approx(0.0)
        assert by_id[rid].elevation.high == pytest.approx(0.0), rid


# ── geometry：贴地 → 地面；建筑 → 体块 ───────────────────────────────────

def test_geometry_ground_regions_are_ground_only():
    _, geometry = _run()
    assert isinstance(geometry, GeometryOutput)
    assert geometry.scene_type == "urban"
    mesh = geometry.scene_mesh
    assert len(mesh.regions) == 10
    by_id = {g.region_id: g for g in mesh.regions}
    for rid in GROUND_IDS:
        g = by_id[rid]
        assert g.floor is not None and g.floor.role == ROLE_GROUND
        assert g.ceiling is None, f"{rid} 是贴地区域，不应有顶面"
        assert g.walls == [], f"{rid} 是贴地区域，不应有竖直面"
        assert all(v[1] == pytest.approx(0.0) for v in g.floor.vertices)


def test_geometry_buildings_are_blocks_with_height():
    _, geometry = _run()
    by_id = {g.region_id: g for g in geometry.scene_mesh.regions}
    for rid, height in (("building_a", 30.0), ("building_b", 20.0)):
        g = by_id[rid]
        assert g.floor is not None and g.floor.role == ROLE_GROUND
        assert g.ceiling is not None and g.ceiling.role == ROLE_BUILDING_TOP
        assert all(v[1] == pytest.approx(height) for v in g.ceiling.vertices)
        assert len(g.walls) == 4
        for wall in g.walls:
            assert wall.kind == ROLE_BUILDING_FACE
            sm = wall.submeshes[0]
            ys = [v[1] for v in sm.vertices]
            assert min(ys) == pytest.approx(0.0)
            assert max(ys) == pytest.approx(height)


def test_geometry_counts_and_ordering():
    _, geometry = _run()
    mesh = geometry.scene_mesh
    assert mesh.level_count == 1
    assert mesh.building_count == 1        # 小区级场景：building_id 未细分 → 默认 building_0
    assert [g.region_id for g in mesh.regions] == [
        r["id"] for r in URBAN_SCENE_VECTOR["rooms"]
    ]
    # urban 没有房间级共享墙带
    assert mesh.walls == []
    # 场景级 attrs 记下 default_room_height 与贴地名单
    assert geometry.attrs["default_room_height"] == pytest.approx(15.0)
    assert "road" in geometry.attrs["ground_region_types"]


def test_geometry_building_count_per_footprint_id():
    """给每个建筑不同的 building_id → building_count = 2。"""
    sv = {"rooms": [
        {"id": "a", "type": "building_footprint",
         "floor": [[0, 0], [20, 0], [20, 12], [0, 12]], "height": 30,
         "building_id": "tower_a"},
        {"id": "b", "type": "building_footprint",
         "floor": [[30, 0], [50, 0], [50, 12], [30, 12]], "height": 20,
         "building_id": "tower_b"},
    ]}
    understand, geometry = _run(sv)
    assert understand.regions[0].building_id == "tower_a"
    assert geometry.scene_mesh.building_count == 2
    assert [g.region_id for g in geometry.scene_mesh.regions_of_building("tower_a")] == ["a"]


def test_building_without_height_gets_default_15():
    """一辆不给 height 的建筑基底：几何顶面 = 15m（scene.json default_room_height）。"""
    sv = {"rooms": [
        {"id": "b", "type": "building_footprint",
         "floor": [[0, 0], [20, 0], [20, 12], [0, 12]]},
    ]}
    understand, geometry = _run(sv)
    assert understand.regions[0].elevation.high is None
    g = geometry.scene_mesh.regions[0]
    assert g.ceiling is not None
    assert all(v[1] == pytest.approx(15.0) for v in g.ceiling.vertices)


# ── Pipeline：registry 按 scene_type 分发到 urban 的 stage ───────────────

def test_registry_dispatches_urban_stages():
    registry = create_registry(urban=True)
    assert registry.get("understand", "urban").__class__ is UrbanUnderstandStage
    assert registry.get("geometry", "urban").__class__ is UrbanMeshBuildStage
    # house 仍分发到 house 的 stage（不受影响）
    from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage
    from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
    assert registry.get("understand", "house").__class__ is SceneUnderstandStage
    assert registry.get("geometry", "house").__class__ is MeshBuildStage


def test_pipeline_runs_understand_then_geometry():
    """走 Pipeline 执行器：understand → geometry 两步都产出契约类型。"""
    registry = create_registry(urban=True)
    inp = PipelineInput(
        input_type="vector", scene_type="urban",
        scene_vector=URBAN_SCENE_VECTOR,
    )
    config = PipelineConfig(scene_type="urban", stages=["understand", "geometry"])
    ctx = Pipeline(registry).run(inp, config)

    assert ctx.status == "done"
    understand = ctx.stage_outputs["understand"]
    geometry = ctx.stage_outputs["geometry"]
    assert isinstance(understand, UnderstandOutput)
    assert isinstance(geometry, GeometryOutput)
    assert len(understand.regions) == 10
    assert len(geometry.scene_mesh.regions) == 10


def test_urban_does_not_regress_house_default_registry():
    """默认 create_registry()：house 仍分发到 house 的 stage（urban 默认也已注册）。"""
    registry = create_registry()
    from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage
    from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
    assert registry.get("geometry", "house").__class__ is MeshBuildStage
    assert registry.get("understand", "house").__class__ is SceneUnderstandStage
    # urban 默认已注册（urban 的 understand/geometry 可用）
    assert registry.get("geometry", "urban").__class__ is UrbanMeshBuildStage
    assert registry.get("understand", "urban").__class__ is UrbanUnderstandStage
