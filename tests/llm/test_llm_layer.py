# tests/llm/test_llm_layer.py
"""LLM 接入层测试 —— 验证"薄翻译层"的定位。

重点：
- 能力声明能拦住不匹配的请求（不发出去才知道失败）
- 不自动降级（决策留给业务层）
- 无可用后端时明确报错，而不是静默返回空
"""
import pytest

from xasset.llm import (
    AnthropicAdapter,
    CapabilityMismatch,
    Capabilities,
    LLMRequest,
    Message,
    OllamaAdapter,
    Part,
    call_llm,
)


# ── 类型 ────────────────────────────────────────────────────────────────

def test_message_text():
    m = Message.user("hello")
    assert m.role.value == "user"
    assert m.parts[0].text == "hello"
    assert not m.has_image


def test_message_with_image():
    m = Message.user("what is this", Part.image_of("x.png"))
    assert m.has_image
    assert len(m.parts) == 2


def test_request_needs_vision():
    text_only = LLMRequest(messages=[Message.user("hi")])
    assert not text_only.needs_vision

    with_image = LLMRequest(
        messages=[Message.user("hi", Part.image_of("x.png"))]
    )
    assert with_image.needs_vision


# ── 能力声明 ────────────────────────────────────────────────────────────

def test_capabilities_reject_vision_when_unsupported():
    cap = Capabilities(vision=False)
    req = LLMRequest(messages=[Message.user("hi", Part.image_of("x.png"))])
    ok, why = cap.supports(req)
    assert not ok
    assert "视觉" in why


def test_capabilities_reject_schema_when_unsupported():
    cap = Capabilities(structured_output=False)
    req = LLMRequest(messages=[Message.user("hi")], schema={"type": "object"})
    ok, why = cap.supports(req)
    assert not ok
    assert "结构化" in why


def test_capabilities_accept_when_supported():
    cap = Capabilities(vision=True, structured_output=True)
    req = LLMRequest(
        messages=[Message.user("hi", Part.image_of("x.png"))],
        schema={"type": "object"},
    )
    ok, _ = cap.supports(req)
    assert ok


# ── 适配器能力声明 ──────────────────────────────────────────────────────

def test_anthropic_declares_vision():
    a = AnthropicAdapter()
    assert a.capabilities.vision is True
    assert a.capabilities.structured_output is True


def test_ollama_defaults_to_no_vision():
    """本地 3B 模型不支持视觉——这是实测的能力边界。"""
    o = OllamaAdapter()
    assert o.capabilities.vision is False


def test_ollama_can_declare_vision():
    """如果装了视觉模型，可以显式开启。"""
    o = OllamaAdapter(supports_vision=True)
    assert o.capabilities.vision is True


# ── 可用性 ──────────────────────────────────────────────────────────────

def test_anthropic_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    assert AnthropicAdapter().available() is False


def test_anthropic_available_with_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert AnthropicAdapter().available() is True


# ── 路由（不降级）───────────────────────────────────────────────────────

class _FakeAdapter:
    """可控的测试适配器。"""

    def __init__(self, name, *, available=True, vision=True, record=None):
        self._name = name
        self._available = available
        self._caps = Capabilities(vision=vision, structured_output=True)
        self._record = record if record is not None else []

    @property
    def name(self):
        return self._name

    @property
    def capabilities(self):
        return self._caps

    def available(self):
        return self._available

    def generate(self, request):
        from xasset.llm import LLMResponse
        self._record.append(self._name)
        return LLMResponse(text=f"from {self._name}", model=self._name)


def test_call_llm_picks_capable_adapter():
    calls = []
    no_vision = _FakeAdapter("novision", vision=False, record=calls)
    vision = _FakeAdapter("vision", vision=True, record=calls)

    req = LLMRequest(messages=[Message.user("x", Part.image_of("a.png"))])
    resp = call_llm(req, adapters=[no_vision, vision])

    assert resp.text == "from vision"
    assert calls == ["vision"]      # 不支持视觉的没被调用


def test_call_llm_skips_unavailable():
    calls = []
    down = _FakeAdapter("down", available=False, record=calls)
    up = _FakeAdapter("up", available=True, record=calls)

    resp = call_llm(LLMRequest(messages=[Message.user("hi")]),
                    adapters=[down, up])
    assert resp.text == "from up"
    assert calls == ["up"]


def test_call_llm_raises_when_no_adapter_fits():
    """没有可用适配器时明确报错，而不是返回空结果。"""
    no_vision = _FakeAdapter("novision", vision=False)
    req = LLMRequest(messages=[Message.user("x", Part.image_of("a.png"))])

    with pytest.raises(CapabilityMismatch) as ei:
        call_llm(req, adapters=[no_vision])
    assert "视觉" in str(ei.value)


def test_call_llm_does_not_auto_fallback_on_error():
    """调用失败不自动换后端——降级是业务决策，不藏在管道里。"""

    class _Failing:
        name = "failing"
        capabilities = Capabilities(vision=True, structured_output=True)

        def available(self):
            return True

        def generate(self, request):
            from xasset.llm import LLMError
            raise LLMError("boom")

    called = []
    backup = _FakeAdapter("backup", record=called)

    req = LLMRequest(messages=[Message.user("hi")])
    with pytest.raises(Exception):
        call_llm(req, adapters=[_Failing(), backup])

    assert called == []      # 备份没被自动调用
