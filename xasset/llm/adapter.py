# xasset/llm/adapter.py
"""适配器协议 —— 云端与本地后端的统一接入点。

只有两个方法：`available()` 和 `generate()`。
**不做路由、不做重试、不做降级**——那些是调用方的决策。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from xasset.llm.types import LLMRequest, LLMResponse


@dataclass
class Capabilities:
    """后端能力声明。调用方据此判断能不能用。"""

    vision: bool = False            # 能否看图
    structured_output: bool = False  # 能否约束 JSON schema

    def supports(self, req: LLMRequest) -> tuple[bool, str]:
        if req.needs_vision and not self.vision:
            return False, "请求含图片，该后端不支持视觉"
        if req.schema is not None and not self.structured_output:
            return False, "请求要求结构化输出，该后端不支持"
        return True, ""


@runtime_checkable
class LLMAdapter(Protocol):
    """后端适配器。"""

    @property
    def name(self) -> str: ...

    @property
    def capabilities(self) -> Capabilities: ...

    def available(self) -> bool:
        """后端当前是否可用。"""
        ...

    def generate(self, request: LLMRequest) -> LLMResponse:
        """执行调用。失败抛 LLMError 子类，不返回带 error 的空响应。"""
        ...
