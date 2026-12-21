# tests/pipeline/test_ocean_understand.py
"""ocean（海洋）场景 understand 阶段测试。

覆盖：
1. scene_vector 路线 → SceneRegion 列表（深海 / 浅滩 / 礁盘 / 航道 / 岸线 / 岛屿）；
2. **elevation 是水深（水下为负）**：low=-120 等负值原样落到 elevation.low，
   height（深度）换算 high = low + depth（→ 0 海平面）；
3. 直接给 high（绝对上界）优先；high=0 显式给也认；
4. 图片路线：默认 StubSegmenter（不瞎切海图），空区域；注入真分割器可用；
5. 与契约一致：scene_types=["ocean"]、硬约束门不误报。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.ocean.ocean_understand import (
    OceanUnderstandStage,
)

DEEP = [[0, 0], [200, 0], [200, 150], [0, 150]]       # 30000 m²
SHOAL = [[200, 0], [300, 0], [300, 100], [200, 100]]  # 10000 m²
REEF = [[200, 100], [300, 100], [300, 150], [200, 150]]  # 5000 m²
CHANNEL = [[0, 150], [300, 150], [300, 180], [0, 180]]   # 9000 m²
SHORE = [[600, 0], [650, 0], [650, 100], [600, 100]]     # 5000 m²
ISLAND = [[600, 100], [700, 100], [700, 130], [600, 130]]  # 3000 m²


def _inputs(scene_vector):
    inp = PipelineInput(
        input_type="vector", scene_type="ocean", scene_vector=scene_vector
    )
    return StageInputs(inp, {})


def _scene_vector():
    return {"rooms": [
        {"id": "deep", "type": "deep_water", "floor": DEEP,
         "low": -120, "height": 120},
        {"id": "shoal", "type": "shoal", "floor": SHOAL,
         "low": -5, "height": 5},
        {"id": "reef", "type": "reef", "floor": REEF,
         "low": -2, "height": 2},
        {"id": "channel", "type": "channel", "floor": CHANNEL,
         "low": -30, "height": 30},
        {"id": "shore", "type": "shoreline", "floor": SHORE,
         "low": 0, "height": 0},
        {"id": "island", "type": "island", "floor": ISLAND,
         "low": 0, "high": 20},
    ]}


# ── scene_vector 路线 ────────────────────────────────────────────────

def test_understand_scene_vector_produces_regions():
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    assert isinstance(out, UnderstandOutput)
    assert out.scene_type == "ocean"
    assert len(out.regions) == 6
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["deep"].region_type == "deep_water"
    assert by_id["shoal"].region_type == "shoal"
    assert by_id["reef"].region_type == "reef"
    assert by_id["channel"].region_type == "channel"
    assert by_id["shore"].region_type == "shoreline"
    assert by_id["island"].region_type == "island"


def test_area_is_computed_from_polygon():
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["deep"].area == pytest.approx(30000.0)
    assert by_id["shoal"].area == pytest.approx(10000.0)
    assert by_id["reef"].area == pytest.approx(5000.0)
    assert by_id["channel"].area == pytest.approx(9000.0)
    assert by_id["shore"].area == pytest.approx(5000.0)
    assert by_id["island"].area == pytest.approx(3000.0)


# ── elevation：水深（水下为负）─────────────────────────────────────────

def test_deep_water_elevation_is_negative_depth():
    """深海：low=-120（水下负值），height=120（深度）→ high=0（海平面）。"""
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    deep = {r.region_id: r for r in out.regions}["deep"]
    assert deep.elevation.low == pytest.approx(-120.0)
    assert deep.elevation.high == pytest.approx(0.0)
    assert deep.elevation.low < 0


def test_shallow_elevation_is_negative_depth():
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    by_id = {r.region_id: r for r in out.regions}
    assert by_id["shoal"].elevation.low == pytest.approx(-5.0)
    assert by_id["shoal"].elevation.high == pytest.approx(0.0)
    assert by_id["reef"].elevation.low == pytest.approx(-2.0)
    assert by_id["reef"].elevation.high == pytest.approx(0.0)
    assert by_id["channel"].elevation.low == pytest.approx(-30.0)
    assert by_id["channel"].elevation.high == pytest.approx(0.0)


def test_shoreline_at_sea_level():
    """岸线：low=0, height=0 → high=0（没有水深）。"""
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    shore = {r.region_id: r for r in out.regions}["shore"]
    assert shore.elevation.low == pytest.approx(0.0)
    assert shore.elevation.high == pytest.approx(0.0)


def test_absolute_high_is_honored():
    """直接给 high（绝对上界）优先于 height；岛屿可露出水面（high=20 > 0）。"""
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    island = {r.region_id: r for r in out.regions}["island"]
    assert island.elevation.low == pytest.approx(0.0)
    assert island.elevation.high == pytest.approx(20.0)


def test_high_missing_stays_none():
    """没给 low/height/high → high=None（契约：无明确上界，如开阔水域）。"""
    sv = {"rooms": [
        {"id": "open", "type": "deep_water", "floor": DEEP, "low": -1000},
    ]}
    out = OceanUnderstandStage().run(_inputs(sv))
    open_r = out.regions[0]
    assert open_r.elevation.low == pytest.approx(-1000.0)
    assert open_r.elevation.high is None


def test_negative_low_with_explicit_zero_high_accepted():
    """契约 ElevationRange 注释的写法：low=-120, high=0。"""
    sv = {"rooms": [
        {"id": "deep", "type": "deep_water", "floor": DEEP,
         "low": -120, "high": 0},
    ]}
    out = OceanUnderstandStage().run(_inputs(sv))
    r = out.regions[0]
    assert r.elevation.low == pytest.approx(-120.0)
    assert r.elevation.high == pytest.approx(0.0)


# ── attrs / 语义标记 ──────────────────────────────────────────────────

def test_ocean_semantics_recorded_in_attrs():
    out = OceanUnderstandStage().run(_inputs(_scene_vector()))
    assert out.attrs["boundary_mode"] == "natural"
    assert out.attrs["depth_semantics"] == "below_sea_level"


def test_excluded_degenerate_room_is_recorded():
    """退化轮廓（<3 点）被 normalize 排除，记在 constraints._excluded_room_ids。"""
    sv = {"rooms": [
        {"id": "ok", "type": "deep_water", "floor": DEEP, "low": -10, "height": 10},
        {"id": "bad", "type": "shoal", "floor": [[0, 0], [1, 0]], "low": -1},
    ]}
    out = OceanUnderstandStage().run(_inputs(sv))
    assert [r.region_id for r in out.regions] == ["ok"]
    assert "bad" in out.constraints.get("_excluded_room_ids", [])


# ── 图片路线（能力边界如实声明）──────────────────────────────────────

def test_image_route_uses_stub_segmenter_by_default():
    """图片输入：默认手 = StubSegmenter（不瞎切海图）→ 空区域，不崩。"""
    inp = PipelineInput(input_type="image", scene_type="ocean",
                        image_url="fake://sea_chart.png")
    out = OceanUnderstandStage().run(StageInputs(inp, {}))
    assert isinstance(out, UnderstandOutput)
    assert out.scene_type == "ocean"
    assert out.regions == []


def test_empty_input_returns_empty():
    inp = PipelineInput(input_type="text", scene_type="ocean")
    out = OceanUnderstandStage().run(StageInputs(inp, {}))
    assert out.regions == []


# ── stage 契约属性 ────────────────────────────────────────────────────

def test_stage_contract_attributes():
    assert OceanUnderstandStage.layer == "understand"
    assert OceanUnderstandStage.scene_types == ["ocean"]
    assert OceanUnderstandStage.requires == []
    assert OceanUnderstandStage.output_type is UnderstandOutput
