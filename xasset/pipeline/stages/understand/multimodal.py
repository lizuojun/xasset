# xasset/pipeline/stages/understand/multimodal.py
"""多模态大脑 —— 用 LLM 看图，产出语义先验。

## 它做什么

看一张图，回答三件事：

1. **这是什么类型的图**（线条图纸 / 彩色图纸 / 实景照片）
2. **大概有几个区域**（**约数**，官方文档承认 LLM 计数不准）
3. **每个区域大致在哪、是什么**（方位 + 类型猜测）

## 它不做什么

**不给坐标**。官方文档明确承认多模态模型 "struggles with precise
spatial localization"，坐标精度受 patch 量化限制（32×32 一格 ≈ 31cm）。

所以这里只产出**定性的语义先验**，精确几何交给 `tools/geometry/`。

## 为什么先验有用

即使数量是约数、方位是粗略的，它仍然能：

- **校验分割数**：LLM 说 7 块，算法分出 5 块 → 可能漏了
- **指导搜索**：LLM 说左侧是厨房 → 算法重点在那片找封闭轮廓
- **类型起点**：LLM 说中央是客厅 → 作为标注的起点

**不可靠的地方正是需要"三源校准"的原因**。
"""
from __future__ import annotations

import json
from typing import Any

from xasset.llm import (
    CapabilityMismatch,
    LLMError,
    LLMRequest,
    Message,
    Part,
    ProviderUnavailable,
    call_llm,
)
from xasset.pipeline.stages.understand.contracts import (
    RegionHint,
    SemanticPrior,
    empty_prior,
)


# 提示词 —— 刻意问"定性"而不是"定量"
SYSTEM_PROMPT = """你是一个建筑图纸分析助手。你的任务是**粗略理解**一张图，不需要精确。

重要限制（必须遵守）：
1. **不要给出精确坐标**——你没有这个能力，给了也是错的
2. **区域数量只是估计**——说"大概几个"即可
3. **方位用自然语言**——"左上""中央""右侧"这种，不要给数字

你只需要回答"这是什么、大概几块、大致在哪、可能是什么"。"""


USER_PROMPT = """请分析这张图，回答：

1. 这是什么类型的图？（选一个）
   - line_art：黑白线条图纸（如户型图）
   - color_plan：彩色图纸（如开发商宣传户型图）
   - photo：实景照片
   - other：其它

2. 大致有几个独立区域？（数量只是估计，不用精确）

3. 每个区域大致在什么位置、可能是什么？
   位置用自然语言（如"左上角""中央""右侧"），
   类型猜测用常见房间名（如"客厅""卧室""厨房"），不确定就说"不确定"。

按以下 JSON 格式回答（只输出 JSON，不要其它内容）：
{
  "image_kind": "line_art",
  "region_count": 7,
  "regions": [
    {"location": "中央", "region_type": "客厅", "shape": "矩形", "size_hint": "大"}
  ],
  "description": "这是一张住宅户型图..."
}"""


