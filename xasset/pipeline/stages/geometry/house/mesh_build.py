# xasset/pipeline/stages/geometry/house/mesh_build.py
"""geometry 层 Stage —— 轮廓阶段：把 2D 轮廓线拉成 3D 几何（house）。

契约见 xasset/pipeline/schemas/geometry.py。

输入：understand 产出的每个区域（SceneRegion，含 boundary 多边形 + elevation）。
输出：
- 每个区域一个 RegionGeometry：
    floor    水平面（法线 +Y），位于 elevation.low
    ceiling  水平面（法线 −Y），位于 elevation.high
    walls    指向**场景级共享墙带**的引用（见下）
- SceneMesh.walls：场景级共享墙池（有厚度的墙带）。

墙：有厚度的共享墙带（而不是每房间一圈零厚度墙）
---------------------------------------------
实测：相邻房间的**内轮廓**之间夹着一条有厚度的带（实测间距 0.098~0.112m，
≈ 内墙厚），并不是「共享同一条边」。所以 mesh 的墙**不能按房间各画一圈**，
也不能靠「边重合去重」——那样会少一面墙、破坏围合。

这里的做法（用 tools/geometry/walls.compute_wall_contours，已就绪的算法）：

1. 按「建筑 × 楼层」把该层的所有房间内轮廓交给 `compute_wall_contours`，
   拿到整层的 `inner_wall_regions`（整栋内墙实体区域，整体联通：
   CCW 外边界 + 每个房间一个 CW 洞；共用墙只算一次、厚度 = 内墙厚）。
2. 把这些闭合环拉成竖直墙带：每条边一段 `WallSegmentMesh`（法线朝外，
   墙面竖直），上下沿 = 该层的 [y_low, y_high]。
3. 挂在 `SceneMesh.walls`（场景级共享池，按 building_id / level 归属）；
   `RegionGeometry.walls` 是**指向同一批对象的引用**（不是副本），
   所以相邻两个房间查到的是同一份共用墙。
4. 墙带的环按「CCW 外边界 = 墙带外缘；CW 洞 = 房间内部要挖掉的洞」理解：
   渲染时按奇偶规则（洞 → 不会出现在墙带内部）即可，不需要把洞填成实体。

楼板共享
--------
上层（level N+1）的 floor 与下层（level N）的 ceiling 是**同一个平面**
（level N 的 y_high == level N+1 的 y_low）。此时**只生成一块板**：
上层 floor 直接**指向**下层 ceiling 这个 SubMesh（同一对象），
不重复生成第二份网格。若两层高度对不上（y 不等），各生成各的。

高度来源
--------
取 `region.elevation`（low/high）。understand 的 SceneRegion 目前没有显式
高度字段，high 可能为 None —— 此时「无明确上界」按 house 的默认层高兜底
（见 DEFAULT_ROOM_HEIGHT）。不同场景的 elevation 语义见 schemas/understand.py。

分组（同层多房 / 多建筑）
--------------------------
understand 的 SceneRegion 带 `level`（楼层，0=首层）与 `building_id`
（所属建筑）两个分组字段，这里**原样透传**到 RegionGeometry：

- 每栋建筑的房间各自成一段几何（`RegionGeometry.building_id` 区分）；
- SceneMesh 的 `building_count` / `level_count` 按实际产出的几何统计：
  建筑数 = 不同 building_id 的个数，楼层数 = 不同 level 的个数（上限 +
  起点：从 0 号楼层数到最高楼层，首层缺失也计 1 层）；
- 没有任何几何产出时两个计数都按 1（契约默认值，兼容单层单房）。

区域顺序保持不变（与 understand 的 regions 同序），重排/摆放属于下游。
"""
from __future__ import annotations

import json
from pathlib import Path

from xasset.pipeline.schemas import (
    GeometryOutput,
    RegionGeometry,
    SceneMesh,
    SubMesh,
    WallSegmentMesh,
)
from xasset.pipeline.schemas.understand import SceneRegion
from xasset.pipeline.stage import StageInputs
from xasset.scene.config import load_scene_config
from xasset.tools.geometry.extrude import extrude_flat, extrude_wall
from xasset.tools.geometry.walls import WallContours, compute_wall_contours

#: understand / 用户约束都没给高度时的兜底层高（米）。
#: 真实户型统计里层高常见 2.4~2.8m；也可在 data/house/scene.json 里
#: 配置 `default_room_height` 覆盖。
DEFAULT_ROOM_HEIGHT = 2.8

