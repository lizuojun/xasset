# tests/pipeline/test_rural_e2e.py
"""rural 端到端测试：scene_vector → understand → geometry。

场景构造：一片农田 + 几间农舍 + 一条乡道（+ 果园、池塘、谷仓、打谷场、
村舍街区），覆盖 data/rural/scene.json 的 8 个 region_type 与：
- 地形起伏（low 数十厘米–数米）随几何顶点体现；
- 立体区域（farmhouse / barn / village_block）出 floor + ceiling + 竖直面；
- 贴地区域（farmland / country_road / pond …）只出地面；
- 多体块（village_block 多个分离地块）逐环拉 mesh；
- 全程不新增契约字段。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.schemas import GeometryOutput, UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.rural.mesh_build import RuralMeshBuildStage
from xasset.pipeline.stages.understand.rural.scene_understand import (
    RuralUnderstandStage,
)

# ── rural 场景矢量：农田 + 几间农舍 + 一条乡道 ─────────────────────────
RURAL_SCENE_VECTOR = {
    "rooms": [
        # 一片农田（贴地：只有地面高程 0.4m）
        {"id": "field_north", "type": "farmland",
         "floor": [[0, 0], [60, 0], [60, 40], [0, 40]],
         "low": 0.4,
         "semantics": {"features": [
             {"id": "gate_north", "kind": "opening", "feature_type": "field_gate",
              "pts": [[28, 0], [32, 0]], "width": 4.0},
             {"id": "bank_north", "kind": "fixed_edge", "feature_type": "irrigation_ditch",
              "seg_start": [0, 40], "seg_end": [60, 40]},
         ]}},
        # 果园（多体块：两块分离的林地）
        {"id": "orchard_east", "type": "orchard",
         "floor": [[70, 0], [100, 0], [100, 30], [70, 30]],
         "rings": [
             [[70, 0], [85, 0], [85, 14], [70, 14]],
             [[90, 16], [100, 16], [100, 30], [90, 30]],
         ],
         "low": 0.6,
         "attrs": {"crop": "apple"}},
        # 几间农舍（立体：地面 0.9m + 建筑 4.5m → high=5.4）
        {"id": "farmhouse_a", "type": "farmhouse",
         "floor": [[2, 50], [12, 50], [12, 60], [2, 60]],
         "low": 0.9, "height": 4.5},
        {"id": "farmhouse_b", "type": "farmhouse",
         "floor": [[16, 50], [24, 50], [24, 58], [16, 58]],
         "low": 1.1, "height": 4.2},
        # 谷仓（立体）
        {"id": "barn_1", "type": "barn",
         "floor": [[30, 50], [38, 50], [38, 56], [30, 56]],
         "low": 1.0, "height": 5.0},
        # 一条乡道（贴地：贯穿南北）
        {"id": "road_1", "type": "country_road",
         "floor": [[60, 0], [66, 0], [66, 120], [60, 120]],
         "low": 0.3},
        # 打谷场（贴地）
        {"id": "threshing_1", "type": "threshing_ground",
         "floor": [[40, 60], [56, 60], [56, 74], [40, 74]],
         "low": 0.8},
        # 池塘（贴地，地面很低的洼地：low 为负）
        {"id": "pond_1", "type": "pond",
         "floor": [[80, 60], [95, 60], [95, 72], [80, 72]],
         "low": -0.4},
        # 村舍街区（多体块：两排房子）
        {"id": "village_1", "type": "village_block",
         "floor": [[0, 100], [40, 100], [40, 115], [0, 115]],
         "rings": [
             [[0, 100], [18, 100], [18, 108], [0, 108]],
             [[22, 100], [40, 100], [40, 108], [22, 108]],
         ],
         "low": 1.2, "height": 6.0},
    ]
}


def _run_stages(scene_vector=RURAL_SCENE_VECTOR):
    inp = PipelineInput(
        input_type="vector", scene_type="rural", scene_vector=scene_vector
    )
    understand = RuralUnderstandStage().run(StageInputs(inp, {}))
    geometry = RuralMeshBuildStage().run(StageInputs(inp, {"understand": understand}))
    return understand, geometry


# ── 端到端 ─────────────────────────────────────────────────────────────

def test_rural_scene_vector_to_geometry_end_to_end():
    understand, geometry = _run_stages()
    assert isinstance(understand, UnderstandOutput)
    assert isinstance(geometry, GeometryOutput)
    assert understand.scene_type == "rural"
    assert geometry.scene_type == "rural"

    # 区域数对：9 个 room（8 个类型；2 间农舍）
    assert len(understand.regions) == 9
    # geometry 每个区域都有几何
    assert len(geometry.scene_mesh.regions) == 9
    assert [g.region_id for g in geometry.scene_mesh.regions] == [
        r.region_id for r in understand.regions
    ]


def test_rural_end_to_end_elevation_semantics():
    understand, geometry = _run_stages()
    by_id = {g.region_id: g for g in geometry.scene_mesh.regions}

    # 农田贴地：y = low = 0.4，没有 ceiling / 墙
    field = by_id["field_north"]
    assert field.floor is not None
    assert all(v[1] == pytest.approx(0.4) for v in field.floor.vertices)
    assert field.ceiling is None
    assert field.walls == []

    # 农舍：地面 low=0.9，顶 high=0.9+4.5=5.4
    house = by_id["farmhouse_a"]
    assert all(v[1] == pytest.approx(0.9) for v in house.floor.vertices)
    assert all(v[1] == pytest.approx(5.4) for v in house.ceiling.vertices)
    assert len(house.walls) == 4

    # 谷仓：low=1.0 → high=6.0
    barn = by_id["barn_1"]
    assert all(v[1] == pytest.approx(1.0) for v in barn.floor.vertices)
    assert all(v[1] == pytest.approx(6.0) for v in barn.ceiling.vertices)

    # 乡道贴地：y = 0.3
    road = by_id["road_1"]
    assert all(v[1] == pytest.approx(0.3) for v in road.floor.vertices)
    assert road.ceiling is None and road.walls == []

    # 池塘：负高程（低洼水面）
    pond = by_id["pond_1"]
    assert all(v[1] == pytest.approx(-0.4) for v in pond.floor.vertices)


def test_rural_end_to_end_multi_body():
    understand, geometry = _run_stages()
    by_id = {g.region_id: g for g in geometry.scene_mesh.regions}

    # 果园：2 个环 → floor 8 顶点（贴地 → high=None 按 ground 语义贴地，
    # low 的 y 值 = 0.6）
    orchard = by_id["orchard_east"]
    assert len(orchard.floor.vertices) == 8
    assert all(v[1] == pytest.approx(0.6) for v in orchard.floor.vertices)
    # orchard 在 ground_region_types（data/rural/scene.json）→ 贴地：无 ceiling / 墙
    assert orchard.ceiling is None
    assert orchard.walls == []

    # 村舍街区：2 个环，立体 → floor 8 顶点、ceiling、竖直面 8 段
    village = by_id["village_1"]
    assert len(village.floor.vertices) == 8
    assert all(v[1] == pytest.approx(1.2) for v in village.floor.vertices)
    assert all(v[1] == pytest.approx(7.2) for v in village.ceiling.vertices)
    assert len(village.walls) == 8


def test_rural_understand_semantics_preserved_to_geometry():
    understand, geometry = _run_stages()
    field = next(r for r in understand.regions if r.region_id == "field_north")
    assert len(field.semantics.openings) == 1
    assert field.semantics.openings[0].feature_type == "field_gate"
    assert len(field.semantics.fixed_edges) == 1
    # attrs 透传
    orchard = next(r for r in understand.regions if r.region_id == "orchard_east")
    assert orchard.attrs["crop"] == "apple"
    assert len(orchard.attrs["rings"]) == 2


def test_rural_via_pipeline_registry():
    """通过 Pipeline + create_registry 的完整分发：understand → geometry。"""
    registry = create_registry()
    pipeline = Pipeline(registry)
    inp = PipelineInput(
        input_type="vector", scene_type="rural", scene_vector=RURAL_SCENE_VECTOR
    )
    ctx = pipeline.run(inp, PipelineConfig(scene_type="rural", stages=["understand", "geometry"]))
    assert ctx.status == "done"
    assert isinstance(ctx.stage_outputs["understand"], UnderstandOutput)
    assert isinstance(ctx.stage_outputs["geometry"], GeometryOutput)
    assert len(ctx.stage_outputs["geometry"].scene_mesh.regions) == 9
