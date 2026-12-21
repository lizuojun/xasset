# xasset/pipeline/stages/geometry/rural/mesh_build.py
"""geometry 层 Stage（rural）—— 把乡村地块轮廓拉成 3D 几何。

契约见 `xasset/pipeline/schemas/geometry.py`。**与 house 共用同一套契约**：
rural 只是 region_type 的 elevation 语义与网格 role 不同，字段完全一样。

## rural 与 house 的差异（量过的）

| | house | rural |
|---|-------|-------|
| elevation | 层高：high 缺省 → 默认 2.8 | **地形起伏 + 建筑高度**：low = 地面高程，high 缺省 → 用 data/rural/scene.json 的 default_room_height（4.0）兜底 |
| 轮廓 | 房间（闭合，墙是硬边） | 地块（**可能不封闭**）；固定边 = 地界 / 水渠，不做 house 的共享墙带 |
| 墙体 | 有厚度的共享墙带（并集+偏移） | **不生成墙带**：每个体块每条边一段 ``region_face`` 竖直面；贴地区域没有竖直面 |
| 网格 role | floor / ceiling / wall_inner / wall_outer | ground（地面）/ building_top（顶）/ region_face（竖直面） |

**elevation 语义由场景配置决定，不写死在本文件**：`data/rural/scene.json`
的 ``ground_region_types`` 未配置时一律按「立体体块」处理（与 house 同）；
配置了的区域类型只有地面、不拉高度。

## 两种网格形态

1. **贴地区域**（`SceneConfig.is_ground_region_type` 为真，或 elevation.high <= low）：
   只产出 `floor`（role=``ground``，法线 +Y），**没有 ceiling、没有墙**。
   - ``floor`` 放在 elevation.low（地形地面高度）。
   - 田块 / 道路只是平面范围，不围合、不出侧面。
2. **立体区域**（如 farmhouse / barn / village_block）：
   - `floor`（role=``ground``）在 low；
   - `ceiling`（role=``building_top``）在 high（缺省用 ``default_room_height``）；
   - `walls`：每条轮廓边一段竖直面（role=``region_face``），用 ``extrude_wall``
     拉出；**不生成 house 的共享墙带**（乡村里地块之间没有「内墙」概念）。
     对多体块（``attrs["rings"]``）逐环生成：``edge_index`` 连续编号，
     ``submeshes[0].region_id`` 仍是 region_id。

> 说明：契约把「沿轮廓某条边的网格」用 `WallSegmentMesh` 表达（见
> geometry.py 的 WallSegmentMesh docstring：「室内=墙段，城市=路缘」）。
> 所以每个竖直面就是一个 `WallSegmentMesh`（kind=``region_face``）。

## elevation 兜底（rural 专用）

- 贴地区域：``elevation.high`` 为 None 时按 **low** 处理（只有地面）；
- 立体区域：``elevation.high`` 为 None 时用场景配置的
  ``default_room_height``（data/rural/scene.json = 4.0）兜底；
- 多层：整体抬高 level × level_height（与 house 相同语义；rural 的 level
  通常都是 0）。

## 多体块

understand 把多块分离地块放进 ``SceneRegion.attrs["rings"]``（契约不新增
字段）。本 Stage 逐环拉 mesh：``floor`` 由所有环的地面拼成（互不相连），
``ceiling`` 同理，竖直面逐环逐边。

## 分组

与 house 一致：`region.level` / `region.building_id` 原样透传到
`RegionGeometry`；`SceneMesh.building_count` / `level_count` 按实际产出统计；
区域顺序与 understand 同序。

## 复用

- `xasset.tools.geometry.extrude` 的 `extrude_flat` / `extrude_wall`（与
  house / urban 同源）；
- 不 import house / urban 的 Stage 实现类（契约 1.1 节：Stage 之间不互相
  import 实现）；共享的小工具（`_submesh` / `_load_default_room_height` /
  `_count_levels` / `_count_buildings`）在本文件里各有一份等价实现
  （与 urban mesh_build 同一做法：代码量小、避免跨场景耦合）。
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
from xasset.scene.config import SceneConfig, load_scene_config
from xasset.tools.geometry.extrude import extrude_flat, extrude_wall

#: 兜底高度（米）；`data/rural/scene.json` 读不到时用。
DEFAULT_RURAL_HEIGHT = 4.0


def _count_levels(regions: list[RegionGeometry]) -> int:
    """统计楼层总数：从 0 号楼层数到最高楼层（没有几何时返回 1）。"""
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
    """从 data/<scene>/scene.json 读取 default_room_height（读不到用兜底）。

    读配置失败（无配置文件 / 键不存在 / 非正数）不能影响 mesh 构建。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return DEFAULT_RURAL_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return DEFAULT_RURAL_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_RURAL_HEIGHT
    try:
        value = float(raw.get("default_room_height"))
    except (TypeError, ValueError):
        return DEFAULT_RURAL_HEIGHT
    return value if value > 0 else DEFAULT_RURAL_HEIGHT


