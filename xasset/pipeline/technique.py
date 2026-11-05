# xasset/pipeline/technique.py
"""技法 —— 每个 Stage 共用的「先验 → 执行 → 校准 → 复核」机制。

## 艺术家类比（四层大脑）

| 角色 | 系统 | 擅长 |
|------|------|------|
| **用户** | **最高级大脑** | 随时纠正："这不是客厅，是餐厅" |
| LLM | 助手大脑 | 整体理解、意图、选择 |
| 本地算法 | 手 | 精确、可重复、稳定 |
| **技法** | **本模块** | 组织协作、迭代收敛、**接受用户介入** |
| 架构 | 身体 | 稳定支撑 |

**关键：用户可以在任何一步插入纠正**，而且纠正会**覆盖 LLM 的判断并影响后续**。

## 为什么必须有用户介入

LLM 会判断错（把卧室认成书房、数错房间数）。
如果只能在跑完之后改产物，前面的错误已经传下去了。

正确做法：**用户在任何时刻说"不对"，就地从当前步继续**——
不用重跑整个流程。

## 四步骨架 + 介入点

```
        ┌─────────────────────────────┐
        │ ① produce：大脑给先验/意图     │
        └──────────────┬──────────────┘
                       ↓  ← ★ 用户可在此纠正先验
        ┌─────────────────────────────┐
        │ ② execute：手精确执行          │
        └──────────────┬──────────────┘
                       ↓  ← ★ 用户可在此纠正结果
        ┌─────────────────────────────┐
        │ ③ calibrate：三源互校          │
        └──────────────┬──────────────┘
                       ↓  ← ★ 用户可在此推翻校准结论
        ┌─────────────────────────────┐
        │ ④ review：大脑复核             │
        └──────────────┬──────────────┘
                       ↓
                  收敛 or 再迭代
```

## 介入的三种形态

| 形态 | 怎么用 | 效果 |
|------|--------|------|
| **跑之前给指令** | `interventions=[...]` | 一开始就按用户说法走 |
| **中途插入** | 通过 `intervention_source` 回调 | 每次介入点检查有无新指令 |
| **推翻结论** | 用户在某个介入点说"校准错了" | 强制继续或强制重来 |
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class Outcome(str, Enum):
    CONVERGED = "converged"
    MAX_ITERATIONS = "max_iter"
    FAILED = "failed"
    INTERRUPTED = "interrupted"      # 用户介入后未完成


class Stage(str, Enum):
    """技法执行到的阶段 —— 用户介入时用来定位。"""

    BEFORE_PRODUCE = "before_produce"
    AFTER_PRODUCE = "after_produce"      # 可以纠正先验
    AFTER_EXECUTE = "after_execute"      # 可以纠正结果
    AFTER_CALIBRATE = "after_calibrate"  # 可以推翻校准
    AFTER_REVIEW = "after_review"


@dataclass
class Intervention:
    """一次用户介入 —— 最高级大脑的纠正。"""

    stage: Stage
    instruction: str = ""            # 自然语言纠正："这块是餐厅不是客厅"
    target_id: str | None = None     # 针对哪个对象（区域 id 等）
    override: Any = None             # 直接指定替代值（跳过 LLM 重新理解）

    def __repr__(self) -> str:
        return f"Intervention({self.stage.value}, {self.instruction[:30]!r})"


#: 介入来源：每到一个介入点，问一次"有没有用户指令"
InterventionSource = Callable[[Stage], "Intervention | None"]


@dataclass
class Iteration:
    """一轮迭代的记录。"""

    index: int
    prior: Any = None
    output: Any = None
    issues: list[str] = field(default_factory=list)
    fixed: bool = False
    interventions: list[Intervention] = field(default_factory=list)

    def __repr__(self) -> str:
        return (
            f"Iteration({self.index}, issues={len(self.issues)}, "
            f"interventions={len(self.interventions)})"
        )


@dataclass
class TechniqueResult:
    """技法执行的最终结果。"""

    output: Any = None
    outcome: Outcome = Outcome.CONVERGED
    iterations: list[Iteration] = field(default_factory=list)
    remaining_issues: list[str] = field(default_factory=list)
    interventions_applied: int = 0

    @property
    def ok(self) -> bool:
        return self.outcome is not Outcome.FAILED

    @property
    def iteration_count(self) -> int:
        return len(self.iterations)

    def trace(self) -> str:
        lines = [
            f"技法执行：{self.outcome.value}，{self.iteration_count} 轮"
            f"（用户介入 {self.interventions_applied} 次）"
        ]
        for it in self.iterations:
            mark = "✓" if not it.issues else f"✗{len(it.issues)}"
            extra = f" +介入{len(it.interventions)}" if it.interventions else ""
            lines.append(f"  [{it.index}] {mark}{extra} {it.issues[:2]}")
        if self.remaining_issues:
            lines.append(f"  残留问题：{self.remaining_issues[:3]}")
        return "\n".join(lines)


# ── 钩子类型 ────────────────────────────────────────────────────────────

ProduceFn = Callable[[Any], Any]
ExecuteFn = Callable[[Any, Any], Any]
CalibrateFn = Callable[[Any, Any], list[str]]
ReviewFn = Callable[[Any, Any], "list[str] | None"]

#: 应用用户纠正：给定当前先验/输出 + 介入，返回修正后的值
ApplyFn = Callable[[Any, Intervention, Stage], Any]


@dataclass
class Technique:
    """一条技法 —— 编排四个大脑层级。

    **用法**：Stage 提供钩子，本类负责迭代、收敛、**以及接受用户介入**。
    """

    name: str
    produce: ProduceFn
    execute: ExecuteFn
    calibrate: CalibrateFn
    review: ReviewFn | None = None
    max_iterations: int = 2

    # 用户介入
    apply_intervention: ApplyFn | None = None
    intervention_source: InterventionSource | None = None
    initial_interventions: list[Intervention] = field(default_factory=list)

    def _check_intervention(self, stage: Stage) -> Intervention | None:
        """到介入点，看用户有没有话说。"""
        if self.intervention_source is None:
            return None
        return self.intervention_source(stage)

    def _take_pending(
        self,
        pending: list[Intervention],
        stage: Stage,
    ) -> Intervention | None:
        """从待处理队列里取**匹配当前阶段**的介入。

        为什么按 stage 匹配而不是按顺序弹：
            用户可能指定"在先验产出后纠正"，
            如果按顺序弹，这个介入会被更早的介入点误取走。
        """
        for i, iv in enumerate(pending):
            if iv.stage is stage:
                return pending.pop(i)
        return None

    def _apply(self, target: Any, iv: Intervention, stage: Stage) -> Any:
        """应用一次介入。"""
        if self.apply_intervention is None:
            # 没有 apply 钩子时，用 override 直接替换
            return iv.override if iv.override is not None else target
        return self.apply_intervention(target, iv, stage)

    def run(self, seed: Any) -> TechniqueResult:
        """执行技法（支持用户在任何一步介入）。"""
        result = TechniqueResult()
        prior: Any = None
        pending = list(self.initial_interventions)

        for i in range(self.max_iterations):
            applied: list[Intervention] = []

            # ── 介入点 1：产出先验之前 ──
            # 应用方式：作为"给大脑的额外指令"，通过 seed 传给 produce
            iv = self._take_pending(pending, Stage.BEFORE_PRODUCE) or self._check_intervention(Stage.BEFORE_PRODUCE)
            if iv:
                applied.append(iv)
                result.interventions_applied += 1
                # 真正应用：包装 seed，让 produce 能看到用户指令
                seed = self._apply(seed, iv, Stage.BEFORE_PRODUCE)

            # ① 大脑给先验
            if prior is None:
                prior = self.produce(seed)

            # ── 介入点 2：产出先验之后（纠正"这不是客厅"）──
            iv = self._take_pending(pending, Stage.AFTER_PRODUCE) or self._check_intervention(Stage.AFTER_PRODUCE)
            if iv:
                applied.append(iv)
                prior = self._apply(prior, iv, Stage.AFTER_PRODUCE)
                result.interventions_applied += 1

            # ② 手精确执行
            output = self.execute(prior, seed)

            # ── 介入点 3：执行之后（纠正"这块划错了"）──
            iv = self._take_pending(pending, Stage.AFTER_EXECUTE) or self._check_intervention(Stage.AFTER_EXECUTE)
            if iv:
                applied.append(iv)
                output = self._apply(output, iv, Stage.AFTER_EXECUTE)
                result.interventions_applied += 1

            # ③ 校准
            issues = list(self.calibrate(prior, output))

            # ── 介入点 4：校准之后（用户可以推翻校准结论）──
            iv = self._take_pending(pending, Stage.AFTER_CALIBRATE) or self._check_intervention(Stage.AFTER_CALIBRATE)
            if iv:
                applied.append(iv)
                result.interventions_applied += 1
                # 有 apply 钩子 → 交给它决定；没有 → 默认清空（用户认为这些不算问题）
                if self.apply_intervention is not None:
                    overridden = self._apply(issues, iv, Stage.AFTER_CALIBRATE)
                    issues = overridden if isinstance(overridden, list) else []
                else:
                    issues = []

            # ④ 复核
            if self.review is not None:
                review_issues = self.review(output, seed)
                if review_issues:
                    issues.extend(review_issues)

            iteration = Iteration(
                index=i,
                prior=prior,
                output=output,
                issues=issues,
                fixed=not issues,
                interventions=applied,
            )
            result.iterations.append(iteration)
            result.output = output

            if not issues:
                result.outcome = Outcome.CONVERGED
                return result

            # 有问题 → 下一轮让大脑重出先验
            prior = None

        result.outcome = Outcome.MAX_ITERATIONS
        result.remaining_issues = (
            result.iterations[-1].issues if result.iterations else []
        )
        return result


# ── 便捷构造 ────────────────────────────────────────────────────────────

def single_pass(
    name: str,
    produce: ProduceFn,
    execute: ExecuteFn,
    calibrate: CalibrateFn,
    review: ReviewFn | None = None,
) -> Technique:
    """单次求解（不迭代）—— 适合先跑通再谈优化。"""
    return Technique(
        name=name,
        produce=produce,
        execute=execute,
        calibrate=calibrate,
        review=review,
        max_iterations=1,
    )
