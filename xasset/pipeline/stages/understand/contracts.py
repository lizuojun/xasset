# xasset/pipeline/stages/understand/contracts.py
"""understand 阶段内部的数据契约 —— 三源各自的产出形态。

## 三源是什么（艺术家类比）

| 源 | 类比 | 产出什么 | 可靠度 |
|----|------|---------|--------|
| **LLM 先验** | 大脑的整体认识 | 区域数量、方位、类型猜测 | 语义强、计数弱 |
| **算法输出** | 手的精确结果 | mask、多边形、面积 | 几何精确、依赖假设 |
| **像素统计** | 画布的客观事实 | 前景占比、灰度分布 | 客观，但需解读 |

**校准就是让这三者对齐**（见 calibration.py）。
"""
from __future__ import annotations

from dataclasses import dataclass, field


# ── ① LLM 先验 ──────────────────────────────────────────────────────────

@dataclass
class RegionHint:
    """大脑对某个区域的粗略描述（**不是坐标**）。

    大模型擅长判断"这是什么、大概在哪"，
    不擅长给精确边界——所以这里只有定性描述。
    """

    location: str = ""          # "中央" / "左侧" / "上方凸出"
    region_type: str = ""       # "living_room" / "kitchen"
    shape: str = ""             # "矩形" / "L形" / "带八角凸出"
    size_hint: str = ""         # "大" / "中" / "小"
    confidence: float = 0.0


@dataclass
class SemanticPrior:
    """大脑对整张图的整体认识 —— 指导手的精确执行。"""

    image_kind: str = ""        # "line_art" / "color_plan" / "photo"
    expected_region_count: int | None = None
    region_hints: list[RegionHint] = field(default_factory=list)
    description: str = ""       # 自然语言整体描述（人工核对用）
    confidence: float = 0.0

    def hints_summary(self) -> str:
        if not self.region_hints:
            return "(无区域描述)"
        parts = []
        for h in self.region_hints:
            seg = h.location or "?"
            if h.region_type:
                seg += f":{h.region_type}"
            parts.append(seg)
        return ", ".join(parts)


@dataclass
class PriorReliability:
    """各项先验的可靠度 —— 校准时据此权衡。

    依据 research/foundation-models-multimodal/：
    语义判断强，计数弱（官方：approximate counts），坐标不可用。
    """

    count: float = 0.4
    location: float = 0.5
    region_type: float = 0.7
    shape: float = 0.3


def empty_prior() -> SemanticPrior:
    """无先验时的占位（流程仍应能跑）。"""
    return SemanticPrior()


# ── ② 算法输出 ──────────────────────────────────────────────────────────

class RegionMask:
    """一个区域的像素 mask —— 手（分割算法）的产出。"""

    def __init__(
        self,
        mask: list[list[bool]],
        *,
        origin_px: tuple[int, int] = (0, 0),
        hint_region_type: str | None = None,
    ) -> None:
        self.mask = mask
        # **重要**：本 mask 左上角在原图中的像素位置。
        # 裁过包围盒的分割器必须填这个值，否则多区域会全叠到 (0,0)。
        self.origin_px = origin_px
        self.hint_region_type = hint_region_type

    def __repr__(self) -> str:
        h = len(self.mask)
        w = len(self.mask[0]) if h else 0
        return f"RegionMask({h}x{w}, origin={self.origin_px})"


# ── ③ 复核结果 ──────────────────────────────────────────────────────────

class ReviewResult:
    """大脑看完成品后的复核意见。"""

    def __init__(
        self,
        issues: list[str] | None = None,
        *,
        overall_ok: bool = True,
        comment: str = "",
    ) -> None:
        self.issues = issues or []
        self.overall_ok = overall_ok
        self.comment = comment

    def __repr__(self) -> str:
        return f"ReviewResult(ok={self.overall_ok}, issues={len(self.issues)})"
