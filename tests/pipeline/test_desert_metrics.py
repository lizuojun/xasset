# tests/pipeline/test_desert_metrics.py
"""desert 端到端的**量化验证**：量轮廓匹配、面积对账、高度语义、无硬边。

这些测试和 `test_desert.py` 分开，用来回答「怎么确认结果是对的」：

| 量什么 | 怎么量 | 期望 |
|--------|--------|------|
| 轮廓贴合 | 输出的 boundary 与输入 floor 的顶点逐一比对 | 完全一致（归一化只去噪，不改轮廓） |
| 地面面积对账 | 三角面积和 == 多边形面积（Shoelace） | 误差 < 1e-9 |
| 高度语义 | elevation.high == 输入 height（相对 low 的高度） | 沙丘 35m / 绿洲 0.2m / 干河床兜底 20m |
| 无硬边 | geometry 不产出墙、不产出顶板 | walls == []，ceiling is None，role == sand_plane |
| 沙丘起伏 | 沙丘顶高度 = elevation.high（35m），地面在 low(0) | 起伏体现在 elevation 数值上，不拉竖直面 |
| 不破坏 house | house 的 understand/geometry 行为与注册结果不变 | 仍由 house 实现处理 |
"""
from __future__ import annotations

import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.stages.geometry.desert.mesh_build import DesertMeshBuildStage
from xasset.pipeline.stages.understand.desert import DesertUnderstandStage
from xasset.tools.geometry.extrude import quad_area, signed_area


DUNE = [[0.0, 0.0], [300.0, 0.0], [300.0, 200.0], [0.0, 200.0]]
OASIS = [[400.0, 0.0], [460.0, 0.0], [460.0, 60.0], [400.0, 60.0]]
WADI = [[0.0, 260.0], [400.0, 260.0], [400.0, 300.0], [0.0, 300.0]]

VECTOR = {
    "rooms": [
        {"id": "big_dune", "type": "dune", "floor": DUNE, "low": 0.0, "height": 80.0},
        {"id": "oasis", "type": "oasis", "floor": OASIS, "low": 0.0, "height": 0.3},
        {"id": "dry_wadi", "type": "dry_riverbed", "floor": WADI, "low": 0.0},
    ]
}


def _run():
    inp = PipelineInput(input_type="text", scene_type="desert", scene_vector=VECTOR)
    return Pipeline(create_registry()).run(
        inp, PipelineConfig(scene_type="desert", stages=["understand", "geometry"])
    )


def test_boundary_polygons_equal_input_floors():
    """量轮廓：输出的 boundary 与输入 floor 完全一致（4 顶点矩形）。"""
    ctx = _run()
    u = ctx.stage_outputs["understand"]
    by_id = {r.region_id: r for r in u.regions}
    for room in VECTOR["rooms"]:
        out_pts = [tuple(p) for p in by_id[room["id"]].boundary.points]
        in_pts = [tuple(p) for p in room["floor"]]
        assert out_pts == in_pts


def test_floor_triangulation_area_reconciles_with_polygon_area():
    """量面积：三角面积和 == 多边形面积（地面三角剖分无重叠/无缺口）。"""
    ctx = _run()
    g = ctx.stage_outputs["geometry"]
    for geom, room in zip(g.scene_mesh.regions, VECTOR["rooms"]):
        floor = geom.floor
        tri = quad_area([tuple(v) for v in floor.vertices], [tuple(f) for f in floor.faces])
        poly = abs(signed_area([tuple(p) for p in room["floor"]]))
        assert tri == pytest.approx(poly, rel=1e-9), f"{geom.region_id}: {tri} != {poly}"


def test_elevation_values_are_relief_heights():
    """量高度：沙丘 80m、绿洲 0.3m、干河床兜底 20m。"""
    ctx = _run()
    u = ctx.stage_outputs["understand"]
    e = {r.region_id: (r.elevation.low, r.elevation.high) for r in u.regions}
    assert e["big_dune"] == pytest.approx((0.0, 80.0))
    assert e["oasis"] == pytest.approx((0.0, 0.3))
    assert e["dry_wadi"] == pytest.approx((0.0, 20.0))


def test_sand_plane_ground_and_no_hard_boundary():
    """量几何：每个区域只有 1 块 sand_plane 地面，无墙、无顶板。"""
    ctx = _run()
    g = ctx.stage_outputs["geometry"]
    assert g.scene_mesh.walls == []
    for geom in g.scene_mesh.regions:
        assert geom.ceiling is None
        assert geom.walls == []
        assert geom.floor is not None
        assert geom.floor.role == "sand_plane"
        ys = {round(v[1], 6) for v in geom.floor.vertices}
        assert ys == {0.0}


def test_dune_relief_is_in_elevation_not_in_mesh():
    """起伏在 elevation 的 high 数值上，不用竖直面拉出来。"""
    ctx = _run()
    u = ctx.stage_outputs["understand"]
    g = ctx.stage_outputs["geometry"]
    dune_u = [r for r in u.regions if r.region_id == "big_dune"][0]
    dune_g = [r for r in g.scene_mesh.regions if r.region_id == "big_dune"][0]
    assert dune_u.elevation.high == pytest.approx(80.0)
    assert max(v[1] for v in dune_g.floor.vertices) == pytest.approx(0.0)


def test_undeclared_upstream_raises_for_desert_geometry():
    """依赖注入：desert geometry 未拿到 understand 时直接报错（不是静默 None）。"""
    stage = DesertMeshBuildStage()
    inp = PipelineInput(input_type="text", scene_type="desert")
    from xasset.pipeline.stage import StageInputs

    with pytest.raises(KeyError):
        stage.run(StageInputs(inp, {}))


def test_understand_is_deterministic():
    """同输入同输出（稳定性）。"""
    from xasset.pipeline.stage import StageInputs

    def run_once():
        inp = PipelineInput(input_type="text", scene_type="desert", scene_vector=VECTOR)
        out = DesertUnderstandStage().run(StageInputs(inp, {}))
        return out.model_dump()

    assert run_once() == run_once()
