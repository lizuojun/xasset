# tests/pipeline/test_urban_understand.py
"""urban（城市/室外）understand 测试：scene_vector 路线 + elevation 语义。

覆盖：
1. scene_vector → SceneRegion（区域数 / region_type / 面积 / elevation）；
2. elevation 语义（urban = 建筑高度）：
   - building_footprint 给 height → elevation.high = low + height；
   - 贴地区域（road/plaza/…）不给 height → high 落到 low（= 0，只有地面）；
   - building_footprint 不给 height → high 仍为 None（geometry 用 15m 兜底）；
   - low 给了 → 地面高度；
3. 分组字段（level / building_id）透传（与 house 同契约）；
4. 图片路线：默认 StubSegmenter → 空产物（能力边界如实声明），不崩；
5. 阶段契约：scene_types = ["urban"]、requires = []、output_type 不变；
   不改 house 的行为（house 的 SceneUnderstandStage 仍走阈值分割器）。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import SceneRegion, UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
from xasset.pipeline.stages.understand.urban.scene_understand import (
    UrbanUnderstandStage,
)

# ── 素材 ────────────────────────────────────────────────────────────────

#: 一条横穿小区的道路（开放带：长 60m、宽 6m）
ROAD = [[0, 0], [60, 0], [60, 6], [0,6]]
#: 两栋建筑基底
BLDG_A = [[10, 10], [30, 10], [30, 22], [10, 22]]
BLDG_B = [[40, 10], [55, 10], [55, 20], [40, 20]]
#: 一块绿地 + 一块活动场地
GREEN = [[10, 30], [50, 30], [50, 50], [10, 50]]
PLAY = [[30, 52], [40, 52], [40, 62], [30, 62]]


def _sv(rooms):
    return {"rooms": rooms}


def _run(scene_vector, *, scene_type="urban", constraints=None):
    inp = PipelineInput(
        input_type="vector",
        scene_type=scene_type,
        scene_vector=scene_vector,
        constraints=constraints or {},
    )
    return UrbanUnderstandStage(use_multimodal_brain=False).run(StageInputs(inp, {}))


# ── scene_vector → SceneRegion ──────────────────────────────────────────

def test_scene_vector_produces_regions():
    out = _run(_sv([
        {"id": "road_1", "type": "road", "floor": ROAD},
        {"id": "bldg_a", "type": "building_footprint", "floor": BLDG_A, "height": 30},
        {"id": "bldg_b", "type": "building_footprint", "floor": BLDG_B},
        {"id": "park_1", "type": "green_space", "floor": GREEN},
        {"id": "play_1", "type": "playground", "floor": PLAY},
    ]))
    assert isinstance(out, UnderstandOutput)
    assert [r.region_id for r in out.regions] == [
        "road_1", "bldg_a", "bldg_b", "park_1", "play_1",
    ]
    by_id = {r.region_id: r for r in out.regions}

    # region_type 是 urban 词表里的开放字符串
    assert by_id["road_1"].region_type == "road"
    assert by_id["bldg_a"].region_type == "building_footprint"
    assert by_id["park_1"].region_type == "green_space"

    # 面积由多边形确定性算出（60×6 = 360；20×12 = 240；15×10 = 150）
    assert by_id["road_1"].area == pytest.approx(360.0)
    assert by_id["bldg_a"].area == pytest.approx(240.0)
    assert by_id["bldg_b"].area == pytest.approx(150.0)
    assert by_id["park_1"].area == pytest.approx(800.0)


def test_region_contract_fields_untouched():
    """不新增字段：产出的 SceneRegion 就是契约里那几个字段。"""
    out = _run(_sv([{"id": "r1", "type": "road", "floor": ROAD}]))
    region = out.regions[0]
    assert isinstance(region, SceneRegion)
    assert set(SceneRegion.model_fields) >= {"region_id", "region_type", "boundary",
                                              "area", "elevation", "semantics",
                                              "priority", "level", "building_id", "attrs"}
    # 没有多余字段（pydantic 默认忽略未知字段；这里确认边界与面积都在）
    assert len(region.boundary.points) >= 3
    assert region.semantics.features == []


def test_region_id_defaults_when_missing():
    """没给 id 时按 house 同一规则生成 ``room_<idx>``（scene_vector 形状统一）。"""
    out = _run(_sv([{"type": "road", "floor": ROAD}]))
    assert out.regions[0].region_id == "room_0"


def test_degenerate_polygon_skipped():
    out = _run(_sv([
        {"id": "bad", "type": "road", "floor": [[0, 0], [1, 0]]},   # <3 点
        {"id": "ok", "type": "road", "floor": ROAD},
    ]))
    assert [r.region_id for r in out.regions] == ["ok"]


def test_region_type_falls_back_to_pipeline_input():
    inp = PipelineInput(
        input_type="vector",
        scene_type="urban",
        scene_vector=_sv([{"id": "r1", "floor": ROAD}]),
        region_type="plaza",
    )
    out = UrbanUnderstandStage(use_multimodal_brain=False).run(StageInputs(inp, {}))
    assert out.regions[0].region_type == "plaza"


# ── elevation 语义：建筑高度 ─────────────────────────────────────────────

def test_building_footprint_height_is_elevation_high():
    """建筑基底：height 是「low 以上的建筑高度」→ high = low + height。"""
    out = _run(_sv([
        {"id": "b", "type": "building_footprint", "floor": BLDG_A, "height": 30},
    ]))
    elev = out.regions[0].elevation
    assert elev.low == pytest.approx(0.0)
    assert elev.high == pytest.approx(30.0)


def test_building_footprint_height_relative_to_low():
    """low 给了（地形高程）：high = low + height，与 house 同一换算。"""
    out = _run(_sv([
        {"id": "b", "type": "building_footprint", "floor": BLDG_A,
         "low": 1.5, "height": 30},
    ]))
    elev = out.regions[0].elevation
    assert elev.low == pytest.approx(1.5)
    assert elev.high == pytest.approx(31.5)


def test_building_footprint_without_height_leaves_high_none():
    """建筑基底没给 height：high 保持 None（交由 geometry 用 default_room_height 兜底）。"""
    out = _run(_sv([
        {"id": "b", "type": "building_footprint", "floor": BLDG_A},
    ]))
    assert out.regions[0].elevation.high is None


def test_ground_region_defaults_to_zero_height():
    """贴地区域（road/plaza/green_space/…）不给 height：high 落到 low（= 0）。"""
    for rt in ("road", "plaza", "green_space", "parking", "courtyard",
               "water_feature", "playground"):
        out = _run(_sv([{"id": "g", "type": rt, "floor": ROAD}]))
        elev = out.regions[0].elevation
        assert elev.low == pytest.approx(0.0)
        assert elev.high == pytest.approx(0.0), f"{rt} 的 high 应为 0（只有地面）"


def test_ground_region_low_is_ground_height():
    """贴地区域给了 low：high 落到 low（地面高度），不是 0。"""
    out = _run(_sv([
        {"id": "g", "type": "playground", "floor": PLAY, "low": 0.5},
    ]))
    assert out.regions[0].elevation.low == pytest.approx(0.5)
    assert out.regions[0].elevation.high == pytest.approx(0.5)


def test_ground_region_with_explicit_height_keeps_it():
    """贴地区域显式给了 height（如抬高 2m 的平台）：以它为 high = low + height。"""
    out = _run(_sv([
        {"id": "g", "type": "plaza", "floor": ROAD, "height": 2.0},
    ]))
    assert out.regions[0].elevation.high == pytest.approx(2.0)


def test_constraints_room_height_overrides():
    """constraints["room_height"] 全局覆盖（与 house 同名语义）：height 优先。"""
    out = _run(
        _sv([{"id": "g", "type": "plaza", "floor": ROAD}]),
        constraints={"room_height": 3.0},
    )
    assert out.regions[0].elevation.high == pytest.approx(3.0)


# ── 分组字段 ─────────────────────────────────────────────────────────────

def test_grouping_fields_pass_through():
    out = _run(_sv([
        {"id": "a1", "type": "building_footprint", "floor": BLDG_A,
         "height": 30, "building_id": "tower_A", "level": 0},
        {"id": "b1", "type": "building_footprint", "floor": BLDG_B,
         "height": 20, "building_id": "tower_B", "level": 1},
    ]))
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["a1"].building_id == "tower_A"
    assert by_id["b1"].building_id == "tower_B"
    assert by_id["a1"].level == 0
    assert by_id["b1"].level == 1


def test_grouping_defaults():
    out = _run(_sv([{"id": "r1", "type": "road", "floor": ROAD}]))
    assert out.regions[0].building_id == "building_0"
    assert out.regions[0].level == 0


# ── 图片路线：能力边界 ───────────────────────────────────────────────────

def test_image_route_default_segmenter_is_stub(tmp_path):
    """图片路线：默认 StubSegmenter（urban 图不适用阈值分割器）→ 空产物，不崩。"""
    img = tmp_path / "site.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    inp = PipelineInput(
        input_type="image", scene_type="urban", image_url=str(img),
    )
    out = UrbanUnderstandStage(use_multimodal_brain=False).run(StageInputs(inp, {}))
    assert out.regions == []
    assert out.scene_type == "urban"
    # 走完了技法骨架（有 trace）
    assert "technique_trace" in out.attrs
    assert out.attrs["technique_trace"]["outcome"] in ("converged", "max_iter")


def test_image_route_accepts_injected_segmenter(tmp_path):
    """图片路线可注入真实分割器（SAM 类）：Stage 代码不用改。"""
    from xasset.pipeline.stages.understand.contracts import RegionMask

    class _FixedSegmenter:
        supported_kinds = ("drawing",)

        def segment(self, image, *, prior=None, input_kind="drawing"):
            return [RegionMask([[True] * 30 for _ in range(30)], origin_px=(0, 0))]

    img = tmp_path / "site.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    inp = PipelineInput(
        input_type="image", scene_type="urban", image_url=str(img),
        constraints={"input_kind": "drawing"},
    )
    stage = UrbanUnderstandStage(
        use_multimodal_brain=False, segmenter=_FixedSegmenter(),
    )
    out = stage.run(StageInputs(inp, {}))
    assert len(out.regions) == 1
    assert out.regions[0].boundary.points
    # 图片路线拿不到逐区域高度：贴地/立体由 region_type 决定（region_type 为空 → None）
    assert out.regions[0].region_type == ""


def test_image_route_without_input_kind_is_rejected(tmp_path):
    """没指定 input_kind 又没大脑判断 → 拒绝，不硬切。

    （旧行为是默认 drawing；那样彩图/照片会被当线条图硬切 → 静默出错）
    """
    from xasset.pipeline.stages.understand.contracts import RegionMask

    class _FixedSegmenter:
        supported_kinds = ("drawing",)

        def segment(self, image, *, prior=None, input_kind="drawing"):
            return [RegionMask([[True] * 30 for _ in range(30)], origin_px=(0, 0))]

    img = tmp_path / "site.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    inp = PipelineInput(
        input_type="image", scene_type="urban", image_url=str(img),
    )
    stage = UrbanUnderstandStage(
        use_multimodal_brain=False, segmenter=_FixedSegmenter(),
    )
    out = stage.run(StageInputs(inp, {}))
    assert out.regions == []
    assert out.attrs["technique_trace"].get("unsupported_reason")


# ── 阶段契约 / 与 house 的关系 ───────────────────────────────────────────

def test_stage_contract():
    assert UrbanUnderstandStage.layer == "understand"
    assert UrbanUnderstandStage.scene_types == ["urban"]
    assert UrbanUnderstandStage.requires == []
    assert UrbanUnderstandStage.output_type is UnderstandOutput


def test_house_default_segmenter_is_unchanged():
    """不改 house：house 的 SceneUnderstandStage 仍默认用阈值分割器。"""
    from xasset.pipeline.stages.understand.segmenters import ThresholdRegionSegmenter

    house = SceneUnderstandStage(use_multimodal_brain=False)
    assert isinstance(house._segmenter, ThresholdRegionSegmenter)
    # urban 默认不是阈值分割器
    urban = UrbanUnderstandStage(use_multimodal_brain=False)
    assert not isinstance(urban._segmenter, ThresholdRegionSegmenter)


def test_house_scene_vector_behavior_unchanged():
    """house 的 scene_vector 解析仍按原语义（high = height，缺省 → None）。"""
    inp = PipelineInput(
        input_type="vector", scene_type="house",
        scene_vector=_sv([
            {"id": "living", "type": "living_room",
             "floor": [[0, 0], [4, 0], [4, 3], [0, 3]], "height": 2.8},
            {"id": "bedroom", "type": "bedroom",
             "floor": [[5, 0], [8, 0], [8, 3], [5, 3]]},
        ]),
    )
    out = SceneUnderstandStage(use_multimodal_brain=False).run(StageInputs(inp, {}))
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["living"].elevation.high == pytest.approx(2.8)
    # house 没配 ground_region_types → high 缺省仍为 None（不落到 0）
    assert by_id["bedroom"].elevation.high is None


def test_urban_config_region_types_used_by_stage():
    """urban 的 region_type 词表来自 scene.json：每个词表类型都能被 understand 接受。"""
    from xasset.scene.config import load_scene_config

    cfg = load_scene_config("urban")
    rooms = [
        {"id": f"r_{rt}", "type": rt, "floor": ROAD}
        for rt in cfg.region_type_names()
    ]
    out = _run(_sv(rooms))
    assert [r.region_type for r in out.regions] == cfg.region_type_names()
