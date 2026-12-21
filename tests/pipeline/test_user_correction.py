# tests/pipeline/test_user_correction.py
"""验证「用户用自然语言纠正 understand 输出」的完整链路。

三层：

1. **解析**（`corrections.py`）：自然语言 → `StructuredCorrection`
   - 类型归一化（中文 / 英文 / 带前缀）
   - 显式指代（`region_2`）不走 LLM
   - LLM 指代（"那块最大的"）→ 目标对上号
   - 降级：LLM 不可用 → `None`，不抛异常
2. **应用**（`SceneUnderstandStage`）：`region_type` 真的被改了
   - 三种入口：`interventions=[...]` / `constraints["user_instruction"]` /
     `intervention_source` 回调
   - 结构化输入（scene_vector）路线也生效
3. **降级**：LLM 不可用时原有结果保留、流程不崩

**不依赖真实 LLM**：LLM 调用用 monkeypatch `call_llm` 的假响应，
真实调用验证放在 `scripts/` 里手工跑（见 `out/measure_after.py` 的记录）。
"""
from __future__ import annotations

import pytest

from xasset.llm import LLMResponse
from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas.understand import Polygon, SceneRegion, UnderstandOutput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.contracts import (
    RegionMask,
    SemanticPrior,
)
from xasset.pipeline.stages.understand.corrections import (
    RegionView,
    StructuredCorrection,
    _explicit_region_id,
    describe_regions,
    normalize_region_type,
    parse_correction,
    parse_correction_response,
)
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
from xasset.pipeline.technique import Intervention, Stage as TechStage
from xasset.scene.config import load_scene_config


# ── 假 LLM 响应 ──────────────────────────────────────────────────────────

def _fake_llm(monkeypatch, payload: str, calls: list | None = None):
    """把 `corrections._ask_llm` 的底层 `call_llm` 换成假响应。"""
    import xasset.llm as llm_mod

    def fake_call(request, **kw):
        if calls is not None:
            calls.append(request)
        return LLMResponse(text=payload)

    monkeypatch.setattr(llm_mod, "call_llm", fake_call)
    return fake_call


def _fake_llm_unavailable(monkeypatch):
    """模拟 LLM 不可用（没配 key）。"""
    import xasset.llm as llm_mod

    def fake_call(request, **kw):
        raise llm_mod.ProviderUnavailable("没配 key")

    monkeypatch.setattr(llm_mod, "call_llm", fake_call)