def _submesh(role: str, region_id: str, mesh: dict) -> SubMesh | None:
    """把 extrude 工具返回的网格字典包成契约里的 SubMesh；空网格返回 None。"""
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


def _region_rings(region: SceneRegion) -> list[list[tuple[float, float]]]:
    """该 region 的全部环（多体块 → attrs["rings"]；否则 = boundary 单环）。"""
    raw = region.attrs.get("rings") if isinstance(region.attrs, dict) else None
    rings: list[list[tuple[float, float]]] = []
    if isinstance(raw, (list, tuple)):
        for ring in raw:
            if not isinstance(ring, (list, tuple)) or len(ring) < 3:
                continue
            try:
                pts = [(float(p[0]), float(p[1])) for p in ring]
            except (TypeError, IndexError, ValueError):
                continue
            if len(set(pts)) >= 3:
                rings.append(pts)
    if rings:
        return rings
    pts = [(float(p[0]), float(p[1])) for p in (region.boundary.points or [])]
    return [pts] if len(set(pts)) >= 3 else []


def _region_y_range(
    region: SceneRegion,
    *,
    default_height: float,
    level_height: float,
    scene_config: SceneConfig,
) -> tuple[float, float, float, bool]:
    """该区域的垂直范围 (base_y, y_low, y_high, is_ground)。

    rural 语义与 house 的差异：
    - 贴地区域（scene_config.is_ground_region_type）：
      elevation.high 为 None → 按 low（只有地面，没有高度）；
    - 立体区域（如 farmhouse / barn）：
      elevation.high 为 None → low + default_height 兜底；
    - 多层：整体抬高 level × level_height（与 house 相同）。
    """
    level = int(region.level)
    base_y = float(level) * float(level_height)
    y_low = float(region.elevation.low or 0.0) + base_y
    is_ground = scene_config.is_ground_region_type(region.region_type)

    high = region.elevation.high
    if high is None:
        y_high = y_low if is_ground else y_low + float(default_height)
    else:
        y_high = float(high) + base_y
    return base_y, y_low, y_high, is_ground


def build_region_geometry(
    region: SceneRegion,
    *,
    default_height: float = DEFAULT_RURAL_HEIGHT,
    level_height: float = DEFAULT_RURAL_HEIGHT,
    scene_config: SceneConfig | None = None,
) -> RegionGeometry | None:
    """把单个乡村区域拉成 RegionGeometry；轮廓退化返回 None。

    - 贴地区域 / 零高度：只出 floor（role=``ground``），不出墙/顶；
    - 立体区域：floor + ceiling（``building_top``）+ 每条轮廓边一个竖直面
      （``WallSegmentMesh``，kind=``region_face``，贴上下沿 [y_low, y_high]）；
    - 多体块（attrs["rings"] 多个环）：floor / ceiling 由各环的地面拼成
      （互不相连，顶点索引各自的子网格内自洽），竖直面逐环逐边；
    - 分组：`region.level` / `region.building_id` 原样透传。
    """
    rings = _region_rings(region)
    if not rings:
        return None

    cfg = scene_config or SceneConfig(scene="rural")
    level = int(region.level)
    base_y, y_low, y_high, is_ground = _region_y_range(
        region,
        default_height=default_height,
        level_height=level_height,
        scene_config=cfg,
    )

    # 地面：逐环 extrude_flat(up=True)，拼成一块 SubMesh（顶点在各自子网格内自洽，
    # 用拼接后的偏移量统一 indices）。
    floor = _merge_flat(rings, y_low, up=True, role="ground", region_id=region.region_id)
    if floor is None:
        return None

    geometry = RegionGeometry(
        region_id=region.region_id,
        floor=floor,
        level=level,
        building_id=str(region.building_id),
        level_base_y=base_y,
    )

    # 贴地（地块 / 道路 / 水面）或零高度：只有地面，没有墙/顶。
    if is_ground or y_high <= y_low:
        return geometry

    ceiling = _merge_flat(rings, y_high, up=False, role="building_top", region_id=region.region_id)
    geometry.ceiling = ceiling

    # 体块的每个竖直面：逐环每条边一段，法线=平面外法线（离开轮廓内部）。
    walls: list[WallSegmentMesh] = []
    edge_index = 0
    for ring in rings:
        n = len(ring)
        for i in range(n):
            p0 = ring[i]
            p1 = ring[(i + 1) % n]
            face = _submesh(
                "region_face",
                region.region_id,
                extrude_wall(p0, p1, y_low, y_high),
            )
            if face is None:
                continue  # 零长边不产出
            walls.append(WallSegmentMesh(
                edge_index=edge_index,
                submeshes=[face],
                kind="region_face",
                building_id=str(region.building_id),
                level=level,
            ))
            edge_index += 1
    geometry.walls = walls
    return geometry