class MultimodalUnderstander:
    """用多模态 LLM 做前置理解。

    能力边界：需要视觉能力。本地 8GB 显存跑不了，
    必须走云端（见 docs/env-capabilities.json）。
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        max_tokens: int = 2048,
        timeout_hint: float | None = None,
    ) -> None:
        self._model = model
        self._max_tokens = max_tokens

    def understand(
        self,
        image: Any,
        *,
        scene_type: str = "house",
    ) -> SemanticPrior:
        """看图 → 语义先验。

        失败时**返回空先验而不是抛异常**——大脑不可用不应阻断整个流程，
        手可以照常工作（只是没有指导）。
        """
        image_path = _resolve_image_path(image)
        if image_path is None:
            return empty_prior()

        # 快速可用性检查：没配 key 直接返回空先验，不发请求
        # （避免测试或离线环境下每次都等超时）
        if not self._is_backend_ready():
            return empty_prior()

        request = LLMRequest(
            stage_key="understand",
            messages=[
                Message.system(SYSTEM_PROMPT),
                Message.user(
                    USER_PROMPT,
                    Part.image_of(image_path),
                ),
            ],
            max_tokens=self._max_tokens,
            temperature=0.2,
        )

        try:
            resp = call_llm(request)
        except (ProviderUnavailable, CapabilityMismatch, LLMError):
            # 大脑不可用 → 空先验，不阻断
            return empty_prior()

        if not resp.ok or not resp.text:
            return empty_prior()

        return parse_prior(resp.text)

    # ── 可用性 ──────────────────────────────────────────────

    @staticmethod
    def _is_backend_ready() -> bool:
        """有没有能看图的可用后端。

        只做本地检查（环境变量 / 服务探测），不发实际请求。
        """
        from xasset.llm import AnthropicAdapter, OllamaAdapter

        for adapter in (AnthropicAdapter(), OllamaAdapter()):
            if adapter.capabilities.vision and adapter.available():
                return True
        return False


# ── 解析 ────────────────────────────────────────────────────────────────

# 中文房间名 → 我们的 region_type 词表
_TYPE_MAP = {
    "客厅": "living_room",
    "起居室": "living_room",
    "客餐厅": "living_dining_room",
    "餐厅": "dining_room",
    "卧室": "bedroom",
    "主卧": "bedroom",
    "次卧": "bedroom",
    "儿童房": "kids_room",
    "厨房": "kitchen",
    "卫生间": "bathroom",
    "浴室": "bathroom",
    "厕所": "bathroom",
    "阳台": "balcony",
    "书房": "library",
    "走廊": "hallway",
    "过道": "hallway",
    "玄关": "hallway",
    "入口": "hallway",
    "储藏室": "hallway",
}


def _normalize_type(raw: str) -> str:
    """把 LLM 给的中文类型名映射到我们的词表。

    映射不上就返回空字符串——**不要瞎猜**，让下游按"未识别"处理。
    """
    if not raw:
        return ""
    raw = raw.strip()

    # 1. 精确匹配中文词表
    if raw in _TYPE_MAP:
        return _TYPE_MAP[raw]

    # 2. 已经是英文词表词（要求纯 ASCII 小写，**不能用 isalpha()**
    #    —— 中文字符也满足 isalpha()，会把"奇怪的空间"原样放行）
    normalized = raw.replace("_", "").replace("-", "")
    if normalized.isascii() and normalized.isalpha() and raw == raw.lower():
        return raw

    # 3. 模糊匹配（"小卧室" → bedroom）
    for cn, en in _TYPE_MAP.items():
        if cn in raw:
            return en

    return ""


def parse_prior(text: str) -> SemanticPrior:
    """把 LLM 的文本输出解析成 SemanticPrior。

    容忍 LLM 常见的输出瑕疵：
    - 包在 ```json ... ``` 里
    - 前后有多余文字
    """
    raw = _extract_json(text)
    if raw is None:
        return empty_prior()

    hints: list[RegionHint] = []
    for item in raw.get("regions", []):
        if not isinstance(item, dict):
            continue
        hints.append(RegionHint(
            location=str(item.get("location", "")),
            region_type=_normalize_type(str(item.get("region_type", ""))),
            shape=str(item.get("shape", "")),
            size_hint=str(item.get("size_hint", "")),
            confidence=0.6,
        ))

    count = raw.get("region_count")
    return SemanticPrior(
        image_kind=str(raw.get("image_kind", "")),
        expected_region_count=int(count) if isinstance(count, (int, float)) else None,
        region_hints=hints,
        description=str(raw.get("description", "")),
        confidence=0.6,
    )


def _extract_json(text: str) -> dict | None:
    """从文本里抠出 JSON 对象。"""
    text = text.strip()

    # 去掉 markdown 代码块
    if "```" in text:
        parts = text.split("```")
        for p in parts:
            p = p.strip()
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("{"):
                text = p
                break

    # 找到第一个 { 和最后一个 }
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None

    try:
        obj = json.loads(text[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _resolve_image_path(image: Any) -> str | None:
    """把各种形式的 image 统一成路径。"""
    from pathlib import Path

    if isinstance(image, (str, Path)):
        p = Path(image)
        return str(p) if p.exists() else None
    return None


# ── 复核（ResultReviewer 的真实实现）────────────────────────────────────

REVIEW_SYSTEM_PROMPT = """你是一个建筑图纸分析助手，正在复核一次自动识别的结果。

