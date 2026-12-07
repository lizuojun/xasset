# tests/llm/test_diagnostics.py
"""LLM 配置自检测试。"""
import pytest

from xasset.llm import (
    ENV_PRESETS,
    LLMStatus,
    check_llm_ready,
    model_supports_vision,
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
    assert "deepseek" in ENV_PRESETS
    assert "anthropic" in ENV_PRESETS
    # 每个云端预设都必须配 key
    for name in ("home", "deepseek", "anthropic"):
        assert "ANTHROPIC_API_KEY" in ENV_PRESETS[name]["env"]


def test_home_preset_uses_official_endpoint():
    home = ENV_PRESETS["home"]["env"]
    assert "api.deepseek.com" in home["ANTHROPIC_BASE_URL"]


def test_company_preset_uses_local_proxy():
    company = ENV_PRESETS["company"]["env"]
    assert "127.0.0.1" in company["ANTHROPIC_BASE_URL"]


# ── 模型视觉能力检查（关键：防止静默丢弃图片）──────────────────────────

def test_deepseek_flash_supports_vision():
    ok, _ = model_supports_vision("deepseek-flash")
    assert ok is True


def test_deepseek_v4_pro_does_not_support_vision():
    """官方明确：v4-pro 把图片替换成 [Unsupported Image]。"""
    ok, why = model_supports_vision("deepseek-v4-pro")
    assert ok is False
    assert "Unsupported Image" in why or "不支持" in why


def test_claude_models_support_vision():
    for m in ("claude-sonnet-4-5", "claude-opus-4"):
        ok, _ = model_supports_vision(m)
        assert ok is True


# ── 端点相关的映射（关键：同模型名不同端点行为不同）────────────────────

def test_claude_opus_on_deepseek_is_mapped_to_non_vision():
    """DeepSeek 把 claude-opus* 映射到 deepseek-v4-pro，后者不支持看图。

    不区分端点就会误判成"支持视觉"。
    """
    ok, why = model_supports_vision(
        "claude-opus-4", "https://api.deepseek.com/anthropic"
    )
    assert ok is False
    assert "deepseek-v4-pro" in why


def test_claude_opus_on_anthropic_supports_vision():
    ok, _ = model_supports_vision(
        "claude-opus-4", "https://api.anthropic.com"
    )
    assert ok is True


def test_claude_sonnet_on_deepseek_maps_to_flash():
    """claude-sonnet* 映射到 deepseek-flash，支持看图。"""
    ok, _ = model_supports_vision(
        "claude-sonnet-4-5", "https://api.deepseek.com/anthropic"
    )
    assert ok is True


def test_company_proxy_claude_accepted():
    ok, _ = model_supports_vision("claude-sonnet-4-5", "http://127.0.0.1:15721")
    assert ok is True


def test_check_warns_when_model_lacks_vision(monkeypatch):
    """**官方 DeepSeek 端点**上，deepseek-v4-pro 不支持看图，自检要标出来。

    注意：公司内网代理上同名模型是另一回事（实测支持），见下一个测试。
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    monkeypatch.setenv("XASSET_LLM_MODEL", "deepseek-v4-pro")

    results = check_llm_ready(verbose=False)
    a = next(r for r in results if r.adapter == "Anthropic")
    assert a.vision is False
    assert "不支持" in a.note or "Unsupported" in a.note


def test_company_proxy_deepseek_v4_pro_supports_vision(monkeypatch):
    """公司内网代理的 deepseek-v4-pro 实测支持看图（映射到 deepseek-flash）。

    这是真实测量结论：用公司代理请求该模型并附带图片，返回了正确的房间识别。
    不能因为和官方同名就判成不支持。
    """
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:15721")
    monkeypatch.setenv("XASSET_LLM_MODEL", "deepseek-v4-pro")

    results = check_llm_ready(verbose=False)
    a = next(r for r in results if r.adapter == "Anthropic")
    assert a.vision is True


def test_print_env_guide_runs(capsys):
    print_env_guide("home")
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY" in out
    assert "setx" in out


def test_print_env_guide_deepseek_mentions_flash(capsys):
    """DeepSeek 预设要提醒必须用 flash（pro 不支持看图）。"""
    print_env_guide("deepseek")
    out = capsys.readouterr().out
    assert "deepseek-flash" in out
    assert "deepseek-v4-pro" in out


def test_print_env_guide_unknown(capsys):
    print_env_guide("nonexistent")
    out = capsys.readouterr().out
    assert "未知环境预设" in out
