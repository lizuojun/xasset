# tests/scene/test_classify.py
"""场景分类器测试（不依赖真实 LLM —— 测解析逻辑）。"""
import pytest

from xasset.scene.classify import (
    KNOWN_SCENES,
    SceneClassification,
    _parse,
    resolve_scene_type,
)


# ── 解析 ────────────────────────────────────────────────────────────────

def test_parse_valid_output():
    c = _parse('{"scene_type": "urban", "confidence": 0.9, "reason": "街道"}')
    assert c.scene_type == "urban"
    assert c.confidence == pytest.approx(0.9)
    assert c.reason == "街道"


def test_parse_handles_code_block():
    text = '```json\n{"scene_type": "house", "confidence": 0.8}\n```'
    assert _parse(text).scene_type == "house"


def test_parse_unknown_scene_returns_empty():
    """判出我们不认识的场景 → 如实返回空。"""
    c = _parse('{"scene_type": "space_station", "confidence": 0.9}')
    assert c.scene_type == ""
    assert c.source == "unknown"


def test_parse_invalid_json():
    c = _parse("这不是 JSON")
    assert c.scene_type == ""


def test_parse_confidence_clamped():
    c = _parse('{"scene_type": "house", "confidence": 5.0}')
    assert c.confidence == 1.0


# ── 已知场景 ────────────────────────────────────────────────────────────

def test_known_scenes_match_data_dirs():
    """六类场景都在已知列表里。"""
    for s in ("house", "urban", "rural", "mountain", "ocean", "desert"):
        assert s in KNOWN_SCENES


# ── 用户指定优先 ────────────────────────────────────────────────────────

def test_user_specified_wins():
    """用户指定了 → 直接用，不调 LLM。"""
    c = resolve_scene_type(user_scene_type="house")
    assert c.scene_type == "house"
    assert c.source == "user"
    assert c.confidence == 1.0


def test_no_user_specified_falls_back_to_llm(monkeypatch):
    """没指定 → 走 LLM（这里 mock 掉，测调用路径）。"""
    import xasset.scene.classify as mod

    called = {}

    def fake_classify(image=None, text=None, **kw):
        called["ok"] = True
        return SceneClassification(scene_type="urban", confidence=0.7,
                                   source="llm")

    monkeypatch.setattr(mod, "classify_scene", fake_classify)
    c = resolve_scene_type(user_scene_type=None, text="一条街道")
    assert called.get("ok")
    assert c.scene_type == "urban"
    assert c.source == "llm"
