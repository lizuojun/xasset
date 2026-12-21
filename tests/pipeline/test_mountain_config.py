# tests/pipeline/test_mountain_config.py
"""山林场景配置（data/mountain/scene.json）与场景知识外置测试。"""
import json
from pathlib import Path

import pytest

from xasset.scene.config import available_scenes, load_scene_config

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def mountain():
    return load_scene_config("mountain")


def test_mountain_config_loads(mountain):
    assert mountain.scene == "mountain"
    assert mountain.display_name == "山林"
    assert "mountain" in available_scenes()


def test_mountain_has_expected_region_types(mountain):
    """山林词表：山脊 / 林块 / 草坡 / 溪谷 / 溪流 / 林间空地 / 崖壁。"""
    for rt in (
        "ridge", "forest_patch", "grass_slope", "valley",
        "stream", "clearing", "cliff",
    ):
        assert mountain.has_region_type(rt), f"缺少区域类型 {rt}"


def test_mountain_area_priors_are_metric_scale(mountain):
    """山地面积是几百~几万 m² 量级（与 house 的 2~45 m² 不同量级）。"""
    for rt in mountain.region_type_names():
        low, high = mountain.typical_area(rt)
        assert low >= 50.0, f"{rt} 面积下限 {low} 不符合山地量级"
        assert high <= 100000.0
    fb_low, fb_high = mountain.fallback_typical_area_m2
    assert fb_low >= 50.0


def test_mountain_elevation_is_altitude_span():
    """mountain 的 elevation 语义是海拔跨度：default_room_height = 300（不是 2.8）。"""
    raw = json.loads(
        (PROJECT_ROOT / "data" / "mountain" / "scene.json").read_text(encoding="utf-8")
    )
    assert raw["default_room_height"] == pytest.approx(300.0)
    # house 的层高仍保持不变（场景知识分场景存放）
    house_raw = json.loads(
        (PROJECT_ROOT / "data" / "house" / "scene.json").read_text(encoding="utf-8")
    )
    assert house_raw["default_room_height"] == pytest.approx(2.8)