def _merge_flat(
    rings: list[list[tuple[float, float]]],
    y: float,
    *,
    up: bool,
    role: str,
    region_id: str,
) -> SubMesh | None:
    """把多个环在高度 y 处的地面/顶面拼成一个 SubMesh；全部退化时返回 None。

    每个环单独 extrude_flat（顺序 = 输入环顺序），再把顶点/法线/uv 顺次拼接、
    faces 加上顶点偏移。环之间允许重叠 / 分离（面积合计仍是 area 的含义）。
    """
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for ring in rings:
        part = extrude_flat(ring, y, up=up)
        part_vertices = part.get("vertices") or []
        if not part_vertices:
            continue
        offset = len(vertices)
        vertices.extend(tuple(v) for v in part_vertices)
        normals.extend(tuple(n) for n in (part.get("normals") or []))
        uvs.extend(tuple(u) for u in (part.get("uvs") or []))
        for f in (part.get("faces") or []):
            faces.append((int(f[0]) + offset, int(f[1]) + offset, int(f[2]) + offset))
    if not vertices:
        return None
    return SubMesh(
        role=role,
        region_id=region_id,
        vertices=vertices,
        normals=normals,
        uvs=uvs,
        faces=faces,
    )


class RuralMeshBuildStage:
    """geometry 层 Stage（rural）—— 轮廓 → 3D 地块/体块。"""

    name = "mesh_build_rural"
    layer = "geometry"
    scene_types = ["rural"]
    requires = ["understand"]
    output_type = GeometryOutput

    def __init__(
        self,
        wall_thickness: float = 0.2,
        orchestrator=None,
        level_height: float | None = None,
        scene_config: SceneConfig | None = None,
    ) -> None:
        self._wall_thickness = wall_thickness
        self._orchestrator = orchestrator
        if level_height is not None:
            level_height = float(level_height)
            if level_height <= 0:
                raise ValueError(f"level_height 必须为正数（米），得到 {level_height}")
        self._level_height = level_height
        self._scene_config = scene_config

    def _resolve_scene_config(self, scene_type: str) -> SceneConfig:
        if self._scene_config is not None:
            return self._scene_config
        try:
            return load_scene_config(scene_type)
        except FileNotFoundError:
            return SceneConfig(scene=scene_type)

    def run(self, inputs: StageInputs) -> GeometryOutput:
        understand = inputs.understand
        scene_config = self._resolve_scene_config(understand.scene_type)
        default_height = _load_default_room_height(understand.scene_type)
        level_height = (
            self._level_height
            if self._level_height is not None
            else default_height
        )

        regions: list[RegionGeometry] = []
        for region in understand.regions:
            geometry = build_region_geometry(
                region,
                default_height=default_height,
                level_height=level_height,
                scene_config=scene_config,
            )
            if geometry is not None:
                regions.append(geometry)

        return GeometryOutput(
            scene_type=understand.scene_type,
            scene_mesh=SceneMesh(
                regions=regions,
                level_count=_count_levels(regions),
                building_count=_count_buildings(regions),
                level_height=level_height,
                walls=[],   # rural 没有房间级共享墙带；竖直面挂在 RegionGeometry.walls
            ),
            wall_thickness=self._wall_thickness,
            attrs={
                "default_room_height": default_height,
                "ground_region_types": sorted(scene_config.ground_region_types),
            },
        )


__all__ = ["RuralMeshBuildStage", "build_region_geometry"]
