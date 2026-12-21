# tests/pipeline/test_rural_understand.py
"""rural（乡村）understand 阶段测试 —— scene_vector 路线。

覆盖：
1. 8 个 region_type 都能被解析成 SceneRegion（farmland / orchard /
   village_block / threshing_ground / farmhouse / pond / barn / country_road）；
2. elevation 语义是「地形起伏 + 建筑高度」：low=地面高程，height/high=顶面高程（绝对米值）；
3. 多体块（village_block / orchard 的 rings）→ attrs["rings"] + area 合计 + boundary 最大环；
4. 轮廓语义 semantics（田埂口 / 小路口 / 地界 / 水渠）；
5. attrs 透传（契约不新增字段）；
6. 注册表按 scene_type 分发到 RuralUnderstandStage（house 不受影响）。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.rural.scene_understand import (
    RuralUnderstandStage,
)
from xasset.scene.config import load_scene_config


def _run(scene_vector, **kwargs):
    inp = PipelineInput(input_type="vector", scene_type="rural", scene_vector=scene_vector)
    return RuralUnderstandStage(**kwargs).run(StageInputs(inp, {}))


# ── 1. region_type 词表 ────────────────────────────────────────────────

RURAL_REGION_TYPES = [
    "farmland", "orchard", "village_block", "threshing_ground",
    "farmhouse", "pond", "barn", "country_road",
]


def test_rural_scene_config_lists_eight_region_types():
    cfg = load_scene_config("rural")
    assert cfg.scene == "rural"
    for rt in RURAL_REGION_TYPES:
        assert cfg.has_region_type(rt), f"data/rural/scene.json 缺少 {rt}"


def test_understand_parses_all_rural_region_types():
    sv = {"rooms": [
        {"id": f"r{i}", "type": rt,
         "floor": [[i, 0], [i + 2, 0], [i + 2, 2], [i, 2]],
         # 地块类：只给地面高程（地形起伏）
         "low": 0.3 * i}
        for i, rt in enumerate(RURAL_REGION_TYPES)
    ]}
    out = _run(sv)
    assert isinstance(out, UnderstandOutput)
    assert out.scene_type == "rural"
    assert len(out.regions) == len(RURAL_REGION_TYPES)
    assert [r.region_type for r in out.regions] == RURAL_REGION_TYPES


# ── 2. elevation 语义：地形起伏（low）+ 建筑高度（high）─────────────────

def test_elevation_low_is_terrain_height_and_high_is_absolute():
    sv = {"rooms": [
        # 农舍：地面 0.8m（地形起伏）+ 建筑 4.5m → high = 5.3（绝对高程）
        {"id": "house_a", "type": "farmhouse",
         "floor": [[0, 0], [6, 0], [6, 5], [0, 5]],
         "low": 0.8, "height": 4.5},
        # 农田：只有地形起伏（low），high 留空 → 由 geometry 兜底
        {"id": "field_a", "type": "farmland",
         "floor": [[10, 0], [50, 0], [50, 40], [10, 40]],
         "low": 1.2},
    ]}
    out = _run(sv)
    by_id = {r.region_id: r for r in out.regions}

    house = by_id["house_a"]
    assert house.elevation.low == pytest.approx(0.8)
    assert house.elevation.high == pytest.approx(5.3)   # 绝对高程，不是 4.5

    field = by_id["field_a"]
    assert field.elevation.low == pytest.approx(1.2)
    assert field.elevation.high is None                 # 交给 geometry 默认高度


def test_elevation_dict_form_and_high_field():
    sv = {"rooms": [
        {"id": "a", "type": "farmhouse",
         "floor": [[0, 0], [4, 0], [4, 4], [0, 4]],
         "elevation": {"low": 0.5, "high": 3.0}},
        {"id": "b", "type": "barn",
         "floor": [[10, 0], [14, 0], [14, 4], [10, 4]],
         "low": 0.4, "high": 2.9},
    ]}
    out = _run(sv)
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["a"].elevation.low == pytest.approx(0.5)
    assert by_id["a"].elevation.high == pytest.approx(3.0)
    assert by_id["b"].elevation.low == pytest.approx(0.4)
    assert by_id["b"].elevation.high == pytest.approx(2.9)


def test_pond_low_negative_is_allowed():
    """池塘是低洼水面：elevation.low 可以为负（相对基准面）。"""
    sv = {"rooms": [
        {"id": "pond_1", "type": "pond",
         "floor": [[0, 0], [10, 0], [10, 8], [0, 8]],
         "low": -0.6},
    ]}
    out = _run(sv)
    pond = out.regions[0]
    assert pond.elevation.low == pytest.approx(-0.6)
    assert pond.elevation.high is None


# ── 3. 多体块（village_block / orchard）───────────────────────────────

VILLAGE_SV = {"rooms": [
    {"id": "village", "type": "village_block",
     "floor": [[0, 0], [20, 0], [20, 10], [0, 10]],
     "rings": [
         [[0, 0], [6, 0], [6, 5], [0, 5]],
         [[10, 0], [16, 0], [16, 6], [10, 6]],
         [[0, 7], [8, 7], [8, 10], [0, 10]],
     ],
     "low": 0.2},
]}


def test_village_block_rings_go_into_attrs():
    out = _run(VILLAGE_SV)
    region = out.regions[0]
    assert region.region_type == "village_block"
    # 全部环放进 attrs["rings"]
    rings = region.attrs["rings"]
    assert len(rings) == 3
    assert [len(r) for r in rings] == [4, 4, 4]
    # area = 所有环的面积合计：6*5 + 6*6 + 8*3 = 30+36+24 = 90
    assert region.area == pytest.approx(90.0)
    # boundary = 面积最大的一环（6*6=36 → 第二环）
    assert region.boundary.points == [(10.0, 0.0), (16.0, 0.0), (16.0, 6.0), (10.0, 6.0)]


def test_orchard_accepts_bodies_alias():
    sv = {"rooms": [
        {"id": "orchard_1", "type": "orchard",
         "floor": [[0, 0], [10, 0], [10, 10], [0, 10]],
         "bodies": [
             [[0, 0], [4, 0], [4, 4], [0, 4]],
             [[6, 6], [10, 6], [10, 10], [6, 10]],
         ]},
    ]}
    out = _run(sv)
    region = out.regions[0]
    assert len(region.attrs["rings"]) == 2
    assert region.area == pytest.approx(32.0)


def test_non_external_group_type_ignores_rings():
    """farmland 不在 external_groups 里：rings 被忽略，只走 floor 单环。"""
    sv = {"rooms": [
        {"id": "field_1", "type": "farmland",
         "floor": [[0, 0], [30, 0], [30, 20], [0, 20]],
         "rings": [[[0, 0], [10, 0], [10, 10], [0, 10]]]},
    ]}
    out = _run(sv)
    region = out.regions[0]
    assert "rings" not in region.attrs
    assert region.area == pytest.approx(600.0)   # 30*20


def test_single_ring_does_not_duplicate_attrs():
    sv = {"rooms": [
        {"id": "v", "type": "village_block",
         "floor": [[0, 0], [6, 0], [6, 5], [0, 5]],
         "rings": [[[0, 0], [6, 0], [6, 5], [0, 5]]]},
    ]}
    out = _run(sv)
    assert "rings" not in out.regions[0].attrs


# ── 4. 轮廓语义（opening / fixed_edge）────────────────────────────────

def test_semantics_features_are_parsed():
    sv = {"rooms": [
        {"id": "field_a", "type": "farmland",
         "floor": [[0, 0], [30, 0], [30, 20], [0, 20]],
         "semantics": {"features": [
             {"id": "gate_1", "kind": "opening", "feature_type": "field_gate",
              "pts": [[12, 0], [15, 0]], "seg_start": [12, 0], "seg_end": [15, 0],
              "width": 3.0},
             {"id": "ditch_1", "kind": "fixed_edge", "feature_type": "irrigation_ditch",
              "seg_start": [0, 0], "seg_end": [0, 20]},
         ]}},
    ]}
    out = _run(sv)
    region = out.regions[0]
    assert len(region.semantics.features) == 2
    assert len(region.semantics.openings) == 1
    assert region.semantics.openings[0].feature_type == "field_gate"
    assert region.semantics.openings[0].width == pytest.approx(3.0)
    assert len(region.semantics.fixed_edges) == 1
    assert region.semantics.fixed_edges[0].feature_type == "irrigation_ditch"


# ── 5. attrs 透传 ─────────────────────────────────────────────────────

def test_room_attrs_pass_through():
    sv = {"rooms": [
        {"id": "field_a", "type": "farmland",
         "floor": [[0, 0], [30, 0], [30, 20], [0, 20]],
         "attrs": {"crop": "rice", "soil": "clay"}},
    ]}
    out = _run(sv)
    assert out.regions[0].attrs["crop"] == "rice"
    assert out.regions[0].attrs["soil"] == "clay"


# ── 6. 注册表分发 ─────────────────────────────────────────────────────

def test_registry_dispatches_rural_understand():
    from xasset.pipeline.registry import create_registry

    registry = create_registry()
    assert isinstance(registry.get("understand", "rural"), RuralUnderstandStage)
    # house 不受影响：仍走通用 SceneUnderstandStage
    from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

    assert type(registry.get("understand", "house")) is SceneUnderstandStage


def test_degenerate_floor_is_skipped():
    sv = {"rooms": [
        {"id": "bad", "type": "farmland", "floor": [[0, 0], [1, 0]]},
        {"id": "ok", "type": "farmland", "floor": [[0, 0], [5, 0], [5, 5], [0, 5]]},
    ]}
    out = _run(sv)
    assert [r.region_id for r in out.regions] == ["ok"]


def test_empty_scene_vector_returns_empty_regions():
    out = _run({"rooms": []})
    assert isinstance(out, UnderstandOutput)
    assert out.regions == []