def _fake_llm_exception(monkeypatch):
    """模拟 LLM 调用抛出意外异常。"""
    import xasset.llm as llm_mod

    def fake_call(request, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(llm_mod, "call_llm", fake_call)


# ── 场景 fixture ─────────────────────────────────────────────────────────

def _regions():
    """4 个区域：最大的 region_0 未标注、region_2 是 kitchen。"""
    return [
        SceneRegion(
            region_id="region_0", region_type="", area=19.02,
            boundary=Polygon(points=[(0, 0), (4, 0), (4, 4), (0, 4)]),
        ),
        SceneRegion(
            region_id="region_1", region_type="living_room", area=9.51,
            boundary=Polygon(points=[(4, 0), (6, 0), (6, 4), (4, 4)]),
        ),
        SceneRegion(
            region_id="region_2", region_type="kitchen", area=8.91,
            boundary=Polygon(points=[(0, 4), (4, 4), (4, 6), (0, 6)]),
        ),
        SceneRegion(
            region_id="region_3", region_type="hallway", area=7.05,
            boundary=Polygon(points=[(4, 4), (6, 4), (6, 6), (4, 6)]),
        ),
    ]


class _FixedUnderstander:
    def understand(self, image, *, scene_type="house"):
        return SemanticPrior(expected_region_count=2)


class _FixedSegmenter:
    """两个相同大小的方块 → region_0 / region_1。"""

    supported_kinds = ("drawing",)

    def __init__(self, n=2, size=50):
        self.n, self.size = n, size

    def segment(self, image, *, prior=None, input_kind="drawing"):
        return [
            RegionMask(
                [[True] * self.size for _ in range(self.size)],
                origin_px=(i * self.size, 0),
            )
            for i in range(self.n)
        ]


def _stage(**kw):
    kw.setdefault("understander", _FixedUnderstander())
    kw.setdefault("segmenter", _FixedSegmenter())
    return SceneUnderstandStage(**kw)


def _image_input(**constraints):
    return PipelineInput(
        input_type="image",
        scene_type="house",
        image_url="fake://x",
        constraints={"input_kind": "drawing", **constraints},
    )


def _types(out):
    return {r.region_id: r.region_type for r in out.regions}


# ── 1. 类型归一化 ────────────────────────────────────────────────────────

class TestNormalizeType:
    def test_chinese_display_name(self):
        assert normalize_region_type("厨房") == "kitchen"
        assert normalize_region_type("客厅") == "living_room"

    def test_english_vocabulary_value(self):
        assert normalize_region_type("kitchen") == "kitchen"
        assert normalize_region_type("Living-Room") == "living_room"

    def test_prefix_suffix_tolerated(self):
        assert normalize_region_type("改成 kitchen") == "kitchen"
        assert normalize_region_type("改为kitchen") == "kitchen"

    def test_fuzzy_chinese(self):
        assert normalize_region_type("小卧室") == "bedroom"

    def test_unknown_returns_empty(self):
        """词表外的值不瞎猜。"""
        assert normalize_region_type("奇怪的空间") == ""

    def test_empty(self):
        assert normalize_region_type("") == ""

    def test_scene_vocabulary_respected(self):
        """urban 场景的'广场'不能被映射成 house 的词。"""
        urban = load_scene_config("urban")
        assert normalize_region_type("广场", urban) == "plaza"
        assert normalize_region_type("厨房", urban) == ""


# ── 2. 显式指代 ──────────────────────────────────────────────────────────

class TestExplicitReference:
    def test_explicit_id_in_instruction(self):
        regions = _regions()
        assert _explicit_region_id("region_2 是 kitchen", regions) == "region_2"

    def test_room_alias(self):
        regions = _regions()
        assert _explicit_region_id("room_1 改成卧室", regions) == "region_1"

    def test_unknown_id_not_accepted(self):
        """写错 id 不认 —— 交给 LLM / 保持原样。"""
        regions = _regions()
        assert _explicit_region_id("region_99 是厨房", regions) is None

    def test_no_id_returns_none(self):
        regions = _regions()
        assert _explicit_region_id("那块最大的其实是客厅", regions) is None


# ── 3. 解析 LLM 输出 ─────────────────────────────────────────────────────

class TestParseLLMResponse:
    def test_plain_json(self):
        text = '{"target": "region_0", "operation": "set_type", "value": "living_room"}'
        c = parse_correction_response(text, regions=_regions())
        assert c is not None
        assert c.target == "region_0"
        assert c.value == "living_room"
        assert c.ok

    def test_chinese_value_normalized(self):
        text = '{"target": "region_1", "operation": "set_type", "value": "卧室"}'
        c = parse_correction_response(text, regions=_regions())
        assert c.value == "bedroom"

    def test_markdown_code_block(self):
        text = '```json\n{"target": "region_0", "value": "living_room"}\n```'
        c = parse_correction_response(text, regions=_regions())
        assert c is not None and c.target == "region_0"

    def test_accepts_region_id_key(self):
        """LLM 可能用 region_id 而不是 target。"""
        text = '{"region_id": "region_2", "value": "kitchen"}'
        c = parse_correction_response(text, regions=_regions())
        assert c.target == "region_2"

    def test_hallucinated_id_rejected(self):
        """LLM 编了个不存在的 id → 不应用。"""
        text = '{"target": "region_99", "value": "kitchen"}'
        assert parse_correction_response(text, regions=_regions()) is None

    def test_unsupported_operation_rejected(self):
        text = '{"target": "region_0", "operation": "delete", "value": "kitchen"}'
        assert parse_correction_response(text, regions=_regions()) is None

    def test_garbage_returns_none(self):
        assert parse_correction_response("抱歉我无法理解", regions=_regions()) is None


# ── 4. parse_correction（含 LLM 指代）───────────────────────────────────

class TestParseCorrection:
    def test_explicit_target_does_not_call_llm(self, monkeypatch):
        """指令里写了 region_2 → 本地归一化，不调 LLM。"""
        calls: list = []
        _fake_llm(
            monkeypatch,
            '{"target": "region_0", "value": "bedroom"}',
            calls,
        )
        c = parse_correction("region_2 是 kitchen", _regions())
        assert c.target == "region_2"
        assert c.value == "kitchen"
        assert calls == []          # 没发请求

    def test_target_id_wins_over_llm(self, monkeypatch):
        """调用方给的 target_id 优先。"""
        _fake_llm(monkeypatch, '{"target": "region_0", "value": "kitchen"}')
        c = parse_correction(
            "这块改成厨房", _regions(), target_id="region_3",
        )
        assert c.target == "region_3"

    def test_llm_resolves_reference(self, monkeypatch):
        """'那块最大的' → LLM 对上 region_0。"""
        calls: list = []
        _fake_llm(
            monkeypatch,
            '{"target": "region_0", "operation": "set_type", '
            '"value": "living_room", "reason": "最大的 19m²"}',
            calls,
        )
        c = parse_correction("那块最大的（19m²）其实是客厅", _regions())
        assert c.target == "region_0"
        assert c.value == "living_room"
        assert len(calls) == 1

    def test_llm_sees_region_descriptions(self, monkeypatch):
        """请求里必须带上区域描述（id / 类型 / 面积 / 方位）。"""
        calls: list = []
        _fake_llm(monkeypatch, '{"target": "region_0", "value": "living_room"}', calls)
        parse_correction("那块最大的其实是客厅", _regions())
        payload = "\n".join(
            p.text or ""
            for m in calls[0].messages
            for p in m.parts
        )
        assert "region_0" in payload
        assert "19.0m²" in payload
        assert "living_room" in payload       # 词表
        assert "那块最大的" in payload

    def test_llm_unavailable_returns_none(self, monkeypatch):
        _fake_llm_unavailable(monkeypatch)
        assert parse_correction("那块最大的其实是客厅", _regions()) is None

    def test_llm_exception_returns_none(self, monkeypatch):
        """任何意外都不让流程崩。"""
        _fake_llm_exception(monkeypatch)
        assert parse_correction("那块最大的其实是客厅", _regions()) is None

    def test_garbage_llm_output_returns_none(self, monkeypatch):
        _fake_llm(monkeypatch, "我听不懂")
        assert parse_correction("那块最大的其实是客厅", _regions()) is None

    def test_empty_instruction(self, monkeypatch):
        _fake_llm(monkeypatch, '{"target": "region_0", "value": "kitchen"}')
        assert parse_correction("", _regions()) is None
        assert parse_correction("   ", _regions()) is None

    def test_no_regions(self, monkeypatch):
        _fake_llm(monkeypatch, '{"target": "region_0", "value": "kitchen"}')
        assert parse_correction("region_0 是厨房", []) is None


# ── 5. 区域描述 ──────────────────────────────────────────────────────────

class TestDescribeRegions:
    def test_describes_every_region(self):
        text = describe_regions(_regions())
        for rid in ("region_0", "region_1", "region_2", "region_3"):
            assert rid in text
        assert "19.0m²" in text
        assert "kitchen" in text
        assert "(未标注)" in text

    def test_empty(self):
        assert describe_regions([]) == "(没有任何区域)"

    def test_region_view_uses_pixels_unit(self):
        """mask 视图（像素）不冒称平方米。"""
        views = [
            RegionView("region_0", area=100, center=(0.1, 0.1)),
            RegionView("region_1", area=50, center=(0.9, 0.9)),
        ]
        text = describe_regions(views, area_unit="像素")
        assert "100.0像素" in text
        assert "m²" not in text

    def test_position_hint(self):
        text = describe_regions(_regions())
        lines = {l.split(":")[0].strip("- "): l for l in text.splitlines()}
        assert "位置=未知" not in text


# ── 6. 应用：三种入口 ────────────────────────────────────────────────────

class TestApplyViaInterventions:
    def test_interventions_list(self, monkeypatch):
        """入口 1：SceneUnderstandStage(interventions=[...])。"""
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "kitchen"}')
        s = _stage(interventions=[
            Intervention(
                stage=TechStage.AFTER_EXECUTE,
                instruction="region_1 是 kitchen",
                target_id="region_1",
            )
        ])
        out = s.run(StageInputs(_image_input(), {}))
        assert _types(out)["region_1"] == "kitchen"

    def test_user_instruction_constraint(self, monkeypatch):
        """入口 2：PipelineInput.constraints["user_instruction"]。"""
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "kitchen"}')
        s = _stage()
        out = s.run(StageInputs(
            _image_input(user_instruction="region_1 是 kitchen"), {}
        ))
        assert _types(out)["region_1"] == "kitchen"

    def test_intervention_source_callback(self, monkeypatch):
        """入口 3：intervention_source 回调。"""
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "kitchen"}')
        s = _stage(intervention_source=lambda st: (
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="region_1 是 kitchen")
            if st is TechStage.AFTER_EXECUTE else None
        ))
        out = s.run(StageInputs(_image_input(), {}))
        assert _types(out)["region_1"] == "kitchen"

    def test_trace_records_applied_correction(self, monkeypatch):
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "kitchen"}')
        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="region_1 是厨房")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        trace = out.attrs["technique_trace"]
        assert trace["applied_corrections"][0]["value"] == "kitchen"
        assert trace["applied_corrections"][0]["target"] == "region_1"
        assert any("厨房" in str(c) for c in trace["user_corrections"])

    def test_natural_language_reference(self, monkeypatch):
        """自然语言指代：'第二间是卧室' → region_1 改成 bedroom。"""
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "bedroom"}')
        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="第二间是卧室")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        assert _types(out)["region_1"] == "bedroom"


