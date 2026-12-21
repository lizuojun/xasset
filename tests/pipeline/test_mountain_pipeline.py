# tests/pipeline/test_mountain_pipeline.py
"""山林（mountain）场景 understand + geometry 端到端测试。

覆盖三件事：
1. mountain 的 scene_vector（山脊 / 林块 / 溪流 / 空地）→ understand 产出
   SceneRegion 列表（海拔语义是**海拔跨度**，low / high 都是绝对高度）；
2. geometry 把每个区域拉成地形面（floor，位于海拔高度，无墙），
   崖壁 / 山脊带顶面、其余自然区域没有顶面；
3. 自然边界是渐变的：understand 不做分割 / 不编造硬边，只接受输入的区域列表。

回归：house 的 elevation 语义（height = low 以上的高度）与阶段分发不变。
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.schemas import (
    GeometryOutput,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.schemas.common import ElevationRange, Polygon
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.mountain.mesh_build import (
    MountainMeshBuildStage,
)
from xasset.pipeline.stages.understand.mountain.mountain_understand import (
    MountainUnderstandStage,
)
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

# ── 测试数据 ────────────────────────────────────────────────────────────

RIDGE = [[0, 0], [200, 10], [220, 90], [30, 100]]          # 山脊（陡）
FOREST = [[250, 0], [450, 0], [460, 150], [260, 160]]      # 林块
STREAM = [[0, 200], [300, 210], [400, 230], [300, 245], [0, 235]]  # 溪流（狭长）
CLEARING = [[100, 300], [140, 300], [140, 340], [100, 340]]  # 林间空地


def _mountain_sv():
    """山脊 + 林块 + 溪流 + 林间空地，海拔按绝对高度给出。"""
    return {"rooms": [
        {"id": "ridge_1", "type": "ridge", "floor": RIDGE,
         "low": 900.0, "height": 1200.0},
        {"id": "forest_1", "type": "forest_patch", "floor": FOREST,
         "low": 620.0, "height": 740.0},
        {"id": "stream_1", "type": "stream", "floor": STREAM,
         "low": 410.0, "height": 413.0},
        {"id": "clearing_1", "type": "clearing", "floor": CLEARING},
    ]}


def _inputs(sv=None, scene_type="mountain"):
    inp = PipelineInput(input_type="vector", scene_type=scene_type, scene_vector=sv)
    return StageInputs(inp, {})


def _understand(sv=None, scene_type="mountain"):
    return MountainUnderstandStage().run(_inputs(sv or _mountain_sv(), scene_type))


def _geometry(understand, scene_type="mountain"):
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    return MountainMeshBuildStage().run(
        StageInputs(inp, {"understand": understand})
    )


# ── understand：海拔语义（绝对海拔） ────────────────────────────────────

def test_understand_keeps_absolute_altitude():
    """low=900, height=1200 → elevation 是 [900, 1200]（不是 900+1200）。"""
    out = _understand()
    assert isinstance(out, UnderstandOutput)
    assert out.scene_type == "mountain"
    ridge = {r.region_id: r for r in out.regions}["ridge_1"]
    assert ridge.elevation.low == pytest.approx(900.0)
    assert ridge.elevation.high == pytest.approx(1200.0)


def test_understand_region_fields():
    out = _understand()
    assert [r.region_id for r in out.regions] == [
        "ridge_1", "forest_1", "stream_1", "clearing_1",
    ]
    types = {r.region_id: r.region_type for r in out.regions}
    assert types == {
        "ridge_1": "ridge",
        "forest_1": "forest_patch",
        "stream_1": "stream",
        "clearing_1": "clearing",
    }
    # 面积由轮廓算出来，且与轮廓一致（不自相矛盾）
    for r in out.regions:
        assert r.area > 0
        assert isinstance(r.boundary, Polygon)
        assert len(r.boundary.points) >= 3


def test_understand_missing_high_uses_default_span():
    """没给海拔上界的区域用 data/mountain/scene.json 的 default_room_height。"""
    out = _understand()
    clearing = {r.region_id: r for r in out.regions}["clearing_1"]
    # scene.json: default_room_height = 300
    assert clearing.elevation.high == pytest.approx(clearing.elevation.low + 300.0)


def test_understand_explicit_high_wins_over_height():
    sv = {"rooms": [
        {"id": "r1", "type": "grass_slope", "floor": CLEARING,
         "low": 100.0, "high": 350.0, "height": 999.0},
    ]}
    out = _understand(sv)
    r = out.regions[0]
    assert r.elevation.high == pytest.approx(350.0)


# ── understand：自然边界 = 不做分割、不编硬边 ────────────────────────────

def test_understand_marks_no_hard_boundary():
    out = _understand()
    assert out.attrs["boundary_mode"] == "no_hard_boundary"


def test_understand_does_not_invent_fixed_edges():
    """自然边界是渐变的：输入没给边，就不编 fixed_edge。"""
    out = _understand()
    for r in out.regions:
        assert r.semantics.features == []
        assert r.semantics.fixed_edges == []


def test_understand_accepts_regions_verbatim():
    """不做分割：输入的每个 region 都落成一个 SceneRegion（不丢、不合并）。"""
    out = _understand()
    assert len(out.regions) == len(_mountain_sv()["rooms"])
    # 轮廓点数保持输入（不做正交化 / 不重采样）
    ridge = out.regions[0]
    assert len(ridge.boundary.points) == len(RIDGE)


def test_understand_unknown_region_type_not_rejected():
    """面积区间只是先验：未知类型 / 超大区域不判「非法」，不丢区域。"""
    out = _understand()
    forest = {r.region_id: r for r in out.regions}["forest_1"]
    assert forest.area > 10000.0  # 约 3.1 万 m² 的林块，远超常规房间量级
    # 未知类型（词表外）照样落成 SceneRegion，类型原样保留
    sv = {"rooms": [
        {"id": "x1", "type": "not_in_vocab", "floor": CLEARING, "low": 10.0, "high": 20.0},
    ]}
    unknown = _understand(sv)
    assert unknown.regions[0].region_type == "not_in_vocab"


def test_understand_degenerate_region_skipped():
    sv = {"rooms": [
        {"id": "bad", "type": "ridge", "floor": [[0, 0], [1, 0], [2, 0]]},
        {"id": "good", "type": "ridge", "floor": CLEARING},
    ]}
    out = _understand(sv)
    assert [r.region_id for r in out.regions] == ["good"]


# ── geometry：地形面（海拔高度、无墙） ─────────────────────────────────

def test_geometry_terrain_at_altitude():
    understand = _understand()
    out = _geometry(understand)
    assert isinstance(out, GeometryOutput)
    assert out.scene_type == "mountain"
    assert len(out.scene_mesh.regions) == 4

    by_id = {g.region_id: g for g in out.scene_mesh.regions}
    assert by_id["ridge_1"].floor.vertices[0][1] == pytest.approx(900.0)
    assert by_id["forest_1"].floor.vertices[0][1] == pytest.approx(620.0)
    assert by_id["stream_1"].floor.vertices[0][1] == pytest.approx(410.0)
    # 地形面朝上，role 是开放的 "terrain"
    for g in out.scene_mesh.regions:
        assert g.floor.role == "terrain"
        assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in g.floor.normals)


def test_geometry_no_walls():
    """自然边界不拉竖直墙：每个区域的 walls 为空，场景级共享墙池也为空。"""
    out = _geometry(_understand())
    assert out.scene_mesh.walls == []
    for g in out.scene_mesh.regions:
        assert g.walls == []


def test_geometry_cliff_and_ridge_have_top_face():
    """四面陡立的崖壁 / 山脊带顶面（elevation.high 高度、朝下）。"""
    sv = {"rooms": [
        {"id": "c1", "type": "cliff", "floor": CLEARING, "low": 50.0, "height": 80.0},
        {"id": "f1", "type": "forest_patch", "floor": FOREST, "low": 60.0, "height": 90.0},
    ]}
    out = _geometry(_understand(sv))
    by_id = {g.region_id: g for g in out.scene_mesh.regions}
    assert by_id["c1"].ceiling is not None
    assert by_id["c1"].ceiling.role == "terrain_top"
    assert by_id["c1"].ceiling.vertices[0][1] == pytest.approx(80.0)
    # 林块没有顶面（自然区域不是封闭体）
    assert by_id["f1"].ceiling is None


def test_geometry_normals_and_faces_valid():
    out = _geometry(_understand())
    for g in out.scene_mesh.regions:
        for sm in [g.floor, g.ceiling]:
            if sm is None:
                continue
            assert len(sm.vertices) == len(sm.normals) == len(sm.uvs)
            for face in sm.faces:
                assert len(face) == 3
                assert all(0 <= idx < len(sm.vertices) for idx in face)


def test_geometry_preserves_region_order_and_ids():
    out = _geometry(_understand())
    assert [g.region_id for g in out.scene_mesh.regions] == [
        "ridge_1", "forest_1", "stream_1", "clearing_1",
    ]


def test_geometry_empty_regions():
    out = _geometry(UnderstandOutput(scene_type="mountain", regions=[]))
    assert out.scene_mesh.regions == []
    assert out.scene_mesh.walls == []


def test_geometry_degenerate_polygon_skipped():
    bad = SceneRegion(
        region_id="bad", region_type="ridge",
        boundary=Polygon(points=[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)]),
        area=0.0, elevation=ElevationRange(low=10.0, high=20.0),
    )
    out = _geometry(UnderstandOutput(scene_type="mountain", regions=[bad]))
    assert out.scene_mesh.regions == []


def test_geometry_default_span_from_scene_config():
    """elevation.high 为空时用 scene.json 的 default_room_height（300）补。"""
    region = SceneRegion(
        region_id="r1", region_type="grass_slope",
        boundary=Polygon(points=[(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]),
        area=100.0, elevation=ElevationRange(low=0.0, high=None),
    )
    out = _geometry(UnderstandOutput(scene_type="mountain", regions=[region]))
    assert out.attrs["default_elevation_span"] == pytest.approx(300.0)
    assert out.scene_mesh.level_height == pytest.approx(300.0)


# ── 契约 & 分发 ────────────────────────────────────────────────────────

def test_stage_contracts():
    assert MountainUnderstandStage.layer == "understand"
    assert MountainUnderstandStage.scene_types == ["mountain"]
    assert MountainUnderstandStage.requires == []
    assert MountainUnderstandStage.output_type is UnderstandOutput
    assert MountainMeshBuildStage.layer == "geometry"
    assert MountainMeshBuildStage.scene_types == ["mountain"]
    assert MountainMeshBuildStage.requires == ["understand"]
    assert MountainMeshBuildStage.output_type is GeometryOutput


def test_registry_routes_scenes_separately():
    registry = create_registry()
    assert isinstance(registry.get("understand", "mountain"), MountainUnderstandStage)
    assert isinstance(registry.get("geometry", "mountain"), MountainMeshBuildStage)
    # house 分发不受影响
    assert type(registry.get("understand", "house")) is SceneUnderstandStage
    assert registry.get("geometry", "house").scene_types == ["house"]


def test_full_pipeline_mountain_understand_and_geometry():
    """走真实 Pipeline（注册表 + 依赖注入 + 输出类型强校验）。"""
    registry = create_registry()
    inp = PipelineInput(
        input_type="vector",
        scene_type="mountain",
        scene_vector=_mountain_sv(),
    )
    ctx = Pipeline(registry).run(
        inp,
        PipelineConfig(scene_type="mountain", stages=["understand", "geometry"]),
    )
    assert ctx.status == "done"
    understand = ctx.stage_outputs["understand"]
    geometry = ctx.stage_outputs["geometry"]
    assert isinstance(understand, UnderstandOutput)
    assert isinstance(geometry, GeometryOutput)
    assert len(understand.regions) == 4
    assert len(geometry.scene_mesh.regions) == 4


# ── 回归：house 海拔语义不变 ───────────────────────────────────────────

def test_house_height_still_relative_to_low():
    """house 的 height = low 以上的高度（low=3, height=2.8 → high=5.8）。"""
    sv = {"rooms": [
        {"id": "r1", "type": "bedroom", "floor": [[0, 0], [4, 0], [4, 3], [0, 3]],
         "low": 3.0, "height": 2.8},
    ]}
    inp = PipelineInput(input_type="vector", scene_type="house", scene_vector=sv)
    out = SceneUnderstandStage().run(StageInputs(inp, {}))
    assert out.regions[0].elevation.low == pytest.approx(3.0)
    assert out.regions[0].elevation.high == pytest.approx(5.8)
