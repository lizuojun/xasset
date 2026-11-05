# tests/llm/test_diagnostics.py
"""LLM 配置自检测试。"""
import pytest

from xasset.llm import (
    ENV_PRESETS,
    LLMStatus,
    check_llm_ready,
    print_env_guide,
)


def test_check_returns_status_per_backend():
    results = check_llm_ready(verbose=False)
    assert len(results) >= 2
    names = [r.adapter for r in results]
    assert any("Anthropic" in n for n in names)
    assert any("Ollama" in n for n in names)


def test_anthropic_reports_missing_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    results = check_llm_ready(verbose=False)
    a = next(r for r in results if r.adapter == "Anthropic")
    assert a.key_configured is False
    assert "未配" in a.note


def test_anthropic_reports_configured_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-xxx")
    results = check_llm_ready(verbose=False)
    a = next(r for r in results if r.adapter == "Anthropic")
    assert a.key_configured is True


def test_anthropic_declares_vision():
    results = check_llm_ready(verbose=False)
    a = next(r for r in results if r.adapter == "Anthropic")
    assert a.vision is True


def test_ollama_reports_no_vision():
    """本地 3B 模型不支持视觉——自检要说清楚。"""
    results = check_llm_ready(verbose=False)
    o = next(r for r in results if "Ollama" in r.adapter)
    assert o.vision is False


def test_status_line_readable():
    st = LLMStatus(
        adapter="Test",
        endpoint="http://x",
        model="m",
        key_configured=True,
        reachable=True,
        vision=True,
        structured=True,
    )
    line = st.line()
    assert "Test" in line
    assert "vision" in line
    assert "可达=True" in line


def test_env_presets_exist():
    assert "company" in ENV_PRESETS
    assert "home" in ENV_PRESETS
    # 家里必须配 key
    assert "ANTHROPIC_API_KEY" in ENV_PRESETS["home"]["env"]


def test_home_preset_uses_official_endpoint():
    home = ENV_PRESETS["home"]["env"]
    assert "api.anthropic.com" in home["ANTHROPIC_BASE_URL"]


def test_company_preset_uses_local_proxy():
    company = ENV_PRESETS["company"]["env"]
    assert "127.0.0.1" in company["ANTHROPIC_BASE_URL"]


def test_print_env_guide_runs(capsys):
    print_env_guide("home")
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY" in out
    assert "setx" in out


def test_print_env_guide_unknown(capsys):
    print_env_guide("nonexistent")
    out = capsys.readouterr().out
    assert "未知环境预设" in out