class TestApplyViaSceneVector:
    """结构化输入（scene_vector）路线也要生效。"""

    def _vector_input(self, **constraints):
        sv = {"rooms": [
            {
                "id": "room_a", "type": "living_room",
                "floor": [[0, 0], [4, 0], [4, 4], [0, 4]],
            },
            {
                "id": "room_b", "type": "",
                "floor": [[4, 0], [8, 0], [8, 4], [4, 4]],
            },
        ]}
        return PipelineInput(
            input_type="text",
            scene_type="house",
            scene_vector=sv,
            constraints=dict(constraints),
        )

    def test_user_instruction_on_scene_vector(self, monkeypatch):
        _fake_llm(monkeypatch, '{"target": "room_b", "value": "kitchen"}')
        s = _stage()
        out = s.run(StageInputs(
            self._vector_input(user_instruction="room_b 是厨房"), {}
        ))
        regions = {r.region_id: r.region_type for r in out.regions}
        assert regions["room_b"] == "kitchen"

    def test_intervention_target_id_on_scene_vector(self):
        """显式 target_id（room_b）→ 本地归一化，不调 LLM。"""
        s = _stage(interventions=[
            Intervention(
                stage=TechStage.AFTER_EXECUTE,
                instruction="room_b 改成 kitchen",
                target_id="room_b",
            )
        ])
        out = s.run(StageInputs(self._vector_input(), {}))
        regions = {r.region_id: r.region_type for r in out.regions}
        assert regions["room_b"] == "kitchen"

    def test_scene_vector_keeps_other_regions(self):
        s = _stage(interventions=[
            Intervention(
                stage=TechStage.AFTER_EXECUTE,
                instruction="room_b 是 kitchen",
                target_id="room_b",
            )
        ])
        out = s.run(StageInputs(self._vector_input(), {}))
        regions = {r.region_id: r.region_type for r in out.regions}
        assert regions["room_a"] == "living_room"