你的任务：对照原图，检查自动识别出的房间轮廓**有没有明显错误**。

重点看这几类问题：
1. 有没有漏掉的房间（图上有房间，但识别没覆盖到）
2. 有没有边界明显不对的（轮廓吃进了墙里、跨到了别的房间、形状明显不符）
3. 有没有重复识别的（同一间房被分成两块）

注意：
- 你**不需要**给出精确坐标
- 只指出**明显的问题**，小的偏差不用提
- 如果没什么问题，就说没问题

按以下 JSON 格式回答（只输出 JSON）：
{
  "ok": true,
  "issues": ["房间 X 的轮廓吃进了墙里"],
  "comment": "整体识别合理"
}"""

REVIEW_USER_PROMPT = """这是原图，以及自动识别出的 {count} 个房间区域：

{region_list}

请对照原图复核，找出明显错误。"""


class MultimodalReviewer:
    """用多模态 LLM 做结果复核 —— 让大脑看结果指问题。

    这是"互相加强"的关键：算法自己不知道自己错了，
    但大脑看一眼就能发现"这块把墙吃进去了"。

    能力边界同 MultimodalUnderstander：需要视觉，走云端。
    不可用时**返回 ok=True**（不阻断）—— 但要能在 trace 里看到。
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        self._model = model
        self._max_tokens = max_tokens

    def review(
        self,
        image: Any,
        regions: list,
        *,
        scene_type: str = "house",
    ) -> "ReviewResult":
        """对照原图和识别结果，指出问题。"""
        from xasset.pipeline.stages.understand.contracts import ReviewResult

        image_path = _resolve_image_path(image)
        if image_path is None or not MultimodalUnderstander._is_backend_ready():
            return ReviewResult(overall_ok=True, comment="(复核跳过：大脑不可用)")

        # 把识别结果压缩成给 LLM 看的文本（区域 id + 面积 + 大致位置）
        region_list = _describe_regions(regions)
        request = LLMRequest(
            stage_key="understand",
            messages=[
                Message.system(REVIEW_SYSTEM_PROMPT),
                Message.user(
                    REVIEW_USER_PROMPT.format(
                        count=len(regions), region_list=region_list
                    ),
                    Part.image_of(image_path),
                ),
            ],
            max_tokens=self._max_tokens,
            temperature=0.2,
        )

        try:
            resp = call_llm(request)
        except (ProviderUnavailable, CapabilityMismatch, LLMError):
            return ReviewResult(overall_ok=True, comment="(复核跳过：大脑不可用)")

        if not resp.ok or not resp.text:
            return ReviewResult(overall_ok=True, comment="(复核无响应)")

        return _parse_review(resp.text)


def _describe_regions(regions: list) -> str:
    """把区域列表压成给 LLM 看的简短描述。"""
    if not regions:
        return "(没有识别出任何区域)"

    lines = []
    for r in regions:
        pts = getattr(getattr(r, "boundary", None), "points", []) or []
        if pts:
            cx = sum(p[0] for p in pts) / len(pts)
            cz = sum(p[1] for p in pts) / len(pts)
            pos = f"中心约({cx:.1f}, {cz:.1f})"
        else:
            pos = "无坐标"
        rtype = getattr(r, "region_type", "") or "(未标注)"
        area = getattr(r, "area", 0) or 0
        lines.append(
            f"- {getattr(r, 'region_id', '?')}: {rtype}, "
            f"面积 {area:.1f}m², {pos}"
        )
    return "\n".join(lines)


def _parse_review(text: str) -> "ReviewResult":
    """解析复核的 JSON 输出。"""
    from xasset.pipeline.stages.understand.contracts import ReviewResult

    raw = _extract_json(text)
    if raw is None:
        return ReviewResult(overall_ok=True, comment="(复核输出无法解析)")

    issues = [str(x) for x in (raw.get("issues") or []) if x]
    ok = bool(raw.get("ok", True)) and not issues
    return ReviewResult(
        overall_ok=ok,
        issues=issues,
        comment=str(raw.get("comment", "")),
    )
