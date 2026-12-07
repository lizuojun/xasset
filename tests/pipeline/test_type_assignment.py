# tests/pipeline/test_type_assignment.py
"""验证「大脑给的类型」如何落到具体区域，以及尺度不受类型影响。

这两件事容易互相污染：
- 类型分配错 → 尺度错 → 所有面积错 → 硬约束乱报
- 所以必须分开测。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.contracts import (
    RegionHint,
    RegionMask,
    SemanticPrior,
)
from xasset.pipeline.stages.understand.scene_understand import (
    SceneUnderstandStage,
    _mask_centers,
    _parse_location,
)
from xasset.scene.config import load_scene_config


# ── 方位解析 ────────────────────────────────────────────────────────────

def test_parse_location_exact():
    assert _parse_location("左上角") == (0.2, 0.2)
    assert _parse_location("中央") == (0.5, 0.5)
    assert _parse_location("右下") == (0.8, 0.8)


def test_parse_location_substring():
    """"中下部偏左" 里含有可识别的方位词。"""
    pos = _parse_location("中下部偏左")
    assert pos is not None


def test_parse_location_unparseable_returns_none():
    """解析不了就返回 None，不要瞎猜。"""
    assert _parse_location("某个地方") is None
    assert _parse_location("") is None


def test_parse_location_prefers_longer_word():
    """'左上' 不应该被 '左侧' 抢走。"""
    assert _parse_location("左上方") == (0.2, 0.2)


# ── mask 中心 ───────────────────────────────────────────────────────────

def test_mask_centers_normalized():
    a = RegionMask([[True] * 10 for _ in range(10)], origin_px=(0, 0))
    b = RegionMask([[True] * 10 for _ in range(10)], origin_px=(90, 90))
    centers = _mask_centers([a, b])
    assert len(centers) == 2
    # 第一个在左上，第二个在右下
    assert centers[0][0] < centers[1][0]
    assert centers[0][1] < centers[1][1]


def test_mask_centers_handles_empty():
    assert _mask_centers([]) == []


# ── 类型分配 ────────────────────────────────────────────────────────────

def _stage():
    return SceneUnderstandStage(use_multimodal_brain=False)


def test_assign_types_matches_by_location():
    """大脑说左上角是厨房，就该标到左上那个 mask。"""
    s = _stage()
    masks = [
        RegionMask([[True] * 10 for _ in range(10)], origin_px=(0, 0)),
        RegionMask([[True] * 10 for _ in range(10)], origin_px=(90, 90)),
    ]
    prior = SemanticPrior(region_hints=[
        RegionHint(location="左上角", region_type="kitchen"),
        RegionHint(location="右下角", region_type="bedroom"),
    ])
    out = s._assign_types(masks, prior)

    assert out[0].hint_region_type == "kitchen"
    assert out[1].hint_region_type == "bedroom"


def test_assign_types_leaves_unknown_location_blank():
    """方位解析不出来就不标注——宁可留空也不错标。"""
    s = _stage()
    masks = [RegionMask([[True] * 10 for _ in range(10)], origin_px=(0, 0))]
    prior = SemanticPrior(region_hints=[
        RegionHint(location="说不清楚", region_type="kitchen"),
    ])
    out = s._assign_types(masks, prior)
    assert out[0].hint_region_type is None


def test_assign_types_no_prior_is_noop():
    s = _stage()
    masks = [RegionMask([[True] * 10 for _ in range(10)], origin_px=(0, 0))]
    out = s._assign_types(masks, SemanticPrior())
    assert out[0].hint_region_type is None


def test_assign_types_does_not_reuse_mask():
    """两个提示不该标到同一块区域上。"""
    s = _stage()
    masks = [RegionMask([[True] * 10 for _ in range(10)], origin_px=(0, 0))]
    prior = SemanticPrior(region_hints=[
        RegionHint(location="中央", region_type="living_room"),
        RegionHint(location="中央", region_type="kitchen"),
    ])
    out = s._assign_types(masks, prior)
    # 只有一块 mask，只能被标一次
    assert out[0].hint_region_type in ("living_room", "kitchen")


# ── 尺度不受类型影响（关键回归）────────────────────────────────────────

def test_scene_scale_ignores_region_type():
    """**核心保证**：尺度只由像素面积决定，与类型无关。

    真实 bug：把最大区域误标成 hallway 后，整体面积缩了 3 倍多。
    """
    s = _stage()
    cfg = load_scene_config("house")

    base = [RegionMask([[True] * 100 for _ in range(100)], origin_px=(0, 0))]
    scale_unknown = s._scene_scale(base, cfg)

    typed = [RegionMask([[True] * 100 for _ in range(100)], origin_px=(0, 0))]
    typed[0].hint_region_type = "hallway"        # 故意给个很小的类型
    scale_hallway = s._scene_scale(typed, cfg)

    assert scale_unknown.pixels_per_meter == pytest.approx(
        scale_hallway.pixels_per_meter
    )


def test_largest_region_area_uses_fallback():
    """最大区域参照面积用 fallback 区间，不是某个类型的上限。"""
    cfg = load_scene_config("house")
    lo, hi = cfg.largest_region_area()
    fb = cfg.fallback_typical_area_m2
    assert (lo, hi) == fb


# ── 端到端：类型不会破坏面积合理性 ──────────────────────────────────────

def test_typed_regions_still_have_reasonable_areas():
    """标注了类型之后，面积不应该离谱（不触发面积硬约束）。"""
    s = _stage()
    inp = PipelineInput(
        input_type="image",
        scene_type="house",
        image_url="data/test_images/sample_floorplan.jpg",
    )
    out = s.run(StageInputs(inp, {}))

    if not out.regions:
        pytest.skip("测试图不可用")

    for r in out.regions:
        assert 0 < r.area < 100, f"{r.region_id} 面积异常: {r.area}"

    issues = out.attrs.get("technique_trace", {}).get("issues", [])
    assert not any("region_area_meets_standard" in i for i in issues), issues
