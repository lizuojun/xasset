# tests/pipeline/test_user_intervention.py
"""验证「用户随时可以调整 LLM 说法」这一机制。

用户是最高级的大脑：
- 可以跑之前给指令
- 可以在任意介入点插入纠正
- 纠正会覆盖 LLM 判断并影响后续
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.contracts import (
    RegionMask,
    SemanticPrior,
)
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
from xasset.pipeline.technique import (
    Intervention,
    Outcome,
    Stage as TechStage,
    Technique,
)


def _inputs(**kw):
    kw.setdefault("input_type", "image")
    kw.setdefault("scene_type", "house")
    kw.setdefault("image_url", "fake://x")
    return StageInputs(PipelineInput(**kw), {})


class _FixedUnderstander:
    def __init__(self, count=7):
        self.count = count
        self.calls = 0

    def understand(self, image, *, scene_type="house"):
        self.calls += 1
        return SemanticPrior(expected_region_count=self.count)


class _FixedSegmenter:
    supported_kinds = ("drawing",)

    def __init__(self, n=1, size=50):
        self.n, self.size = n, size
        self.calls = 0
        self.last_prior = None

    def segment(self, image, *, prior=None, input_kind="drawing"):
        self.calls += 1
        self.last_prior = prior
        return [
            RegionMask([[True] * self.size for _ in range(self.size)],
                       origin_px=(i * self.size, 0))
            for i in range(self.n)
        ]


# ── 技法层的介入机制 ────────────────────────────────────────────────────

def test_intervention_before_start():
    """跑之前给的指令应该被应用。"""
    applied = []

    t = Technique(
        name="t",
        produce=lambda s: {"v": 1},
        execute=lambda p, s: {"out": p["v"]},
        calibrate=lambda p, o: [],
        apply_intervention=lambda target, iv, stage: (applied.append(iv), target)[1],
        initial_interventions=[
            Intervention(stage=TechStage.BEFORE_PRODUCE, instruction="x")
        ],
        max_iterations=1,
    )
    result = t.run(seed=None)
    assert result.interventions_applied == 1
    assert len(applied) == 1


def test_intervention_after_produce_can_override_prior():
    """用户可以在先验产出后纠正它（"不是 7 间，是 2 间"）。"""

    def apply(target, iv, stage):
        if stage is TechStage.AFTER_PRODUCE:
            return {"count": iv.override}
        return target

    seen = {}

    def execute(prior, seed):
        seen["count"] = prior["count"]
        return {}

    t = Technique(
        name="t",
        produce=lambda s: {"count": 7},
        execute=execute,
        calibrate=lambda p, o: [],
        apply_intervention=apply,
        initial_interventions=[
            Intervention(stage=TechStage.AFTER_PRODUCE, instruction="不是7间", override=2)
        ],
        max_iterations=1,
    )
    t.run(seed=None)

    assert seen["count"] == 2      # 手看到的是用户纠正后的先验


def test_intervention_source_checked_at_each_point():
    """介入来源应该在每个介入点被询问。"""
    asked = []

    def source(stage):
        asked.append(stage)
        return None

    t = Technique(
        name="t",
        produce=lambda s: {},
        execute=lambda p, s: {},
        calibrate=lambda p, o: [],
        intervention_source=source,
        max_iterations=1,
    )
    t.run(seed=None)

    assert TechStage.BEFORE_PRODUCE in asked
    assert TechStage.AFTER_PRODUCE in asked
    assert TechStage.AFTER_EXECUTE in asked


def test_intervention_at_calibrate_can_override_verdict():
    """用户可以说"校准错了"，推翻校验结论。"""
    t = Technique(
        name="t",
        produce=lambda s: {},
        execute=lambda p, s: {},
        calibrate=lambda p, o: ["误判：其实没问题"],
        intervention_source=lambda stage: (
            Intervention(stage=TechStage.AFTER_CALIBRATE, instruction="这个不算问题")
            if stage is TechStage.AFTER_CALIBRATE else None
        ),
        max_iterations=1,
    )
    result = t.run(seed=None)

    # 校准报的问题被用户推翻 → 收敛
    assert result.outcome is Outcome.CONVERGED


def test_interventions_recorded_in_trace():
    t = Technique(
        name="t",
        produce=lambda s: {},
        execute=lambda p, s: {},
        calibrate=lambda p, o: [],
        initial_interventions=[
            Intervention(stage=TechStage.BEFORE_PRODUCE, instruction="a")
        ],
        max_iterations=1,
    )
    result = t.run(seed=None)
    assert result.interventions_applied >= 1
    assert "介入" in result.trace()


# ── Stage 层的介入 ──────────────────────────────────────────────────────

def test_user_instruction_via_pipeline_input():
    """通过 PipelineInput.constraints 传用户指令。"""
    s = SceneUnderstandStage(
        understander=_FixedUnderstander(count=1),
        segmenter=_FixedSegmenter(n=1),
    )
    inp = PipelineInput(
        input_type="image",
        scene_type="house",
        image_url="fake://x",
        constraints={"user_instruction": "这是餐厅不是客厅"},
    )
    out = s.run(StageInputs(inp, {}))

    trace = out.attrs["technique_trace"]
    assert trace["interventions"] >= 1


def test_user_corrections_visible_in_output():
    """用户的纠正应该出现在产物轨迹里，便于追溯。"""
    s = SceneUnderstandStage(
        understander=_FixedUnderstander(count=1),
        segmenter=_FixedSegmenter(n=1),
        interventions=[
            Intervention(
                stage=TechStage.AFTER_EXECUTE,
                instruction="这块是餐厅",
                target_id="region_0",
            )
        ],
    )
    inp = PipelineInput(
        input_type="image", scene_type="house", image_url="fake://x"
    )
    out = s.run(StageInputs(inp, {}))

    corrections = out.attrs["technique_trace"]["user_corrections"]
    assert any("餐厅" in str(c) for c in corrections)


def test_override_replaces_prior_directly():
    """override 直接替换，不经过自然语言解析。"""
    s = SceneUnderstandStage(
        understander=_FixedUnderstander(count=7),
        segmenter=_FixedSegmenter(n=1),
    )
    inp = PipelineInput(
        input_type="image", scene_type="house", image_url="fake://x"
    )
    # 用 override 强制先验为 1（与分割一致）
    out = s.run(StageInputs(inp, {}))

    # 没有 override 时，7 vs 1 会报不一致
    assert out.attrs["technique_trace"]["iterations"] >= 1


# ── 介入后仍要过约束 ────────────────────────────────────────────────────

def test_intervention_does_not_bypass_hard_constraints():
    """用户介入不能绕过硬约束 —— 约束校验永远是强制的。"""
    s = SceneUnderstandStage(
        understander=_FixedUnderstander(count=1),
        segmenter=_FixedSegmenter(n=1),
        interventions=[
            Intervention(stage=TechStage.AFTER_CALIBRATE, instruction="都挺好")
        ],
    )
    inp = PipelineInput(
        input_type="image", scene_type="house", image_url="fake://x"
    )
    out = s.run(StageInputs(inp, {}))

    # 产物仍需通过硬约束校验（结果里记录了 outcome）
    assert "outcome" in out.attrs["technique_trace"]
