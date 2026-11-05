# tests/pipeline/test_multimodal_brain.py
"""多模态大脑测试 —— 验证提示词解析与降级行为。

**不依赖真实 LLM**：用假响应测试解析逻辑，
真实调用需要 API key，属于集成测试范畴。
"""
import pytest

from xasset.pipeline.stages.understand.contracts import SemanticPrior
from xasset.pipeline.stages.understand.multimodal import (
    MultimodalUnderstander,
    _extract_json,
    _normalize_type,
    parse_prior,
)


# ── 类型映射 ────────────────────────────────────────────────────────────

def test_normalize_chinese_types():
    assert _normalize_type("客厅") == "living_room"
    assert _normalize_type("主卧") == "bedroom"
    assert _normalize_type("厨房") == "kitchen"
    assert _normalize_type("卫生间") == "bathroom"


def test_normalize_fuzzy_match():
    """'小卧室' 这种带修饰的也能映射。"""
    assert _normalize_type("小卧室") == "bedroom"
    assert _normalize_type("独立书房") == "library"


def test_normalize_english_passthrough():
    assert _normalize_type("bedroom") == "bedroom"


def test_normalize_unknown_returns_empty():
    """映射不上就返回空，不瞎猜。"""
    assert _normalize_type("奇怪的空间") == ""
    assert _normalize_type("") == ""


# ── JSON 提取 ───────────────────────────────────────────────────────────

def test_extract_plain_json():
    text = '{"image_kind": "line_art"}'
    assert _extract_json(text) == {"image_kind": "line_art"}


def test_extract_from_markdown_block():
    """LLM 常把 JSON 包在代码块里。"""
    text = '```json\n{"image_kind": "photo"}\n```'
    assert _extract_json(text) == {"image_kind": "photo"}


def test_extract_with_surrounding_text():
    """前后有多余文字也要能抠出来。"""
    text = '好的，分析如下：\n{"image_kind": "line_art"}\n以上是结果。'
    assert _extract_json(text) == {"image_kind": "line_art"}


def test_extract_invalid_returns_none():
    assert _extract_json("这不是 JSON") is None
    assert _extract_json("{不完整") is None


# ── 先验解析 ────────────────────────────────────────────────────────────

SAMPLE_OUTPUT = """```json
{
  "image_kind": "line_art",
  "region_count": 7,
  "regions": [
    {"location": "左上", "region_type": "厨房", "shape": "矩形", "size_hint": "中"},
    {"location": "中央", "region_type": "客厅", "shape": "矩形", "size_hint": "大"},
    {"location": "右侧", "region_type": "卧室", "shape": "L形", "size_hint": "中"}
  ],
  "description": "一张住宅户型图，含厨房、客厅、卧室"
}
```"""


def test_parse_prior_full():
    prior = parse_prior(SAMPLE_OUTPUT)

    assert prior.image_kind == "line_art"
    assert prior.expected_region_count == 7
    assert len(prior.region_hints) == 3
    assert "户型图" in prior.description


def test_parse_prior_maps_types():
    prior = parse_prior(SAMPLE_OUTPUT)
    types = [h.region_type for h in prior.region_hints]
    assert types == ["kitchen", "living_room", "bedroom"]


def test_parse_prior_keeps_location():
    prior = parse_prior(SAMPLE_OUTPUT)
    assert prior.region_hints[0].location == "左上"
    assert prior.region_hints[1].location == "中央"


def test_parse_prior_handles_missing_count():
    text = '{"image_kind": "photo", "regions": []}'
    prior = parse_prior(text)
    assert prior.expected_region_count is None


def test_parse_prior_handles_garbage():
    """LLM 输出不合格式 → 空先验，不崩。"""
    prior = parse_prior("抱歉我无法分析这张图")
    assert isinstance(prior, SemanticPrior)
    assert prior.expected_region_count is None
    assert prior.region_hints == []


def test_parse_prior_handles_bad_region_items():
    """regions 里有非 dict 项要跳过。"""
    text = '{"region_count": 2, "regions": [{"location": "左"}, "错的", 123]}'
    prior = parse_prior(text)
    assert len(prior.region_hints) == 1


# ── 降级行为 ────────────────────────────────────────────────────────────

def test_understand_returns_empty_prior_without_backend(tmp_path, monkeypatch):
    """没有可用后端时返回空先验，不抛异常、不发慢请求。"""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    img = tmp_path / "x.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")   # 假图片

    brain = MultimodalUnderstander()
    prior = brain.understand(str(img))

    assert isinstance(prior, SemanticPrior)
    assert prior.expected_region_count is None


def test_understand_handles_missing_image():
    """图片不存在 → 空先验。"""
    brain = MultimodalUnderstander()
    prior = brain.understand("/nonexistent/path.png")
    assert isinstance(prior, SemanticPrior)


def test_backend_readiness_check():
    """可用性检查应该是快速的本地判断。"""
    ready = MultimodalUnderstander._is_backend_ready()
    assert isinstance(ready, bool)
