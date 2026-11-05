# xasset/pipeline/stages/understand/calibration.py
"""三源校准机制 —— Artist 范式的核心：理解侧与约束侧全程互校。

## 为什么需要这个

之前的实现是**流水线**：分割 → 几何 → 标注 → 校验。
大模型只在最后打标签，前面的错误一路传下去。

实际需要的是**三源互校**——每一步都有三个独立信息源：

    ① 大模型理解（语义先验：有几块、大致在哪、是什么）
    ② 原始像素（物理事实）
    ③ 专用算法输出（当前计算结果）

    三者不一致 → 触发修正 → 重新计算 → 再校准

## 校准是双向的

- 算法结果可能错（分割漏了一块）→ 用 LLM 先验发现
- LLM 理解也可能错（房间数数错）→ 用算法结果反证

大模型官方文档明确说 "may give approximate counts"，
所以**不能无条件信任它的数量判断**——这正是互校的意义。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DiscrepancyKind(str, Enum):
    """不一致的类型 —— 决定怎么修正。"""

    COUNT = "count"          # 区域数量不符
    POSITION = "position"    # 位置不符
    SHAPE = "shape"          # 形状不符
    COVERAGE = "coverage"    # 有内容的区域没分出来
    TYPE = "type"            # 类型不符


class Severity(str, Enum):
    CRITICAL = "critical"    # 必须修正
    WARNING = "warning"      # 应关注但不阻塞


class FixStrategy(str, Enum):
    """修正策略 —— 告诉上层该怎么改。"""

    RERUN_SEGMENTATION = "rerun_segmentation"
    MERGE_REGIONS = "merge_regions"
    SPLIT_REGION = "split_region"
    ADJUST_BOUNDARY = "adjust_boundary"
    RELABEL = "relabel"
    ASK_LLM = "ask_llm"
    MANUAL = "manual"


@dataclass
class Discrepancy:
    """一处不一致。"""

    kind: DiscrepancyKind
    severity: Severity
    message: str
    fix: FixStrategy
    region_ids: list[str] = field(default_factory=list)
    llm_says: Any = None
    pixel_says: Any = None
    algorithm_says: Any = None

    def __repr__(self) -> str:
        return (
            f"Discrepancy({self.kind.value}/{self.severity.value}, "
            f"fix={self.fix.value})"
        )


@dataclass
class CalibrationReport:
    """一轮校准的结果。"""

    discrepancies: list[Discrepancy] = field(default_factory=list)
    iteration: int = 0

    @property
    def ok(self) -> bool:
        """没有 CRITICAL 级不一致就算通过。"""
        return not any(d.severity is Severity.CRITICAL for d in self.discrepancies)

    @property
    def critical(self) -> list[Discrepancy]:
        return [d for d in self.discrepancies if d.severity is Severity.CRITICAL]

    @property
    def warnings(self) -> list[Discrepancy]:
        return [d for d in self.discrepancies if d.severity is Severity.WARNING]

    @property
    def next_fixes(self) -> list[FixStrategy]:
        seen: list[FixStrategy] = []
        for d in self.critical + self.warnings:
            if d.fix not in seen:
                seen.append(d.fix)
        return seen

    def summary(self) -> str:
        if not self.discrepancies:
            return "校准通过：三源一致"
        lines = [f"校准发现 {len(self.critical)} 严重 / {len(self.warnings)} 警告"]
        for d in self.discrepancies:
            lines.append(f"  [{d.severity.value}] {d.kind.value}: {d.message}")
            lines.append(f"         建议: {d.fix.value}")
        return "\n".join(lines)


# ── 校准器 ──────────────────────────────────────────────────────────────

class Calibrator:
    """把三源放在一起对照，找出不一致。

    刻意保持克制：只做"发现不一致 + 建议怎么修"，
    **不做修正本身**——修正由上层决定（可能调参数、可能问 LLM）。
    """

    def calibrate(
        self,
        *,
        prior: Any = None,
        region_count: int = 0,
        image_stats: dict | None = None,
        review: Any = None,
        iteration: int = 0,
    ) -> CalibrationReport:
        """对照三源 + 复核结果，返回不一致清单。

        Parameters
        ----------
        prior : SemanticPrior —— 大脑的先验
        region_count : int —— 手分出几块
        image_stats : dict —— 原图统计（前景占比等）
        review : ReviewResult —— 大脑复核意见
        """
        report = CalibrationReport(iteration=iteration)

        self._check_count(prior, region_count, report)
        self._check_coverage(image_stats, region_count, report)
        self._check_review(review, report)

        return report

    # ── 具体检查 ────────────────────────────────────────────

    def _check_count(self, prior, actual: int, report: CalibrationReport) -> None:
        """区域数量：先验估计 vs 实际分割。

        先验计数不可靠（官方：approximate counts），
        所以只差 1 个算 WARNING，差 2 个以上才 CRITICAL。
        """
        if prior is None:
            return
        expected = getattr(prior, "expected_region_count", None)
        if expected is None:
            return

        if expected == actual:
            return

        diff = abs(actual - expected)
        severity = Severity.CRITICAL if diff >= 2 else Severity.WARNING

        report.discrepancies.append(Discrepancy(
            kind=DiscrepancyKind.COUNT,
            severity=severity,
            message=f"先验估计 {expected} 个区域，算法分出 {actual} 个（差 {diff}）",
            fix=(FixStrategy.RERUN_SEGMENTATION if actual < expected
                 else FixStrategy.MERGE_REGIONS),
            llm_says=expected,
            algorithm_says=actual,
        ))

    def _check_coverage(self, image_stats, actual: int, report: CalibrationReport) -> None:
        """覆盖：图像有内容但算法没分出来 → 严重问题。"""
        if image_stats is None:
            return
        fg_ratio = image_stats.get("foreground_ratio")
        if fg_ratio is None or fg_ratio < 0.02:
            return

        if actual == 0:
            report.discrepancies.append(Discrepancy(
                kind=DiscrepancyKind.COVERAGE,
                severity=Severity.CRITICAL,
                message=(
                    f"图像有 {fg_ratio*100:.1f}% 前景像素，但未分割出任何区域"
                ),
                fix=FixStrategy.RERUN_SEGMENTATION,
                pixel_says=image_stats,
                algorithm_says=0,
            ))

    def _check_review(self, review, report: CalibrationReport) -> None:
        """复核意见：LLM 看过结果后指出的问题。"""
        if review is None:
            return
        if getattr(review, "overall_ok", True):
            return

        for issue in getattr(review, "issues", []):
            report.discrepancies.append(Discrepancy(
                kind=DiscrepancyKind.SHAPE,
                severity=Severity.WARNING,
                message=f"复核意见：{issue}",
                fix=FixStrategy.ASK_LLM,
                llm_says=issue,
            ))
