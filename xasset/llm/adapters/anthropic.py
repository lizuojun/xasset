# xasset/llm/adapters/anthropic.py
"""Anthropic Messages API 适配器（含兼容代理）。

用 urllib 直接发 HTTP，不引 SDK 依赖。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from xasset.llm.adapter import Capabilities
from xasset.llm.types import (
    LLMError,
    LLMRequest,
    LLMResponse,
    PartKind,
    ProviderUnavailable,
)


class AnthropicAdapter:
    """云端 Anthropic 兼容适配器。

    环境变量：
        ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN  鉴权
        ANTHROPIC_BASE_URL                        端点（支持代理）
        XASSET_LLM_MODEL                          模型名
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        self._key = (
            os.environ.get("ANTHROPIC_API_KEY")
            or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        )
        self._base = (
            base_url
            or os.environ.get("ANTHROPIC_BASE_URL")
            or "https://api.anthropic.com"
        ).rstrip("/")
        self._model = model or os.environ.get("XASSET_LLM_MODEL", "deepseek-v4-pro")
        self._timeout = timeout_s

    @property
    def name(self) -> str:
        return f"anthropic:{self._model}"

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(vision=True, structured_output=True)

    def available(self) -> bool:
        return bool(self._key)

    def generate(self, request: LLMRequest) -> LLMResponse:
        if not self._key:
            raise ProviderUnavailable("未配置 ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN")

        body = self._payload(request)
        req = urllib.request.Request(
            f"{self._base}/v1/messages",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self._key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            if e.code in (401, 403):
                raise ProviderUnavailable(f"鉴权失败 HTTP {e.code}") from e
            raise LLMError(f"HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise ProviderUnavailable(f"连不上 {self._base}: {e}") from e

        return self._parse(data, request)

    # ── 内部 ────────────────────────────────────────────────

    def _payload(self, request: LLMRequest) -> dict:
        system: list[str] = []
        messages: list[dict] = []

        for msg in request.messages:
            if msg.role.value == "system":
                system.extend(p.text for p in msg.parts if p.text)
                continue
            content = []
            for p in msg.parts:
                if p.kind is PartKind.TEXT and p.text:
                    content.append({"type": "text", "text": p.text})
                elif p.kind is PartKind.IMAGE:
                    content.append(self._image_block(p.image_path))
            if content:
                messages.append({"role": msg.role.value, "content": content})

        body: dict = {
            "model": self._model,
            "max_tokens": request.max_tokens,
            "messages": messages,
        }
        if system:
            body["system"] = "\n".join(system)
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.schema is not None:
            body["tools"] = [{
                "name": "emit",
                "description": "按 schema 返回",
                "input_schema": request.schema,
            }]
            body["tool_choice"] = {"type": "tool", "name": "emit"}
        return body

    @staticmethod
    def _image_block(path: str | None) -> dict:
        if not path:
            raise LLMError("图片 Part 缺少 path")
        p = Path(path)
        ext = p.suffix.lower().lstrip(".")
        media = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext or 'png'}"
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": media,
                "data": base64.b64encode(p.read_bytes()).decode(),
            },
        }

    def _parse(self, data: dict, request: LLMRequest) -> LLMResponse:
        texts, structured = [], None
        thinking_chars = 0

        for block in data.get("content", []):
            btype = block.get("type")
            if btype == "text":
                texts.append(block.get("text", ""))
            elif btype == "tool_use":
                structured = block.get("input")
            elif btype in ("thinking", "redacted_thinking"):
                # 思考块不计入结果，但记录长度用于诊断
                thinking_chars += len(block.get("thinking", "") or "")

        joined = "\n".join(texts).strip()
        u = data.get("usage", {})
        err = None

        # ── 兜底检测：图片被静默丢弃 ──
        if request.needs_vision and "[Unsupported Image]" in joined:
            err = (
                f"模型 {data.get('model', self._model)} 丢弃了图片输入"
                "（返回中出现 [Unsupported Image]）——请换用支持视觉的模型"
            )

        if err is None and request.schema is not None and structured is None:
            err = "模型未按 schema 返回"

        # ── 兜底检测：思考模式吃光 token ──
        # 实测：max_tokens 小时，模型把预算全用在思考上，正文为空。
        # 不报错的话上层会当成"模型没给答案"，很难排查。
        if err is None and not joined and thinking_chars > 0:
            stop = data.get("stop_reason", "")
            err = (
                f"模型输出为空（思考消耗 {thinking_chars} 字符，stop_reason={stop}）"
                "——请提高 max_tokens"
            )

        return LLMResponse(
            text=joined,
            structured=structured,
            model=data.get("model", self._model),
            input_tokens=u.get("input_tokens", 0),
            output_tokens=u.get("output_tokens", 0),
            error=err,
        )
