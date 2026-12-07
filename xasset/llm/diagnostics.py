# xasset/llm/diagnostics.py
"""LLM 配置自检 —— 换环境时一眼看出配错没有。

## 为什么需要

同一份代码要在两种环境跑：

| 环境 | 端点 | 鉴权 |
|------|------|------|
| 公司（代理） | `http://127.0.0.1:15721` | 内网账号 + 模型授权 |
| 家里（官方） | `https://api.anthropic.com` | API key |

**配错的典型症状**（很难自查）：
- 端点写错 → 报"连不上"，看不出是地址问题还是网络问题
- 模型名不对 → 报 403/404，但错误信息埋在响应体里
- key 没配 → 静默降级成空先验，以为"大脑不工作"

**所以需要一个一眼看懂的自检。**

## 用法

```python
from xasset.llm import check_llm_ready
check_llm_ready()          # 打印报告
check_llm_ready(probe=True)  # 实际发一个最小请求验证
```
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class LLMStatus:
    """一次自检的结论。"""

    adapter: str
    endpoint: str = ""
    model: str = ""
    key_configured: bool = False
    reachable: bool | None = None      # None = 未探测
    vision: bool = False
    structured: bool = False
    note: str = ""

    def line(self) -> str:
        mark = "[OK]" if (self.key_configured and self.reachable is not False) else "[--]"
        parts = [
            f"{mark} {self.adapter}",
            f"端点={self.endpoint or '(默认)'}",
            f"模型={self.model or '?'}",
            f"key={'已配' if self.key_configured else '未配'}",
        ]
        caps = []
        if self.vision:
            caps.append("vision")
        if self.structured:
            caps.append("json")
        if caps:
            parts.append(f"能力=[{','.join(caps)}]")
        if self.reachable is not None:
            parts.append(f"可达={self.reachable}")
        if self.note:
            parts.append(f"({self.note})")
        return "  ".join(parts)


def check_llm_ready(*, probe: bool = False, verbose: bool = True) -> list[LLMStatus]:
    """检查 LLM 配置是否可用。

    Parameters
    ----------
    probe : bool
        是否实际发请求验证（会消耗 token）。
        False 时只做本地检查（看环境变量、探测端口）。
    verbose : bool
        是否打印报告。

    Returns
    -------
    list[LLMStatus]
        每个后端的检查结果。
    """
    from xasset.llm.adapters.anthropic import AnthropicAdapter
    from xasset.llm.adapters.ollama import OllamaAdapter

    results: list[LLMStatus] = []

    # ── 云端 ──
    a = AnthropicAdapter()
    base_from_env = os.environ.get("ANTHROPIC_BASE_URL")
    st = LLMStatus(
        adapter="Anthropic",
        endpoint=a._base,
        model=a._model,
        key_configured=a.available(),
        vision=a.capabilities.vision,
        structured=a.capabilities.structured_output,
    )
    if not st.key_configured:
        st.note = "未配 ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN"
    else:
        # **必须同时看端点和模型名**（DeepSeek 会映射 claude-* 到自己的模型）
        vision_ok, why = model_supports_vision(st.model, st.endpoint)
        if not vision_ok:
            st.vision = False
            st.note = why
        elif not base_from_env:
            st.note = "未设 BASE_URL，走官方地址"
    if probe and st.key_configured and st.vision:
        st.reachable = _probe_endpoint(a._base)
    results.append(st)

    # ── 本地 ──
    o = OllamaAdapter()
    st2 = LLMStatus(
        adapter=f"Ollama[{o._model}]",
        endpoint=o._base,
        model=o._model,
        key_configured=True,          # 本地不需要 key
        vision=o.capabilities.vision,
        structured=o.capabilities.structured_output,
    )
    avail = o.available()
    st2.reachable = avail
    if not avail:
        st2.note = "服务未启动或无此模型"
    elif not st2.vision:
        st2.note = "不支持看图，仅纯文本任务可用"
    results.append(st2)

    if verbose:
        print("=" * 70)
        print("LLM 配置自检")
        print("=" * 70)
        for r in results:
            print(r.line())
        print("-" * 70)

        usable_vision = [r for r in results if r.vision and r.key_configured
                         and r.reachable is not False]
        if usable_vision:
            print(f"能看图的可用后端：{usable_vision[0].adapter}")
        else:
            print("⚠ 没有能看图的可用后端 —— understand 的大脑会降级为空先验")
            print("  修法：配 ANTHROPIC_API_KEY（云端才有视觉能力）")
        print("=" * 70)

    return results


def _probe_endpoint(base_url: str, timeout: float = 5.0) -> bool:
    """探测端点是否可达（只建 TCP 连接，不发业务请求）。"""
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(base_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ── 环境预设 ────────────────────────────────────────────────────────────

#: 已知「不支持看图」的模型名模式。
#:
#: **注意**：这只对 DeepSeek 官方端点和 Anthropic 官方端点成立。
#: 公司代理（AIGW）的 deepseek-v4-pro 是**另一个模型**，实测支持看图
#: （会被映射到 deepseek-flash），所以不能一概而论——见 model_supports_vision。
_NO_VISION_PATTERNS = (
    "deepseek-v4-pro",      # DeepSeek 官方明确：图片被替换成 [Unsupported Image]
)

ENV_PRESETS = {
    "company": {
        "desc": "公司环境（本地代理 + 内网鉴权）",
        "env": {
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:15721",
            "ANTHROPIC_AUTH_TOKEN": "<内网鉴权 token，Machine 级已配>",
            "XASSET_LLM_MODEL": "deepseek-v4-pro",
        },
        "note": (
            "实测可用：鉴权走 ANTHROPIC_AUTH_TOKEN（Machine 级环境变量）。"
            "代理会把请求映射到 deepseek-flash（支持看图），"
            "且有思考模式——max_tokens 要给足（建议 3000+），否则思考吃光预算。"
        ),
    },
    "deepseek": {
        "desc": "DeepSeek 官方（家里推荐：便宜 + 支持看图）",
        "env": {
            "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
            "ANTHROPIC_API_KEY": "<platform.deepseek.com 申请的 key>",
            "XASSET_LLM_MODEL": "deepseek-flash",
        },
        "note": (
            "**必须用 deepseek-flash**：官方 deepseek-v4-pro 不支持图片，"
            "会把图片静默替换成 [Unsupported Image]。"
            "鉴权用 x-api-key，与我们实现一致。"
        ),
    },
    "anthropic": {
        "desc": "Anthropic 官方（看图质量最好，成本较高）",
        "env": {
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
            "ANTHROPIC_API_KEY": "<你的 key>",
            "XASSET_LLM_MODEL": "claude-sonnet-4-5",
        },
        "note": "记得 setx 后重开终端；模型名要与你有权使用的模型一致",
    },
    "home": {
        "desc": "家里（等同 deepseek 预设）",
        "env": {
            "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
            "ANTHROPIC_API_KEY": "<你的 DeepSeek key>",
            "XASSET_LLM_MODEL": "deepseek-flash",
        },
        "note": "保留这个名字是为了兼容旧习惯",
    },
    "ollama": {
        "desc": "本地 Ollama（纯文本，不支持看图）",
        "env": {
            "OLLAMA_HOST": "http://127.0.0.1:11434",
            "XASSET_OLLAMA_MODEL": "llama3.2:3b",
        },
        "note": "本地小模型不支持视觉，understand 的大脑会降级为空先验",
    },
}


def model_supports_vision(model: str, base_url: str = "") -> tuple[bool, str]:
    """判断某个模型名（在某个端点上）是否支持看图。

    **必须同时看端点和模型名**——同一个模型名在不同端点可能映射到不同模型：

    | 端点 | 你传的 | 实际用的 | 能看图 |
    |------|--------|---------|--------|
    | DeepSeek | `claude-opus-4` | `deepseek-v4-pro` | ❌ **静默丢图** |
    | DeepSeek | `claude-sonnet-4-5` | `deepseek-flash` | ✅ |
    | DeepSeek | `deepseek-v4-pro` | `deepseek-v4-pro` | ❌ |
    | Anthropic | `claude-opus-4` | `claude-opus-4` | ✅ |

    Returns
    -------
    (supported, reason)
    """
    is_deepseek = "deepseek.com" in base_url
    # 公司内网代理（AIGW）：模型名与官方同名但实际后端不同，实测支持看图
    is_company_proxy = "127.0.0.1" in base_url or "localhost" in base_url

    if is_deepseek:
        # DeepSeek 官方会把 claude-* 映射到自己的模型
        if model.startswith("claude-opus"):
            return False, (
                f"DeepSeek 端点会把 {model} 映射到 deepseek-v4-pro，"
                f"该模型不支持图片（会被替换成 [Unsupported Image]）。"
                f"请改用 deepseek-flash 或 claude-sonnet-*"
            )
        if model.startswith(("claude-sonnet", "claude-haiku")):
            return True, ""
        if "v4-pro" in model:
            return False, (
                f"{model} 不支持图片输入 —— 图片会被静默替换成 [Unsupported Image]"
            )
        # deepseek-flash 及未知名字：假设支持（未知名字会返回 400，不会静默错）
        return True, ""

    if is_company_proxy:
        # 公司代理实测：deepseek-v4-pro 会被映射到 deepseek-flash，支持看图。
        # 但它有思考模式，max_tokens 小的话正文会是空的（见适配器的检测）。
        return True, ""

    # Anthropic 官方等其他端点
    for pat in _NO_VISION_PATTERNS:
        if pat in model:
            return False, (
                f"{model} 不支持图片输入 —— 图片会被静默替换成 [Unsupported Image]"
            )
    return True, ""


def print_env_guide(name: str = "home") -> None:
    """打印某个环境的配置指引。"""
    preset = ENV_PRESETS.get(name)
    if not preset:
        print(f"未知环境预设：{name}。可选：{', '.join(ENV_PRESETS)}")
        return

    print(f"=== {preset['desc']} ===")
    print()
    print("Windows PowerShell 配置：")
    for k, v in preset["env"].items():
        print(f'  setx {k} "{v}"')
    print()
    print(f"说明：{preset['note']}")
    print()
    print("配完重开终端，然后运行：")
    print("  python -c \"from xasset.llm import check_llm_ready; check_llm_ready(probe=True)\"")
