#!/usr/bin/env python
"""urban（城市/室外）端到端验证脚本 —— 量数字，不假设。

用法:
    .venv\\Scripts\\python.exe scripts/verify_urban.py

做的事：
1. 用「小区」scene_vector（道路 + 建筑基底 + 绿地 + 广场 + 活动场地）跑
   understand → geometry；
2. 量出：区域数 / 面积 / elevation / 各 RegionGeometry 的 floor/ceiling/walls、
   顶点与面数、网格 y 区间、stage attrs；
3. 断言关键不变量（贴地只有地面、建筑有顶面到 30m、默认 15m 兜底、
   无共享墙池、契约类型正确），不一致直接退出码 1。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xasset.pipeline.context import PipelineInput
from xasset.pipeline.pipeline import Pipeline, PipelineConfig
from xasset.pipeline.registry import create_registry
from xasset.pipeline.stages.geometry.urban.mesh_build import (
    ROLE_BUILDING_FACE,
    ROLE_BUILDING_TOP,
    ROLE_GROUND,
)
from xasset.pipeline.stages.understand.urban.scene_understand import (
    UrbanUnderstandStage,
)
from xasset.pipeline.stages.geometry.urban.mesh_build import UrbanMeshBuildStage
from xasset.pipeline.stage import StageInputs

SCENE_VECTOR = {
    "rooms": [
        {"id": "road_main", "type": "road",
         "floor": [[0, 0], [60, 0], [60, 6], [0, 6]]},
        {"id": "building_a", "type": "building_footprint",
         "floor": [[10, 10], [30, 10], [30, 22], [10, 22]], "height": 30.0},
        {"id": "building_b", "type": "building_footprint",
         "floor": [[40, 10], [55, 10], [55, 20], [40, 20]]},
        {"id": "green_1", "type": "green_space",
         "floor": [[10, 30], [50, 30], [50, 50], [10, 50]]},
        {"id": "plaza_1", "type": "plaza",
         "floor": [[10, 60], [40, 60], [40, 72], [10, 72]]},
        {"id": "playground_1", "type": "playground",
         "floor": [[52, 30], [62, 30], [62, 40], [52, 40]]},
    ]
}


def main() -> int:
    inp = PipelineInput(
        input_type="vector", scene_type="urban", scene_vector=SCENE_VECTOR,
    )
    u = UrbanUnderstandStage(use_multimodal_brain=False).run(StageInputs(inp, {}))
    g = UrbanMeshBuildStage().run(StageInputs(inp, {"understand": u}))

    print("=== understand：区域数 / 面积 / elevation ===")
    print(f"count = {len(u.regions)}")
    for r in u.regions:
        print(
            f"{r.region_id:14s} {r.region_type:18s} area={r.area:7.1f} "
            f"elev=({r.elevation.low:5.1f}, {r.elevation.high})"
        )

    print()
    print("=== geometry：RegionGeometry ===")
    for x in g.scene_mesh.regions:
        fy = min(v[1] for v in x.floor.vertices)
        top = max(v[1] for v in x.ceiling.vertices) if x.ceiling else None
        print(
            f"{x.region_id:14s} floor={x.floor.role:5s} y={fy:5.1f} "
            f"ceiling={x.ceiling.role if x.ceiling else None} top={top} "
            f"walls={len(x.walls)} kind={x.walls[0].kind if x.walls else None}"
        )
    mesh = g.scene_mesh
    print()
    print(
        f"mesh: level_count={mesh.level_count} building_count={mesh.building_count} "
        f"level_height={mesh.level_height} walls_pool={len(mesh.walls)}"
    )
    print("attrs:", g.attrs)

    # ── 不变量断言 ──
    errors: list[str] = []
    if len(u.regions) != 6:
        errors.append(f"region 数 {len(u.regions)} != 6")

    by_id = {r.region_id: r for r in u.regions}
    for rid in ("road_main", "green_1", "plaza_1", "playground_1"):
        if by_id[rid].elevation.high != 0.0:
            errors.append(f"{rid} 贴地区域 high 应为 0，得到 {by_id[rid].elevation.high}")
    if by_id["building_a"].elevation.high != 30.0:
        errors.append(f"building_a high 应为 30，得到 {by_id['building_a'].elevation.high}")
    if by_id["building_b"].elevation.high is not None:
        errors.append("building_b 未给 height → high 应为 None")

    geoms = {x.region_id: x for x in g.scene_mesh.regions}
    for rid in ("road_main", "green_1", "plaza_1", "playground_1"):
        if geoms[rid].ceiling is not None or geoms[rid].walls:
            errors.append(f"{rid} 贴地区域不应有 ceiling/walls")
    for rid, top in (("building_a", 30.0), ("building_b", 15.0)):
        x = geoms[rid]
        if x.ceiling is None or x.ceiling.role != ROLE_BUILDING_TOP:
            errors.append(f"{rid} 应产出 building_top")
        elif max(v[1] for v in x.ceiling.vertices) != top:
            errors.append(f"{rid} 顶面应为 {top}")
        if len(x.walls) != 4:
            errors.append(f"{rid} 竖直面应为 4，得到 {len(x.walls)}")
        if x.walls and x.walls[0].kind != ROLE_BUILDING_FACE:
            errors.append(f"{rid} 竖直面 kind 应为 building_face")
    if mesh.walls:
        errors.append("urban 不应有共享墙池（SceneMesh.walls 应为空）")

    # registry 按 scene_type 分发（两个 stage 都能取到）
    reg = create_registry()
    if reg.get("understand", "urban").__class__ is not UrbanUnderstandStage:
        errors.append("registry understand/urban 分发不对")
    if reg.get("geometry", "urban").__class__ is not UrbanMeshBuildStage:
        errors.append("registry geometry/urban 分发不对")

    # Pipeline 跑一遍（understand → geometry）
    ctx = Pipeline(reg).run(inp, PipelineConfig(
        scene_type="urban", stages=["understand", "geometry"]))
    if ctx.status != "done":
        errors.append(f"Pipeline 状态 {ctx.status}（{ctx.error}）")

    print()
    if errors:
        print("FAILED:")
        for e in errors:
            print("  -", e)
        return 1
    print("OK: all urban invariants hold")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
