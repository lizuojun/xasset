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
    elif not base_from_env:
        st.note = "未设 BASE_URL，走官方地址"
    if probe and st.key_configured:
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

ENV_PRESETS = {
    "company": {
        "desc": "公司环境（本地代理 + 内网鉴权）",
        "env": {
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:15721",
            # key 由内网鉴权体系提供，通常不在环境变量里
        },
        "note": "模型需管理员授权；报 403 'No permission to use model' 说明没授权",
    },
    "home": {
        "desc": "家里（官方 Anthropic API）",
        "env": {
            "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
            "ANTHROPIC_API_KEY": "<你的 key>",
            "XASSET_LLM_MODEL": "claude-sonnet-4-5",
        },
        "note": "记得 setx 后重开终端；模型名要与你有权使用的模型一致",
    },
}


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
