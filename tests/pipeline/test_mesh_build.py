# tests/pipeline/test_mesh_build.py
"""MeshBuildStage 接入测试：UnderstandOutput → GeometryOutput 的 2D→3D 拉伸。"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.schemas import (
    GeometryOutput,
    SceneRegion,
    UnderstandOutput,
)
from xasset.pipeline.schemas.common import ElevationRange, Polygon
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage

RECT = [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]
L_SHAPE = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (2.0, 2.0), (2.0, 4.0), (0.0, 4.0)]


def _run(regions, scene_type="house"):
    understand = UnderstandOutput(scene_type=scene_type, regions=regions)
    inp = PipelineInput(input_type="text", scene_type=scene_type)
    return MeshBuildStage().run(StageInputs(inp, {"understand": understand}))


def _region(region_id="r1", points=RECT, height=None, low=0.0):
    elevation = ElevationRange(low=low, high=height)
    return SceneRegion(
        region_id=region_id,
        region_type="living_room",
        boundary=Polygon(points=points),
        area=12.0,
        elevation=elevation,
    )


# ── 单个矩形房间 ──

def test_rect_room_floor_ceiling_walls():
    out = _run([_region(height=2.8)])
    assert isinstance(out, GeometryOutput)
    assert out.scene_type == "house"
    assert len(out.scene_mesh.regions) == 1
    geom = out.scene_mesh.regions[0]
    assert geom.region_id == "r1"

    # floor / ceiling：4 顶点、2 三角形
    floor = geom.floor
    assert floor is not None
    assert floor.role == "floor" and floor.region_id == "r1"
    assert len(floor.vertices) == 4
    assert len(floor.faces) == 2
    assert all(v[1] == pytest.approx(0.0) for v in floor.vertices)
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in floor.normals)
    assert len(floor.uvs) == 4

    ceiling = geom.ceiling
    assert ceiling is not None
    assert ceiling.role == "ceiling"
    assert all(v[1] == pytest.approx(2.8) for v in ceiling.vertices)
    assert all(n == pytest.approx((0.0, -1.0, 0.0)) for n in ceiling.normals)
    assert len(ceiling.faces) == 2

    # walls：有厚度墙带（整栋内墙实体区域的轮廓边）——
    # 外环 4 边（外扩内墙厚 0.12）+ 洞 4 边（= 房间本身），共用墙只算一次
    assert [w.edge_index for w in geom.walls] == list(range(len(geom.walls)))
    assert len(geom.walls) > 0
    for w in geom.walls:
        assert len(w.submeshes) == 1
        sm = w.submeshes[0]
        assert sm.role == "wall_inner"
        assert len(sm.vertices) == 4
        assert len(sm.faces) == 2
        assert len(sm.normals) == 4
        assert len(sm.uvs) == 4
        # 墙面法线是水平的（y 分量为 0）
        assert all(abs(n[1]) < 1e-9 for n in sm.normals)
    # 墙带外环与房间轮廓对齐：墙带的边界落在「房间边 ± 内墙厚」上
    xs = sorted({round(v[0], 6) for w in geom.walls for v in w.submeshes[0].vertices})
    assert xs[0] == pytest.approx(-0.12) and xs[-1] == pytest.approx(4.12)


def test_rect_room_height_default_when_missing():
    """elevation.high 为 None 时按默认层高兜底（data/house/scene.json）。"""
    out = _run([_region(height=None)])
    geom = out.scene_mesh.regions[0]
    assert geom.ceiling is not None
    assert all(v[1] == pytest.approx(2.8) for v in geom.ceiling.vertices)
    assert out.attrs["default_room_height"] == 2.8


def test_signed_indices_reference_valid_vertices():
    out = _run([_region(height=2.8)])
    geom = out.scene_mesh.regions[0]
    meshes = [geom.floor, geom.ceiling] + [w.submeshes[0] for w in geom.walls]
    for sm in meshes:
        for face in sm.faces:
            assert len(face) == 3
            for idx in face:
                assert 0 <= idx < len(sm.vertices)


# ── 凹多边形 / 退化输入 / 空输入 ──

def test_concave_polygon_extruded():
    out = _run([_region(points=L_SHAPE, height=2.8)])
    geom = out.scene_mesh.regions[0]
    assert geom.floor is not None
    assert len(geom.floor.vertices) == 6
    assert len(geom.floor.faces) == 4          # 凹多边形需要 4 个三角形
    # 墙带轮廓：外环 6 边（L 形外扩 0.12）+ 洞 6 边（L 形本身）
    assert len(geom.walls) == 12
    # 凹多边形的三角面积和 = 面积 12
    from xasset.tools.geometry.extrude import quad_area
    assert quad_area(
        [tuple(v) for v in geom.floor.vertices],
        [tuple(f) for f in geom.floor.faces],
    ) == pytest.approx(12.0)


def test_empty_regions():
    out = _run([])
    assert out.scene_mesh.regions == []
    assert isinstance(out, GeometryOutput)


def test_invalid_polygon_skipped_without_crash():
    """<3 点的轮廓在契约层就被拦掉了；这里直接构造一个绕过校验的最小对象验证健壮性。"""
    # 用 model_construct 绕过 Polygon 的 min_length 校验，模拟上游脏数据
    bad = _region()
    bad = bad.model_copy(update={"boundary": Polygon.model_construct(points=[(0.0, 0.0), (1.0, 0.0)])})
    out = _run([bad])
    assert out.scene_mesh.regions == []


def test_degenerate_polygon_skipped():
    """共线/零面积多边形不产出几何（但也不崩）。"""
    out = _run([_region(points=[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)], height=2.8)])
    assert out.scene_mesh.regions == []


def test_zero_height_region_has_floor_only():
    out = _run([_region(height=0.0)])
    geom = out.scene_mesh.regions[0]
    assert geom.floor is not None
    assert geom.ceiling is None
    assert geom.walls == []


# ── 多房间 ──

def test_multiple_regions_each_get_geometry():
    out = _run([
        _region(region_id="r1", height=2.8),
        _region(region_id="r2", points=[(5.0, 0.0), (7.0, 0.0), (7.0, 2.0), (5.0, 2.0)], height=2.6),
    ])
    assert [g.region_id for g in out.scene_mesh.regions] == ["r1", "r2"]
    r2 = out.scene_mesh.regions[1]
    assert all(v[1] == pytest.approx(2.6) for v in r2.ceiling.vertices)


def test_stage_contract_unchanged():
    assert MeshBuildStage.requires == ["understand"]
    assert MeshBuildStage.output_type is GeometryOutput