# ── 7. 降级：LLM 不可用 ─────────────────────────────────────────────────

class TestDegrade:
    def test_unavailable_keeps_result(self, monkeypatch):
        """LLM 不可用 → 原有结果保留，不崩。"""
        _fake_llm_unavailable(monkeypatch)
        base = _types(_stage().run(StageInputs(_image_input(), {})))

        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="第二间是卧室")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        # 没有纠正应用 → 类型与无介入时一致（只校验没被改坏/没崩）
        assert len(out.regions) == len(base)
        assert out.attrs["technique_trace"]["applied_corrections"] == []

    def test_unavailable_with_explicit_id_still_works(self, monkeypatch):
        """LLM 不可用但目标明确 → 本地归一化仍能改。"""
        _fake_llm_unavailable(monkeypatch)
        s = _stage(interventions=[
            Intervention(
                stage=TechStage.AFTER_EXECUTE,
                instruction="region_1 是 kitchen",
                target_id="region_1",
            )
        ])
        out = s.run(StageInputs(_image_input(), {}))
        assert _types(out)["region_1"] == "kitchen"

    def test_exception_does_not_crash(self, monkeypatch):
        _fake_llm_exception(monkeypatch)
        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="第二间是卧室")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        assert len(out.regions) == 2

    def test_unknown_type_keeps_original(self, monkeypatch):
        """LLM 给了词表外的值 → 不应用，保留原类型。"""
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "奇怪的空间"}')
        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="region_1 改成奇怪的空间")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        assert _types(out)["region_1"] == ""     # 原本就是空（未标注）

    def test_hallucinated_target_not_applied(self, monkeypatch):
        _fake_llm(monkeypatch, '{"target": "region_99", "value": "kitchen"}')
        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="这块改成厨房")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        assert out.attrs["technique_trace"]["applied_corrections"] == []


# ── 8. 契约不变 ──────────────────────────────────────────────────────────

class TestContractUnchanged:
    def test_only_region_type_changes(self, monkeypatch):
        """纠正只改 region_type 的取值，不改几何 / 字段结构。"""
        _fake_llm(monkeypatch, '{"target": "region_1", "value": "kitchen"}')
        s = _stage(interventions=[
            Intervention(
                stage=TechStage.AFTER_EXECUTE,
                instruction="region_1 是 kitchen",
                target_id="region_1",
            )
        ])
        out = s.run(StageInputs(_image_input(), {}))
        r = next(x for x in out.regions if x.region_id == "region_1")
        assert r.region_type == "kitchen"
        # 几何没变
        assert r.area > 0
        assert len(r.boundary.points) >= 3
        assert isinstance(out, UnderstandOutput)

    def test_intervention_still_recorded_even_if_not_applied(self, monkeypatch):
        """没应用成功的纠正也要留痕（便于排查）。"""
        _fake_llm_unavailable(monkeypatch)
        s = _stage(interventions=[
            Intervention(stage=TechStage.AFTER_EXECUTE, instruction="第二间是卧室")
        ])
        out = s.run(StageInputs(_image_input(), {}))
        trace = out.attrs["technique_trace"]
        assert any("卧室" in str(c) for c in trace["user_corrections"])
