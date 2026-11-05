# xasset/llm/__init__.py
"""LLM 接入层 —— 薄薄一层翻译，不是框架主干。

## 定位（重要）

**这一层只做翻译，不做决策。**

| 它做 | 它不做 |
|------|--------|
| 把 Message/Part 转成各家 API 格式 | 降级（业务决策） |
| 发请求、解析响应 | 重试（调用方决定） |
| 声明能力（能否看图） | 成本统计（不是核心） |

按项目原则，**该沉淀为本地代码的是通用机制/几何算法/校准判断**，
LLM 接入只是管道，保持最小。

## 用法

```python
from xasset.llm import call_llm, Message, Part, LLMRequest

resp = call_llm(LLMRequest(
    messages=[Message.user("这是什么图？", Part.image_of("plan.png"))],
))
if resp.ok:
    print(resp.text)
```

要指定具体后端：

```python
from xasset.llm import AnthropicAdapter
resp = AnthropicAdapter().generate(request)
```

## 环境变量

| 变量 | 作用 | 默认 |
|------|------|------|
| `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` | 云端鉴权 | 无 |
| `ANTHROPIC_BASE_URL` | 云端端点 | 官方 |
| `XASSET_LLM_MODEL` | 云端模型 | claude-sonnet-4-5 |
| `OLLAMA_HOST` | 本地地址 | http://127.0.0.1:11434 |
| `XASSET_OLLAMA_MODEL` | 本地模型 | llama3.2:3b |

## 能力边界

本机 8GB 显存跑不了多模态。**看图必须走云端**，本地只适合纯文本。
详见 `docs/env-capabilities.json`。
"""
from __future__ import annotations

from xasset.llm.adapter import Capabilities, LLMAdapter
from xasset.llm.adapters.anthropic import AnthropicAdapter
from xasset.llm.adapters.ollama import OllamaAdapter
from xasset.llm.diagnostics import (
    ENV_PRESETS,
    LLMStatus,
    check_llm_ready,
    model_supports_vision,
    print_env_guide,
)
from xasset.llm.types import (
    CapabilityMismatch,
    LLMError,
    LLMRequest,
    LLMResponse,
    Message,
    Part,
    PartKind,
    ProviderUnavailable,
    Role,
)

__all__ = [
    "LLMRequest",
    "LLMResponse",
    "Message",
    "Part",
    "PartKind",
    "Role",
    "LLMError",
    "ProviderUnavailable",
    "CapabilityMismatch",
    "LLMAdapter",
    "Capabilities",
    "AnthropicAdapter",
    "OllamaAdapter",
    "default_adapters",
    "call_llm",
    # 自检
    "check_llm_ready",
    "print_env_guide",
    "model_supports_vision",
    "LLMStatus",
    "ENV_PRESETS",
]


def default_adapters() -> list[LLMAdapter]:
    """按环境装配可用适配器（云端优先，本地兜底）。"""
    return [AnthropicAdapter(), OllamaAdapter()]


def call_llm(
    request: LLMRequest,
    *,
    adapters: list[LLMAdapter] | None = None,
) -> LLMResponse:
    """用一个可用的适配器执行调用。

    **不自动降级**：选出第一个能力匹配且可用的适配器，
    调用失败就把错误抛给调用方——由它决定要不要换个后端重试。

    这样"降级策略"留在业务层，不藏在管道里。
    """
    pool = adapters if adapters is not None else default_adapters()
    reasons: list[str] = []

    for a in pool:
        supported, why = a.capabilities.supports(request)
        if not supported:
            reasons.append(f"{a.name}: {why}")
            continue
        if not a.available():
            reasons.append(f"{a.name}: 不可用")
            continue
        return a.generate(request)

    raise CapabilityMismatch(
        "没有可用适配器：" + ("; ".join(reasons) if reasons else "未配置")
    )
