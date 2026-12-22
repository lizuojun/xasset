# tests/pipeline/test_w1_1_foundation.py
"""W1.1 基础项回归测试：
1. C6 修复：mountain / desert 默认用 StubSegmenter（不继承 house 阈值分割器）；
2. 冗余目录 data/wild/ 已清理；
3. Pipeline.run_auto：用户指定优先、auto 触发分类→分发、低置信/失败显式拒绝。
"""
from pathlib import Path

import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, SceneClassificationError
from xasset.pipeline.registry import create_registry
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.understand.desert import DesertUnderstandStage
from xasset.pipeline.stages.understand.interfaces import StubSegmenter
from xasset.pipeline.stages.understand.mountain import MountainUnderstandStage
from xasset.pipeline.stages.understand.segmenters import ThresholdRegionSegmenter
from xasset.scene.classify import SceneClassification


# ── C6 回归：5 个室外场景全部默认 StubSegmenter，不误用 house 阈值分割器 ──

def test_mountain_defaults_to_stub_segmenter():
    st = MountainUnderstandStage(use_multimodal_brain=False)
    assert isinstance(st._segmenter, StubSegmenter)
    assert not isinstance(st._segmenter, ThresholdRegionSegmenter)


def test_desert_defaults_to_stub_segmenter():
    st = DesertUnderstandStage(use_multimodal_brain=False)
    assert isinstance(st._segmenter, StubSegmenter)
    assert not isinstance(st._segmenter, ThresholdRegionSegmenter)


def test_all_outdoor_scenes_in_registry_do_not_use_house_threshold_segmenter():
    reg = create_registry()
    # house 仍保持阈值分割器
    assert isinstance(reg.get("understand", "house")._segmenter, ThresholdRegionSegmenter)
    # 5 个室外场景全部用 StubSegmenter，绝不用室内户型图阈值分割器乱切
    for scene in ("urban", "rural", "mountain", "ocean", "desert"):
        seg = reg.get("understand", scene)._segmenter
        assert isinstance(seg, StubSegmenter), f"{scene} 不应默认使用 {type(seg).__name__}"


def test_mountain_and_desert_ignore_drawing_image_instead_of_threshold_slicing():
    """传入户型图+input_kind=drawing，mountain/desert 不应拿室内阈值分割器切出 7 个房间。"""
    img = Path("data/test_images/sample_floorplan.jpg")
    if not img.exists():
        pytest.skip("测试图不存在")
    for cls, scene in ((MountainUnderstandStage, "mountain"), (DesertUnderstandStage, "desert")):
        st = cls(use_multimodal_brain=False)
        inp = PipelineInput(
            input_type="image",
            scene_type=scene,
            image_url=str(img),
            constraints={"input_kind": "drawing"},
        )
        out = st.run(StageInputs(inp, {}))
        assert out.regions == []


def test_redundant_wild_data_dir_removed():
    assert not Path("data/wild").exists()


# ── Pipeline.run_auto：分类 → 分发统一入口 ────────────────────────────────

def test_run_auto_respects_user_specified_scene_type():
    """用户显式给出 scene_type 时直接走对应场景，不调用 LLM 分类。"""
    reg = create_registry()
    pipe = Pipeline(reg)
    called = {"llm": False}

    def fake_classifier(*, user_scene_type=None, image=None, text=None):
        if user_scene_type:
            return SceneClassification(scene_type=user_scene_type, confidence=1.0, source="user")
        called["llm"] = True
        return SceneClassification(scene_type="ocean", confidence=0.9, source="llm")

    sv = {"rooms": [{"id": "r1", "type": "road", "floor": [[0, 0], [10, 0], [10, 5], [0, 5]]}]}
    inp = PipelineInput(input_type="vector", scene_type="urban", scene_vector=sv)
    ctx = pipe.run_auto(inp, ["understand", "geometry"], classifier=fake_classifier)

    assert not called["llm"]
    assert ctx.status == "done"
    assert ctx.classification.scene_type == "urban"
    assert ctx.classification.source == "user"
    assert ctx.stage_outputs["understand"].scene_type == "urban"
    assert len(ctx.stage_outputs["geometry"].scene_mesh.regions) == 1


def test_run_auto_classifies_and_dispatches_when_scene_is_auto():
    """scene_type 默认 auto 时，通过分类器判定场景并路由到对应 Stage。"""
    reg = create_registry()
    pipe = Pipeline(reg)

    def fake_classifier(*, user_scene_type=None, image=None, text=None):
        assert user_scene_type is None
        assert text == "深海与珊瑚礁"
        return SceneClassification(scene_type="ocean", confidence=0.92, source="llm", reason="海洋描述")

    sv = {"rooms": [{"id": "d1", "type": "deep_water", "low": -120, "height": 120,
                     "floor": [[0, 0], [50, 0], [50, 50], [0, 50]]}]}
    inp = PipelineInput(input_type="vector", text_description="深海与珊瑚礁", scene_vector=sv)
    assert inp.scene_type == "auto"

    ctx = pipe.run_auto(inp, ["understand", "geometry"], classifier=fake_classifier)
    # 原输入对象不被原地污染
    assert inp.scene_type == "auto"
    assert ctx.status == "done"
    assert ctx.classification.scene_type == "ocean"
    assert ctx.stage_outputs["understand"].scene_type == "ocean"
    assert ctx.stage_outputs["geometry"].scene_mesh.regions[0].floor.vertices[0][1] == pytest.approx(-120.0)


def test_run_auto_rejects_failed_classification():
    """分类失败必须显式抛 SceneClassificationError，绝不静默默认 house。"""
    pipe = Pipeline(create_registry())

    def fail_classifier(**_):
        return SceneClassification(scene_type="", confidence=0.0, source="unknown", reason="LLM 不可用")

    inp = PipelineInput(input_type="text", scene_type="auto", text_description="模糊描述")
    with pytest.raises(SceneClassificationError, match="无法确定场景类型"):
        pipe.run_auto(inp, ["understand"], classifier=fail_classifier)


def test_run_auto_rejects_low_confidence():
    """置信度低于阈值时显式拒绝，要求用户指定。"""
    pipe = Pipeline(create_registry())

    def low_conf(**_):
        return SceneClassification(scene_type="rural", confidence=0.35, source="llm")

    inp = PipelineInput(input_type="text", scene_type="", text_description="不确定是什么")
    with pytest.raises(SceneClassificationError, match="置信度过低"):
        pipe.run_auto(inp, ["understand"], min_confidence=0.6, classifier=low_conf)
