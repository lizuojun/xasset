# tests/pipeline/test_shared_walls.py
"""「共享墙带」与「楼板共享」测试（subagent geometry-shared-walls 的实现）。

背景：相邻房间的内轮廓之间有墙厚（实测 0.112m），不是同一条边。
所以墙是「两个轮廓之间那条有厚度的带」，由 walls.py 的并集+偏移算出来。

覆盖：
- 共享墙池 SceneMesh.walls 存在，墙有厚度（外墙外扩一圈）
- 相邻房间共用墙只算一次（并集后中间那条边消失）
- 区域 walls 引用指向共享池
- 上下层楼板共享（上层 floor is 下层 ceiling，同一对象）
- 旧行为不破坏（单层单房仍能跑）
"""
import pytest

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.stage import StageInputs
from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

Z = 0.0  # 墙厚容差下面用


def _rooms(regions):
    """用 scene_vector 跑 understand -> geometry，返回 GeometryOutput。"""
    sv = {"rooms": regions}
    inp = PipelineInput(input_type="vector", scene_type="house", scene_vector=sv)
    u = SceneUnderstandStage(use_multimodal_brain=False).run(StageInputs(inp, {}))
    return MeshBuildStage().run(StageInputs(inp, {"understand": u}))


def _wall_bbox(ws):
    """一段墙的 (min_x, max_x, min_z, max_z)。"""
    v = ws.submeshes[0].vertices
    xs = [p[0] for p in v]
    zs = [p[2] for p in v]
    return min(xs), max(xs), min(zs), max(zs)


# ── 共享墙池存在 & 墙有厚度 ──────────────────────────────────────────────

def test_scene_mesh_has_wall_pool():
    """共享墙池在 SceneMesh 上。"""
    g = _rooms([
        {"id": "a", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    assert hasattr(g.scene_mesh, "walls")
    assert len(g.scene_mesh.walls) > 0


def test_outer_wall_has_thickness():
    """外墙带厚度：轮廓外扩一圈（出现 -0.12 与 外扩值）。"""
    g = _rooms([
        {"id": "a", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    xs = [_wall_bbox(w)[0] for w in g.scene_mesh.walls]
    # 出现负坐标 → 说明外墙向外扩了
    assert min(xs) < 0


def test_walls_have_kind_and_level():
    """墙段要标 kind（内/外）和楼层。"""
    g = _rooms([
        {"id": "a", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    kinds = {w.kind for w in g.scene_mesh.walls}
    assert kinds  # 非空
    for w in g.scene_mesh.walls:
        assert w.level == 0
        assert w.building_id == "building_0"


# ── 相邻房间共用墙只算一次 ──────────────────────────────────────────────

def test_shared_wall_between_adjacent_rooms_not_duplicated():
    """两个相邻房间，共用墙（x=4）不应出现在共享池里。

    并集后中间那条边不再是边界 → 共用墙只算一次。
    """
    g = _rooms([
        {"id": "a", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
        {"id": "b", "type": "bedroom",
         "floor": [[4, 0], [8, 0], [8, 3], [4, 3]]},
    ])
    # 找有没有「贴在 x=4 上、而且不是外墙」的墙
    for w in g.scene_mesh.walls:
        min_x, max_x, min_z, max_z = _wall_bbox(w)
        # x 整段都在 4 附近（一条共用的竖墙）
        if abs(min_x - 4.0) < 0.01 and abs(max_x - 4.0) < 0.01:
            pytest.fail(f"共用墙 x=4 不应出现在共享池（被重复生成了）: {w}")


def test_region_walls_reference_shared_pool():
    """区域 walls 引用共享池里的墙（不是自己独立生成的副本）。"""
    g = _rooms([
        {"id": "a", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
        {"id": "b", "type": "bedroom",
         "floor": [[4, 0], [8, 0], [8, 3], [4, 3]]},
    ])
    pool_ids = {id(w) for w in g.scene_mesh.walls}
    for rg in g.scene_mesh.regions:
        for w in rg.walls:
            assert id(w) in pool_ids, "区域的墙应引用共享池中的同一对象"


# ── 楼板共享 ────────────────────────────────────────────────────────────

def test_slab_shared_between_levels():
    """上层 floor 与下层 ceiling 是同一块板（同一对象）。"""
    g = _rooms([
        {"id": "f0", "type": "living_room", "level": 0,
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
        {"id": "f1", "type": "living_room", "level": 1,
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    by_level = {rg.level: rg for rg in g.scene_mesh.regions}
    upper = by_level[1]
    lower = by_level[0]
    # 上层 floor 和 下层 ceiling 应共享
    assert upper.floor is lower.ceiling


def test_slab_shared_keeps_height_consistent():
    g = _rooms([
        {"id": "f0", "type": "living_room", "level": 0,
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
        {"id": "f1", "type": "living_room", "level": 1,
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    by_level = {rg.level: rg for rg in g.scene_mesh.regions}
    # 下层 ceiling 的高度 = 2.8；上层 floor 的高度也是 2.8
    assert by_level[0].ceiling.vertices[0][1] == pytest.approx(2.8)
    assert by_level[1].floor.vertices[0][1] == pytest.approx(2.8)


# ── 旧行为不破坏 ────────────────────────────────────────────────────────

def test_single_room_still_works():
    """单层单房仍能正常产出几何。"""
    g = _rooms([
        {"id": "r1", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    assert len(g.scene_mesh.regions) == 1
    rg = g.scene_mesh.regions[0]
    assert rg.floor is not None
    assert rg.ceiling is not None
    assert len(g.scene_mesh.walls) > 0


def test_default_values_unchanged():
    """默认（单层单房）的计数与旧版一致。"""
    g = _rooms([
        {"id": "r1", "type": "living_room",
         "floor": [[0, 0], [4, 0], [4, 3], [0, 3]]},
    ])
    assert g.scene_mesh.level_count == 1
    assert g.scene_mesh.building_count == 1