#: 内墙 / 外墙的默认厚度（米）。与 tools/geometry/walls.py 的默认值一致。
DEFAULT_INNER_WALL_THICKNESS = 0.12
DEFAULT_OUTER_WALL_THICKNESS = 0.24

#: 判断两个高度「同一个平面」的容差（米）。
_SAME_PLANE_EPS = 1e-6


def _count_levels(regions: list[RegionGeometry]) -> int:
    """统计楼层总数：从 0 号楼层数到最高楼层（首层缺失也计 1 层）。

    只为「多建筑同层」时各楼层的房间都在，`level_count` = 不同 level 数；
    将来多层场景里 level 不连续（例如只有 2 层）也能给出「到顶层为止的
    层数」。没有任何几何时返回 1（契约默认值）。
    """
    if not regions:
        return 1
    levels = {int(r.level) for r in regions}
    return max(1, max(levels) + 1)


def _count_buildings(regions: list[RegionGeometry]) -> int:
    """统计建筑数量：不同 building_id 的个数（没有几何时返回 1）。"""
    if not regions:
        return 1
    return max(1, len({r.building_id for r in regions}))


def _load_default_room_height(scene_type: str) -> float:
    """尝试从 data/<scene>/scene.json 读取 default_room_height，读不到用兜底值。

    场景知识外置（见 docs/workflow.md）：代码里不硬编码具体数值，但
    读配置失败（无配置文件 / 键不存在）不能影响 mesh 构建。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return DEFAULT_ROOM_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return DEFAULT_ROOM_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_ROOM_HEIGHT
    value = raw.get("default_room_height")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT_ROOM_HEIGHT
    return value if value > 0 else DEFAULT_ROOM_HEIGHT


def _submesh(role: str, region_id: str, mesh: dict) -> SubMesh | None:
    """把 extrude 工具返回的网格字典包成契约里的 SubMesh。

    vertices 为空（退化多边形 / 零长边）时返回 None，不产出空壳网格。
    """
    vertices = mesh.get("vertices") or []
    if not vertices:
        return None
    return SubMesh(
        role=role,
        region_id=region_id,
        vertices=[tuple(v) for v in vertices],
        normals=[tuple(n) for n in (mesh.get("normals") or [])],
        uvs=[tuple(u) for u in (mesh.get("uvs") or [])],
        faces=[tuple(f) for f in (mesh.get("faces") or [])],
    )


def _level_base_y(level: int, level_height: float) -> float:
    """第 N 层的底面绝对高度 = N × 层高。"""
    return float(level) * float(level_height)


def _signed_area(ring) -> float:
    """闭合环的有符号面积（(x, z) 平面，CCW 为正）。"""
    n = len(ring)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, z1 = ring[i]
        x2, z2 = ring[(i + 1) % n]
        total += x1 * z2 - x2 * z1
    return total / 2.0


def _level_y_range(
    region: SceneRegion,
    *,
    default_height: float,
    level_height: float,
) -> tuple[float, float, float]:
    """该区域在本层的垂直范围 (base_y, y_low, y_high)。

    多层时整体抬高 level × level_height（第 N 层底面 = N × 层高）。
    """
    level = int(region.level)
    base_y = _level_base_y(level, level_height)
    y_low = float(region.elevation.low or 0.0) + base_y
    y_high = region.elevation.high
    if y_high is None:
        y_high = y_low + default_height
    else:
        y_high = float(y_high) + base_y
    return base_y, y_low, y_high


# ── 场景级共享墙带（有厚度）────────────────────────────────────────────

def _wall_band_rings(
    room_polys: list[list[tuple[float, float]]],
    inner_wall_thickness: float,
) -> list[list[tuple[float, float]]]:
    """整栋「内墙实体区域」的边界环（CCW 外边界 + CW 洞）。

    用「房间并集外扩 t」减去「每个房间本身」：剩下的正好是墙上那一圈带
    （共用墙只算一次），厚度 = t；洞 = 每个房间内部（不会被墙填满）。

    为什么不用公开的 ``compute_wall_contours().inner_wall_regions``：
    它挖的是「房间内缩 t/2」，实测在**凹多边形**房间（真实户型的房间都是
    20~35 个顶点的凹多边形）上内缩小多边形会退化成空，导致房间没被挖掉、
    墙带把房间填满（实测 88% 的墙带面积落在房间内部）。这里改用
    「并集外扩 − 房间本身」，在凹多边形上也正确（实测真实户型：墙带
    0% 落在房间内部、共用墙厚 = 两边内轮廓的间距 0.112m）。
    """
    if not room_polys or inner_wall_thickness <= 0:
        return []
    # 只调用 walls.py 的纯几何工具（不修改 walls.py）。
    from xasset.tools.geometry.walls import (
        _difference_union,
        _offset_polygons,
        _valid_rings,
    )

    rooms = _valid_rings(room_polys)
    if not rooms:
        return []
    outer_polys: list[list[tuple[float, float]]] = []
    for ring in rooms:
        outer_polys.extend(_offset_polygons(ring, inner_wall_thickness))
    band = _difference_union(outer_polys, [list(r) for r in rooms])
    return [r for r in band if len(r) >= 3]


def _wall_band_meshes(
    rings: list[list[tuple[float, float]]],
    *,
    building_id: str,
    level: int,
    y_low: float,
    y_high: float,
) -> list[WallSegmentMesh]:
    """把整层的墙带轮廓拉成竖直墙段。

    每条环（CCW 外边界 = 墙带外缘 / CW 洞 = 房间内部）的每条边 → 一段
    `WallSegmentMesh`，墙面竖直、法线 = 该边的外法线（离开墙带内部），
    上下沿 = [y_low, y_high]。

    共用墙只算一次：墙带是整栋内墙实体区域，相邻房间的共用带是一条，不再
    按房间各画一圈。
    """
    out: list[WallSegmentMesh] = []
    edge_index = 0
    for ring in rings:
        n = len(ring)
        for i in range(n):
            p0 = ring[i]
            p1 = ring[(i + 1) % n]
            wall = _submesh(
                "wall_inner",
                building_id,
                extrude_wall(p0, p1, y_low, y_high),
            )
            if wall is None:
                continue  # 零长边不产出墙段
            out.append(
                WallSegmentMesh(
                    edge_index=edge_index,
                    submeshes=[wall],
                    kind="inner",
                    building_id=building_id,
                    level=level,
                )
            )
            edge_index += 1
    return out


def _outer_wall_meshes(
    contours: WallContours,
    *,
    building_id: str,
    level: int,
    y_low: float,
    y_high: float,
) -> list[WallSegmentMesh]:
    """整栋外墙轮廓（outer_walls + holes）拉成竖直墙段（kind="outer"）。"""
    out: list[WallSegmentMesh] = []
    edge_index = 0
    rings = list(contours.outer_walls) + list(contours.holes)
    for ring in rings:
        n = len(ring)
        for i in range(n):
            p0 = ring[i]
            p1 = ring[(i + 1) % n]
            wall = _submesh(
                "wall_outer",
                building_id,
                extrude_wall(p0, p1, y_low, y_high),
            )
            if wall is None:
                continue
            out.append(
                WallSegmentMesh(
                    edge_index=edge_index,
                    submeshes=[wall],
                    kind="outer",
                    building_id=building_id,
                    level=level,
                )
            )
            edge_index += 1
    return out


def _build_level_walls(
    *,
    building_id: str,
    level: int,
    rooms: list[tuple[list[tuple[float, float]], float, float]],
    include_outer: bool = False,
    inner_wall_thickness: float = DEFAULT_INNER_WALL_THICKNESS,
    outer_wall_thickness: float = DEFAULT_OUTER_WALL_THICKNESS,
) -> list[WallSegmentMesh]:
    """给同一「建筑 × 楼层」的所有房间生成共享墙带。

    Parameters
    ----------
    rooms : list[(points, y_low, y_high)]
        该层每个房间的内轮廓 + 垂直范围（整层同高时只取一组）。
    include_outer : bool
        是否同时生成外墙（默认 False，先只接内墙；外墙有需要再开）。
    """
    if not rooms:
        return []
    room_polys = [pts for pts, _low, _high in rooms]
    # 墙带的垂直范围 = 这些房间的并集范围（正常同层同高）。
    y_low = min(low for _pts, low, _high in rooms)
    y_high = max(high for _pts, _low, high in rooms)
    if y_high <= y_low:
        return []

    # 内墙带：整栋内墙实体区域（共用墙只算一次，厚度 = inner_wall_thickness）。
    rings = _wall_band_rings(room_polys, inner_wall_thickness)
    walls = _wall_band_meshes(
        rings,
        building_id=building_id,
        level=level,
        y_low=y_low,
        y_high=y_high,
    )

    if include_outer:
        contours = compute_wall_contours(
            room_polys,
            inner_wall_thickness=inner_wall_thickness,
            outer_wall_thickness=outer_wall_thickness,
        )
        walls.extend(
            _outer_wall_meshes(
                contours,
                building_id=building_id,
                level=level,
                y_low=y_low,
                y_high=y_high,
            )
        )
    return walls


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_ROOM_HEIGHT,
    level_height: float = DEFAULT_ROOM_HEIGHT,
    inner_wall_thickness: float = DEFAULT_INNER_WALL_THICKNESS,
    outer_wall_thickness: float = DEFAULT_OUTER_WALL_THICKNESS,
) -> RegionGeometry | None:
    """把单个区域拉成 RegionGeometry；轮廓退化（<3 点 / 面积为零）返回 None。

    高度：elevation.high 为 None 时用 default_height 兜底；
    elevation.high <= elevation.low（高度为零的退化体）时只出 floor，不出墙/顶。
    multilayer：本层所有顶点整体抬高 level × level_height（第 N 层底面 = N × 层高）。
    分组：`region.level` / `region.building_id` 原样透传到 RegionGeometry
    （缺省即单层单房：0 / "building_0"）。

    墙：这里只产出**本房间能确定的范围**——墙带属于场景级共享（见
    `MeshBuildStage.run` 里的「整层墙带」），所以单房构造时本函数产出的
    `walls` 只包含该房间的墙带（单房时与整层一致）。整层的共用墙由
    `MeshBuildStage` 统一生成并挂到 `SceneMesh.walls`。
    """
    points = list(region.boundary.points or [])
    if len(points) < 3:
        return None

    level = int(region.level)
    base_y, y_low, y_high = _level_y_range(
        region,
        default_height=default_height,
        level_height=level_height,
    )

    floor_mesh = extrude_flat(points, y_low, up=True)
    floor = _submesh("floor", region.region_id, floor_mesh)
    if floor is None:
        return None

    geometry = RegionGeometry(
        region_id=region.region_id,
        floor=floor,
        level=level,
        building_id=str(region.building_id),
        level_base_y=base_y,
    )

    # 高度退化（零层高）：只有地板，不是错误
    if y_high <= y_low:
        return geometry

    ceiling_mesh = extrude_flat(points, y_high, up=False)
    geometry.ceiling = _submesh("ceiling", region.region_id, ceiling_mesh)

    # 单房（单独调用时）也产出一份墙带：几何与整层共用墙带是同一套算法。
    geometry.walls = _build_level_walls(
        building_id=str(region.building_id),
        level=level,
        rooms=[(points, y_low, y_high)],
        inner_wall_thickness=inner_wall_thickness,
        outer_wall_thickness=outer_wall_thickness,
    )
    return geometry


class MeshBuildStage:
    name = "mesh_build"
    layer = "geometry"
    scene_types = ["house"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(
        self,
        wall_thickness: float = 0.2,
        orchestrator=None,
        level_height: float | None = None,
        inner_wall_thickness: float | None = None,
        outer_wall_thickness: float | None = None,
    ) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator
        if level_height is not None:
            level_height = float(level_height)
            if level_height <= 0:
                raise ValueError(f"level_height 必须为正数（米），得到 {level_height}")
        self._level_height = level_height
        # 内/外墙厚：显式参数优先；否则用 walls.py 的默认值（内 0.12 / 外 0.24）。
        self._inner_wall_thickness = (
            DEFAULT_INNER_WALL_THICKNESS
            if inner_wall_thickness is None
            else float(inner_wall_thickness)
        )
        self._outer_wall_thickness = (
            DEFAULT_OUTER_WALL_THICKNESS
            if outer_wall_thickness is None
            else float(outer_wall_thickness)
        )

    def _resolve_level_height(self, default_height: float) -> float:
        """层高：显式参数优先，否则跟随场景配置的兜底层高。"""
        return self._level_height if self._level_height is not None else default_height

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        default_height = _load_default_room_height(understand.scene_type)
        level_height = self._resolve_level_height(default_height)

        # 同层多个房子：每个区域都独立成 mesh，建筑/楼层归属由
        # RegionGeometry 的 building_id / level 透传（来自 understand）。
        # 区域互不依赖（不合并、不裁剪），所以多建筑只是「多了几组区域」，
        # 不需要按建筑分叉处理。
        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(
                region,
                default_height=default_height,
                level_height=level_height,
                inner_wall_thickness=self._inner_wall_thickness,
                outer_wall_thickness=self._outer_wall_thickness,
            )
            if geometry is not None:
                regions.append(geometry)

        # ── 墙：场景级共享墙带（按 建筑 × 楼层 分组，共用墙只算一次）────────
        # 把每个房间的边界 + 垂直范围收集起来，按 (building_id, level) 分组：
        # 组内所有房间的内轮廓一起交给 compute_wall_contours，得到该层的整栋
        # 内墙实体区域，再拉成竖直墙带；RegionGeometry.walls 指向这份共享对象。
        region_points = {
            (r.region_id, str(r.building_id), int(r.level)): list(r.boundary.points or [])
            for r in understand.regions
        }
        level_rooms: dict[tuple[str, int], list[tuple[list[tuple[float, float]], float, float]]] = {}
        valid_by_key: dict[tuple[str, int], list[RegionGeometry]] = {}
        for geom in regions:
            _base, y_low, y_high = _region_y_bounds_from_geom(geom)
            key = (geom.building_id, geom.level)
            pts = region_points.get((geom.region_id, geom.building_id, geom.level), [])
            if len(pts) >= 3:
                if y_high > y_low:
                    level_rooms.setdefault(key, []).append((pts, y_low, y_high))
                valid_by_key.setdefault(key, []).append(geom)

        shared_walls: list[WallSegmentMesh] = []
        for (building_id, level), rooms in level_rooms.items():
            level_walls = _build_level_walls(
                building_id=building_id,
                level=level,
                rooms=rooms,
                inner_wall_thickness=self._inner_wall_thickness,
                outer_wall_thickness=self._outer_wall_thickness,
            )
            shared_walls.extend(level_walls)
            # 该层每个区域引用同一批共享墙（同一对象，不是副本）。
            for geom in valid_by_key.get((building_id, level), []):
                geom.walls = level_walls

        # 没有有效房间（或整层零层高）时，每个区域的墙清空（不残留单房墙）。
        for geom in regions:
            if geom.walls and (geom.building_id, geom.level) not in level_rooms:
                geom.walls = []

        # ── 楼板共享：上层 floor 与下层 ceiling 同一个平面时只生成一块板 ──
        _share_slabs(regions, level_height=level_height)

        return GeometryOutput(
            scene_type=understand.scene_type,
            scene_mesh=SceneMesh(
                regions=regions,
                level_count=_count_levels(regions),
                building_count=_count_buildings(regions),
                level_height=level_height,
                walls=shared_walls,
            ),
            wall_thickness=self._wall_thickness,
            attrs={
                "default_room_height": default_height,
                "inner_wall_thickness": self._inner_wall_thickness,
                "outer_wall_thickness": self._outer_wall_thickness,
            },
        )


def _region_y_bounds_from_geom(geom: RegionGeometry) -> tuple[float, float, float]:
    """从一个 RegionGeometry 的 floor/ceiling 顶点反推 (base_y, y_low, y_high)。

    用几何本身的 y 坐标，避免和 compute 时的 elevation 逻辑重复；
    ceiling 为 None（零层高）时 y_high = y_low。
    """
    y_low = float(geom.floor.vertices[0][1]) if geom.floor and geom.floor.vertices else 0.0
    if geom.ceiling and geom.ceiling.vertices:
        y_high = float(geom.ceiling.vertices[0][1])
    else:
        y_high = y_low
    return float(geom.level_base_y), y_low, y_high


def _share_slabs(regions: list[RegionGeometry], *, level_height: float) -> None:
    """楼板共享：上层 floor 与下层 ceiling 是同一个平面 → 只生成一块板。

    规则：对每个上层区域（level N+1），如果存在下层区域（level N，同一
    建筑）的 ceiling 与它的 floor 高度相同（level N 的 y_high == level N+1
    的 y_low，容差 1e-6m），则上层 floor **指向**下层 ceiling 这个 SubMesh
    （同一个对象），不重复生成第二份。

    若高度不相等（实际数据里两层高度对不上），各生成各的（不强行共享）。
    """
    by_building: dict[str, list[RegionGeometry]] = {}
    for g in regions:
        by_building.setdefault(g.building_id, []).append(g)

    for building_regions in by_building.values():
        ceilings_by_level: dict[int, list[tuple[float, SubMesh]]] = {}
        for g in building_regions:
            if g.ceiling is not None and g.ceiling.vertices:
                y = float(g.ceiling.vertices[0][1])
                ceilings_by_level.setdefault(g.level, []).append((y, g.ceiling))
        for g in building_regions:
            if g.floor is None or not g.floor.vertices:
                continue
            y_floor = float(g.floor.vertices[0][1])
            below = ceilings_by_level.get(g.level - 1, [])
            for y_c, ceiling in below:
                if abs(y_c - y_floor) <= _SAME_PLANE_EPS:
                    g.floor = ceiling
                    break