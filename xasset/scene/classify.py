# xasset/scene/classify.py
"""场景分类 —— 从输入（图片 / 文字）判断属于哪类场景。

## 为什么需要它

`scene_type`（house / urban / rural / mountain / ocean / desert / ...）
以前是**用户硬给的**。但用户可能不知道自己的东西属于哪类 ——
「我给你一张街道照片」，用户未必会说「这是 urban」。

**所以：让 LLM 看输入，判出 scene_type。**

## 它和 understand 的区别

| | 场景分类 | understand |
|---|---------|-----------|
| 问什么 | 这是**哪类场景**？ | 这个场景里**有什么区域**？ |
| 输出 | scene_type + 置信度 | SceneRegion 列表 |
| 谁用结果 | **选哪套 Stage** | 下游 geometry / layout |

**分类发生在选 Stage 之前** —— 它决定「用哪套 understand」。

## 用户指定优先

用户如果明确给了 `scene_type`，**以用户为准，不自动覆盖** ——
分类只是「用户没说时」的兜底。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


#: 我们支持的场景（与 data/<scene>/scene.json 对应）。
#: 分类器只会从这里面返回。
KNOWN_SCENES = ("house", "urban", "rural", "mountain", "ocean", "desert")

#: 场景的中文名 + 典型描述（给 LLM 看的）
_SCENE_HINTS = {
    "house": "室内住宅（房间、户型图、室内照片）",
    "urban": "城市室外（街道、广场、小区、公园、建筑基底）",
    "rural": "乡村（农田、果园、村舍、乡间道路）",
    "mountain": "山林（山脊、林块、草坡、溪谷、海拔）",
    "ocean": "海洋（深海、浅滩、礁盘、航道、海岸）",
    "desert": "沙漠（沙丘、砾漠、绿洲、干河床）",
}


@dataclass
class SceneClassification:
    """一次场景分类的结论。"""

    scene_type: str = ""          # 判出的场景（空 = 没判出来）
    confidence: float = 0.0       # 0~1，模型自评
    reason: str = ""              # 一句话理由
    source: str = "llm"           # "user" | "llm" | "unknown"

    @property
    def ok(self) -> bool:
        return bool(self.scene_type)

    def __repr__(self) -> str:
        return (
            f"SceneClassification({self.scene_type!r}, "
            f"conf={self.confidence:.2f}, {self.source})"
        )


SYSTEM_PROMPT = """你是一个场景分类助手。根据用户给的输入（图片或文字描述），
判断它属于下面哪一类场景。

场景类别：
- house（室内）：住宅、房间、户型图、室内照片
- urban（城市室外）：街道、广场、小区、公园、建筑基底
- rural（乡村）：农田、果园、村舍、乡间道路
- mountain（山林）：山脊、林块、草坡、溪谷
- ocean（海洋）：深海、浅滩、礁盘、航道、海岸
- desert（沙漠）：沙丘、砾漠、绿洲、干河床

只能从这六类里选一个。如果不确定，选最接近的，并把置信度给低。

按以下 JSON 格式回答（只输出 JSON）：
{"scene_type": "house", "confidence": 0.9, "reason": "这是一张室内户型图"}"""


def _user_prompt(text: str | None) -> str:
    if text:
        return f"用户的描述：\n{text}\n\n请判断属于哪类场景。"
    return "请根据这张图片判断属于哪类场景。"


def classify_scene(
    image: Any = None,
    text: str | None = None,
    *,
    max_tokens: int = 1024,
) -> SceneClassification:
    """从输入判断场景类型。

    Parameters
    ----------
    image : 图片路径（可选）
    text  : 文字描述（可选）
    at least one of them should be given.

    Returns
    -------
    SceneClassification
        scene_type 为空 = 没判出来（或后端不可用）。
    """
    from xasset.llm import (
        CapabilityMismatch,
        LLMError,
        LLMRequest,
        Message,
        Part,
        ProviderUnavailable,
        call_llm,
    )

    parts: list[Any] = []
    if text:
        parts.append(_user_prompt(text))
    else:
        parts.append(_user_prompt(None))

    # 图片 → 挂在消息里（需要视觉）
    if image is not None:
        image_path = _resolve_image_path(image)
        if image_path:
            parts.append(Part.image_of(image_path))

    request = LLMRequest(
        stage_key="classify",
        messages=[
            Message.system(SYSTEM_PROMPT),
            Message.user(*parts),
        ],
        max_tokens=max_tokens,
        temperature=0.2,
    )

    try:
        resp = call_llm(request)
    except (ProviderUnavailable, CapabilityMismatch, LLMError):
        return SceneClassification(source="unknown", reason="(LLM 不可用)")

    if not resp.ok or not resp.text:
        return SceneClassification(source="unknown", reason="(LLM 无响应)")

    return _parse(resp.text)


def _parse(text: str) -> SceneClassification:
    """解析 LLM 的分类输出。"""
    raw = _extract_json(text)
    if raw is None:
        return SceneClassification(source="unknown", reason="(输出无法解析)")

    st = str(raw.get("scene_type", "")).strip().lower()
    if st not in KNOWN_SCENES:
        # 判了一个我们不认识的场景 —— 如实返回「没判出来」
        return SceneClassification(
            source="unknown",
            reason=f"(判出的场景 '{st}' 不在已知列表内)",
        )

    try:
        conf = float(raw.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0

    return SceneClassification(
        scene_type=st,
        confidence=max(0.0, min(1.0, conf)),
        reason=str(raw.get("reason", "")),
        source="llm",
    )


def _extract_json(text: str) -> dict | None:
    """从文本里抠出 JSON 对象（容忍代码块/前后多余文字）。"""
    text = text.strip()
    if "```" in text:
        for p in text.split("```"):
            p = p.strip()
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("{"):
                text = p
                break
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _resolve_image_path(image: Any) -> str | None:
    from pathlib import Path

    if isinstance(image, (str, Path)):
        p = Path(image)
        return str(p) if p.exists() else None
    return None


def resolve_scene_type(
    *,
    user_scene_type: str | None = None,
    image: Any = None,
    text: str | None = None,
) -> SceneClassification:
    """**场景类型的最终决定**（用户指定 > LLM 分类）。

    这是调用方最应该用的入口：
    - 用户明确给了 → 直接用它（不调 LLM）
    - 用户没说 → 让 LLM 看输入分类
    - LLM 也判不出 → scene_type 为空（调用方决定怎么办）
    """
    if user_scene_type:
        return SceneClassification(
            scene_type=user_scene_type,
            confidence=1.0,
            reason="(用户指定)",
            source="user",
        )
    return classify_scene(image=image, text=text)
