# tests/pipeline/test_understand_artist_shape.py
"""验证 understand Stage 符合 Artist 范式。

检查：
- 三个角色接口齐备（大脑 / 手 / 复核）
- 技法编排生效（先验 → 执行 → 校准 → 复核）
- 约束侧确定性
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.contracts import (
    RegionMask,
    ReviewResult,
    SemanticPrior,
)
from xasset.pipeline.stages.understand.interfaces import (
    StubReviewer,
    StubSegmenter,
    StubUnderstander,
)
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage


def _inputs(**kw):
    kw.setdefault("input_type", "text")
    kw.setdefault("scene_type", "house")
    return StageInputs(PipelineInput(**kw), {})


# ── 假实现 ──────────────────────────────────────────────────────────────

class _FakeUnderstander:
    """大脑：给出固定先验。"""

    def __init__(self, count=7):
        self.count = count
        self.calls = 0

    def understand(self, image, *, scene_type="house"):
        self.calls += 1
        return SemanticPrior(
            image_kind="line_art",
            expected_region_count=self.count,
        )


class _FakeSegmenter:
    """手：产出 n 块固定 mask。"""

    supported_kinds = ("drawing",)

    def __init__(self, n=1, size=60):
        self.n = n
        self.size = size
        self.calls = 0
        self.last_prior = None

    def segment(self, image, *, prior=None, input_kind="drawing"):
        self.calls += 1
        self.last_prior = prior
        return [
            RegionMask(
                [[True] * self.size for _ in range(self.size)],
                origin_px=(i * self.size, 0),
            )
            for i in range(self.n)
        ]


class _FakeReviewer:
    def __init__(self, issues=None):
        self._issues = issues or []
        self.calls = 0

    def review(self, image, regions, *, scene_type="house"):
        self.calls += 1
        return ReviewResult(issues=self._issues, overall_ok=not self._issues)


# ── 三个角色 ────────────────────────────────────────────────────────────

def test_default_brain_is_multimodal():
    """默认用多模态大脑（LLM 不可用时内部降级为空先验）。"""
    from xasset.pipeline.stages.understand.multimodal import (
        MultimodalReviewer,
        MultimodalUnderstander,
    )

    s = SceneUnderstandStage()
    assert isinstance(s._understander, MultimodalUnderstander)
    # 复核也走多模态（大脑看结果指问题）
    assert isinstance(s._reviewer, MultimodalReviewer)


def test_can_disable_multimodal_brain():
    s = SceneUnderstandStage(use_multimodal_brain=False)
    assert isinstance(s._understander, StubUnderstander)
    assert isinstance(s._reviewer, StubReviewer)


def test_roles_are_injectable():
    u, seg, r = _FakeUnderstander(), _FakeSegmenter(), _FakeReviewer()
    s = SceneUnderstandStage(understander=u, segmenter=seg, reviewer=r)
    assert s._understander is u
    assert s._segmenter is seg
    assert s._reviewer is r


def test_default_segmenter_is_threshold():
    from xasset.pipeline.stages.understand.segmenters import (
        ThresholdRegionSegmenter,
    )

    assert isinstance(SceneUnderstandStage()._segmenter, ThresholdRegionSegmenter)


def test_can_force_stub_segmenter():
    s = SceneUnderstandStage(use_threshold_segmenter=False)
    assert isinstance(s._segmenter, StubSegmenter)


# ── 技法编排 ────────────────────────────────────────────────────────────

def test_technique_has_iteration_budget():
    assert SceneUnderstandStage.max_iterations >= 1


def test_image_route_calls_all_three_roles():
    u, seg, r = _FakeUnderstander(), _FakeSegmenter(n=1), _FakeReviewer()
    s = SceneUnderstandStage(understander=u, segmenter=seg, reviewer=r)

    out = s.run(_inputs(input_type="image", image_url="fake://x"))

    assert u.calls >= 1
    assert seg.calls >= 1
    assert r.calls >= 1
    assert isinstance(out, UnderstandOutput)


def test_prior_passed_to_segmenter():
    """先验必须传给手 —— 这是"在理解指导下执行"。"""
    u, seg = _FakeUnderstander(count=3), _FakeSegmenter(n=3)
    s = SceneUnderstandStage(understander=u, segmenter=seg)

    s.run(_inputs(input_type="image", image_url="fake://x"))

    assert seg.last_prior is not None
    assert seg.last_prior.expected_region_count == 3


def test_technique_trace_in_output():
    s = SceneUnderstandStage(
        understander=_FakeUnderstander(count=1),
        segmenter=_FakeSegmenter(n=1),
    )
    out = s.run(_inputs(input_type="image", image_url="fake://x"))

    trace = out.attrs.get("technique_trace")
    assert trace is not None
    assert "outcome" in trace and "iterations" in trace


# ── 校准生效 ────────────────────────────────────────────────────────────

def test_count_mismatch_detected():
    """先验说 7 块，手给 1 块 → 校准应发现。"""
    s = SceneUnderstandStage(
        understander=_FakeUnderstander(count=7),
        segmenter=_FakeSegmenter(n=1),
    )
    out = s.run(_inputs(input_type="image", image_url="fake://x"))
    trace = out.attrs["technique_trace"]
    assert trace["issues"] or trace["outcome"] != "converged"


def test_count_match_converges():
    s = SceneUnderstandStage(
        understander=_FakeUnderstander(count=2),
        segmenter=_FakeSegmenter(n=2),
    )
    out = s.run(_inputs(input_type="image", image_url="fake://x"))
    assert out.attrs["technique_trace"]["outcome"] == "converged"


def test_review_issues_recorded():
    s = SceneUnderstandStage(
        understander=_FakeUnderstander(count=1),
        segmenter=_FakeSegmenter(n=1),
        reviewer=_FakeReviewer(issues=["这块把墙吃进去了"]),
    )
    out = s.run(_inputs(input_type="image", image_url="fake://x"))
    assert out.attrs["technique_trace"]["outcome"] != "converged"


# ── 约束侧确定性 ────────────────────────────────────────────────────────

def test_sketch_to_regions_is_deterministic():
    s = SceneUnderstandStage(
        understander=_FakeUnderstander(count=1),
        segmenter=_FakeSegmenter(n=1),
    )
    inp = PipelineInput(input_type="image", scene_type="house",
                        image_url="fake://x")

    sketch = s.sketch("fake://x", inp, SemanticPrior(),
                      input_kind="drawing", image_height_px=100)
    a = s._sketch_to_regions(sketch, inp, 100)
    b = s._sketch_to_regions(sketch, inp, 100)

    assert [r.boundary.points for r in a] == [r.boundary.points for r in b]


def test_regions_have_positive_area():
    s = SceneUnderstandStage(
        understander=_FakeUnderstander(count=1),
        segmenter=_FakeSegmenter(n=1, size=60),
    )
    out = s.run(_inputs(input_type="image", image_url="fake://x"))
    assert len(out.regions) >= 1
    assert all(r.area > 0 for r in out.regions)


# ── 其他路线 ────────────────────────────────────────────────────────────

def test_scene_vector_route_works():
    sv = {"rooms": [{"id": "r1", "type": "bedroom",
                     "floor": [[0, 0], [4, 0], [4, 4], [0, 4]], "height": 2.8}]}
    out = SceneUnderstandStage().run(_inputs(scene_vector=sv))
    assert len(out.regions) == 1
    assert out.regions[0].area == pytest.approx(16.0)


def test_empty_input_returns_empty():
    assert SceneUnderstandStage().run(_inputs()).regions == []


def test_understander_failure_does_not_block():
    """大脑不可用不应阻断流程（降级为无先验）。"""

    class _Broken:
        def understand(self, image, *, scene_type="house"):
            raise RuntimeError("LLM 挂了")

    s = SceneUnderstandStage(
        understander=_Broken(),
        segmenter=_FakeSegmenter(n=1),
    )
    out = s.run(_inputs(input_type="image", image_url="fake://x"))
    assert isinstance(out, UnderstandOutput)
