# tests/pipeline/test_urban_config.py
"""urban 场景配置（data/urban/scene.json）与场景知识外置测试。

验证三件事：
1. urban 的 region_types 词表就是 scene.json 里那 8 个（契约不新增字段，
   差异体现在取值）；
2. elevation 语义是**建筑高度**：default_room_height = 15（不是 house 的 2.8）；
3. 贴地区域名单（ground_region_types）来自配置，代码里不硬编码；
   house 没有这个概念（恒 False），行为不变。
"""
import json
from pathlib import Path

import pytest

from xasset.scene.config import available_scenes, load_scene_config

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def urban():
    return load_scene_config("urban")


# ── 加载与词表 ──────────────────────────────────────────────────────────

def test_urban_config_loads(urban):
    assert urban.scene == "urban"
    assert urban.display_name == "城市/室外"
    assert "urban" in available_scenes()


def test_urban_has_all_region_types(urban):
    """urban 词表：8 个用地类型（与 data/urban/scene.json 一致）。"""
    expected = {
        "road", "plaza", "green_space", "parking",
        "building_footprint", "courtyard", "water_feature", "playground",
    }
    assert set(urban.region_type_names()) == expected
    for rt in expected:
        assert urban.has_region_type(rt), f"缺少区域类型 {rt}"


def test_urban_area_priors_are_metric_scale(urban):
    """urban 的典型面积是几十~几千 m² 量级（与 house 的 2~45 m² 不同量级）。"""
    for rt in urban.region_type_names():
        low, high = urban.typical_area(rt)
        assert low >= 20.0, f"{rt} 面积下限 {low} 不符合城市场景量级"
        assert high <= 10000.0
    fb_low, fb_high = urban.fallback_typical_area_m2
    assert fb_low >= 20.0 and fb_high <= 10000.0


# ── elevation 语义：建筑高度 ─────────────────────────────────────────────

def test_urban_elevation_is_building_height():
    """urban 的 elevation 语义是**建筑高度**：default_room_height = 15（不是 2.8）。"""
    raw = json.loads(
        (PROJECT_ROOT / "data" / "urban" / "scene.json").read_text(encoding="utf-8")
    )
    assert raw["default_room_height"] == pytest.approx(15.0)
    # house 的层高仍保持 2.8（场景知识分场景存放）
    house_raw = json.loads(
        (PROJECT_ROOT / "data" / "house" / "scene.json").read_text(encoding="utf-8")
    )
    assert house_raw["default_room_height"] == pytest.approx(2.8)


# ── 贴地区域名单（场景知识外置）─────────────────────────────────────────

def test_urban_ground_region_types_from_config(urban):
    """贴地区域（只有地面、不拉高度）来自 scene.json，不是代码里写死的。"""
    raw = json.loads(
        (PROJECT_ROOT / "data" / "urban" / "scene.json").read_text(encoding="utf-8")
    )
    raw_ground = set(raw["ground_region_types"])
    assert set(urban.ground_region_types) == raw_ground
    # 道路 / 广场 / 绿地是地面类；建筑基底是立体体块
    for rt in ("road", "plaza", "green_space", "parking", "courtyard",
               "water_feature", "playground"):
        assert urban.is_ground_region_type(rt), f"{rt} 应是贴地区域"
    assert not urban.is_ground_region_type("building_footprint"), (
        "building_footprint 是建筑基底（立体体块），不应是贴地区域"
    )


def test_house_has_no_ground_region_types():
    """house 没配 ground_region_types → 恒 False，行为不变。"""
    house = load_scene_config("house")
    assert house.ground_region_types == frozenset()
    assert not house.is_ground_region_type("living_room")
    assert not house.is_ground_region_type("bedroom")


def test_stage_code_does_not_hardcode_region_names():
    """urban 的 understand / geometry 源码里不把 region_type 名写进逻辑。

    只在 docstring/注释里举例说明是允许的（``building_footprint`` 等会出现
    在说明文字里）；**代码行**（非注释/文档）里不应有这些名字的字面量。
    """
    import ast

    stage_files = [
        PROJECT_ROOT / "xasset" / "pipeline" / "stages" / "understand" / "urban" / "scene_understand.py",
        PROJECT_ROOT / "xasset" / "pipeline" / "stages" / "geometry" / "urban" / "mesh_build.py",
    ]
    names = {"building_footprint", "green_space", "water_feature", "playground", "courtyard"}
    for path in stage_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # 收集代码里所有字符串字面量（docstring 是 Expr(Constant) 的 str，
        # 单独跳过；其余字符串常量 / 注释都不在 AST 里）
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                if isinstance(node.value.value, str):
                    docstrings.add(id(node.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) in docstrings:
                    continue
                assert node.value not in names, (
                    f"{path.name} 的代码里硬编码了区域名 {node.value!r}"
                )
