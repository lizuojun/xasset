# xasset/llm/adapters/ollama.py
"""Ollama 本地模型适配器。

能力有限（3B 模型不支持视觉，结构化输出只保证合法 JSON 不保证 schema），
所以通常作为**纯文本任务的降级选项**。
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


class OllamaAdapter:
    """本地 Ollama 适配器。

    环境变量：
        OLLAMA_HOST          默认 http://127.0.0.1:11434
        XASSET_OLLAMA_MODEL  默认 llama3.2:3b
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        supports_vision: bool = False,
    ) -> None:
        self._base = (
            base_url or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
        ).rstrip("/")
        self._model = model or os.environ.get("XASSET_OLLAMA_MODEL", "llama3.2:3b")
        self._timeout = timeout_s
        self._vision = supports_vision
        self._probed: bool | None = None

    @property
    def name(self) -> str:
        return f"ollama:{self._model}"

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(vision=self._vision, structured_output=True)

    def available(self) -> bool:
        if self._probed is not None:
            return self._probed
        try:
            with urllib.request.urlopen(f"{self._base}/api/tags", timeout=3) as r:
                names = {m.get("name", "") for m in json.loads(r.read())["models"]}
            base = self._model.split(":")[0]
            self._probed = any(n == self._model or n.startswith(base) for n in names)
        except Exception:
            self._probed = False
        return self._probed

    def generate(self, request: LLMRequest) -> LLMResponse:
        if not self.available():
            raise ProviderUnavailable(f"Ollama 不可用（{self._base} / {self._model}）")

        req = urllib.request.Request(
            f"{self._base}/api/chat",
            data=json.dumps(self._payload(request)).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise LLMError(f"HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise ProviderUnavailable(f"连不上 Ollama: {e}") from e

        return self._parse(data, request)

    # ── 内部 ────────────────────────────────────────────────

    def _payload(self, request: LLMRequest) -> dict:
        messages, images = [], []
        for msg in request.messages:
            texts = []
            for p in msg.parts:
                if p.kind is PartKind.TEXT and p.text:
                    texts.append(p.text)
                elif p.kind is PartKind.IMAGE and p.image_path:
                    images.append(
                        base64.b64encode(Path(p.image_path).read_bytes()).decode()
                    )
            messages.append({"role": msg.role.value, "content": "\n".join(texts)})

        if images:
            for m in reversed(messages):
                if m["role"] == "user":
                    m["images"] = images
                    break

        body: dict = {"model": self._model, "messages": messages, "stream": False}
        if request.schema is not None:
            body["format"] = "json"
        if request.temperature is not None:
            body["options"] = {"temperature": request.temperature}
        return body

    def _parse(self, data: dict, request: LLMRequest) -> LLMResponse:
        text = data.get("message", {}).get("content", "")
        structured, err = None, None
        if request.schema is not None:
            try:
                structured = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                err = "输出不是合法 JSON"
        return LLMResponse(
            text=text,
            structured=structured,
            model=data.get("model", self._model),
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            error=err,
        )
