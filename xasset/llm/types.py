# xasset/llm/types.py
"""LLM 请求/响应类型 —— 与具体供应商无关。

只做一件事：**给消息，拿结果**。
路由、降级、重试这些是业务决策，不放在这里。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Role(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class PartKind(str, Enum):
    TEXT = "text"
    IMAGE = "image"


@dataclass
class Part:
    """消息内容片段：文本或图片。"""

    kind: PartKind
    text: str | None = None
    image_path: str | None = None

    @classmethod
    def text_of(cls, s: str) -> "Part":
        return cls(kind=PartKind.TEXT, text=s)

    @classmethod
    def image_of(cls, path: str) -> "Part":
        return cls(kind=PartKind.IMAGE, image_path=path)


@dataclass
class Message:
    role: Role
    parts: list[Part] = field(default_factory=list)

    @classmethod
    def user(cls, *parts: "Part | str") -> "Message":
        return cls(
            role=Role.USER,
            parts=[p if isinstance(p, Part) else Part.text_of(p) for p in parts],
        )

    @classmethod
    def system(cls, text: str) -> "Message":
        return cls(role=Role.SYSTEM, parts=[Part.text_of(text)])

    @property
    def has_image(self) -> bool:
        return any(p.kind is PartKind.IMAGE for p in self.parts)


@dataclass
class LLMRequest:
    """一次调用请求。"""

    messages: list[Message] = field(default_factory=list)
    schema: dict | None = None       # 要求结构化输出时给 JSON Schema
    max_tokens: int = 4096
    temperature: float | None = None
    stage_key: str = ""              # 仅用于日志

    @property
    def needs_vision(self) -> bool:
        return any(m.has_image for m in self.messages)


@dataclass
class LLMResponse:
    """一次调用结果。"""

    text: str = ""
    structured: Any = None       # 有 schema 时的解析结果
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class LLMError(Exception):
    """LLM 调用失败。"""


class ProviderUnavailable(LLMError):
    """后端不可用（服务没起 / 没配 key）。"""


class CapabilityMismatch(LLMError):
    """后端不具备所需能力（如要求看图但不支持）。"""
