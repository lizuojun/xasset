# xasset/pipeline/stages/understand/interfaces.py
"""understand 的三个可替换接口 —— 对应艺术家的三个角色。

## 角色与职责

| 接口 | 角色 | 做什么 | 技术选型 |
|------|------|--------|---------|
| `ImageUnderstander` | **大脑** | 整体理解：这是什么图、大概几块、大致方位 | 多模态大模型 |
| `RegionSegmenter` | **手** | 精确分割：出每块区域的 mask | SAM / 阈值 / 专用模型 |
| `ResultReviewer` | **大脑复核** | 看结果 + 原图，指出哪里不对 | 多模态大模型 |

**三者可独立替换** —— 换分割算法不影响理解侧，反之亦然。

## 为什么大脑要参与两次

- **前置理解**：不知道"这是什么"就无法指导精确执行
- **事后复核**：算法的假设可能错（如阈值不适用于这张图），需要大脑看一眼

这正是"每一个步骤每一个层次互相加强"的落地。
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from xasset.pipeline.stages.understand.contracts import (
    RegionMask,
    ReviewResult,
    SemanticPrior,
    empty_prior,
)


# ── 大脑：前置理解 ──────────────────────────────────────────────────────

@runtime_checkable
class ImageUnderstander(Protocol):
    """① 整体理解：图片 → 语义先验。

    **产出的是定性描述，不是坐标。** 大模型给不了精确边界，
    但能给出"这是户型图、大概 7 个房间、左侧是厨房"这样的指导。
    """

    def understand(
        self,
        image: Any,
        *,
        scene_type: str = "house",
    ) -> SemanticPrior: ...


# ── 手：精确分割 ────────────────────────────────────────────────────────

@runtime_checkable
class RegionSegmenter(Protocol):
    """② 精确分割：图片 → 每块区域的 mask。

    可以在**先验指导下**工作：知道"大概 7 块"就能校验分割结果，
    知道"左侧有厨房"就能重点在那片区域找封闭轮廓。
    """

    def segment(
        self,
        image: Any,
        *,
        prior: SemanticPrior | None = None,
        input_kind: str = "drawing",
    ) -> list[RegionMask]: ...


# ── 大脑：事后复核 ──────────────────────────────────────────────────────

@runtime_checkable
class ResultReviewer(Protocol):
    """④ 结果复核：对照原图与算法产出，指出问题。

    这是"互相加强"的关键 —— 算法自己不知道自己错了，
    但大脑看一眼轮廓叠加图就能发现"这块把墙吃进去了"。
    """

    def review(
        self,
        image: Any,
        regions: list,
        *,
        scene_type: str = "house",
    ) -> ReviewResult: ...


# ── 空实现（占位，让链路能跑）──────────────────────────────────────────

class StubUnderstander:
    """占位：不给任何先验。

    注意：**没有先验 = 没有指导**，此时算法完全靠自己。
    """

    def understand(self, image: Any, *, scene_type: str = "house") -> SemanticPrior:
        return empty_prior()


class StubSegmenter:
    """占位：返回空分割。"""

    def segment(
        self,
        image: Any,
        *,
        prior: SemanticPrior | None = None,
        input_kind: str = "drawing",
    ) -> list[RegionMask]:
        return []


class StubReviewer:
    """占位：一律认为没问题。"""

    def review(
        self, image: Any, regions: list, *, scene_type: str = "house"
    ) -> ReviewResult:
        return ReviewResult(overall_ok=True, comment="(未接入复核)")
