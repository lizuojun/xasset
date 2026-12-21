# xasset/tools/geometry/extrude.py
"""2D 轮廓 → 3D 网格 —— geometry 阶段的底层拉伸算法。

纯几何、完全确定性、**零外部依赖**（不引入 numpy / shapely / trimesh）。

统一抽象（见 xasset/pipeline/schemas/geometry.py）
---------------------------------------------------
一切场景都是「平面轮廓 + 垂直范围 → 三角网格」。本模块只做这件事：

    轮廓（XZ 平面上的闭合多边形，米制）+ 垂直范围 [y0, y1]
      ├── 顶面 / 底面 → 耳切三角剖分（复用 mesh.ear_cut_triangulation）
      └── 每条轮廓边 → 一面竖直墙（两个三角形）

坐标系
------
- 平面坐标：`(x, z)`，与 understand 阶段的多边形一致；
- 三维坐标：`(x, y, z)`，**y 向上**；
- 水平面（楼板/顶板）把 `(x, z)` 提升到高度 y：`(x, y, z)`；
- 绕向：在 (x, z) 平面上，**CCW 多边形的内侧在「右」**（因为平面几何的
  「左法向」(−uz, ux) 在 Y 向上的 3D 里正好相反）—— 所以朝上的面要按
  CCW 顺序铺三角形，朝下的面要按 CW 顺序铺。本模块的朝向统一由构造保证，
  `face_normal` 只是兜底自检。

法线约定
--------
- **同一 SubMesh 内法线恒定**：水平面是 (0,±1,0)；墙面是所在边在平面上的
  单位外法线 (nx, 0, nz)（平墙、竖直墙，法线与 y 无关）。
- 「外」的定义：**离开轮廓内部**。所以
    - 朝上的面（floor 类）法线 (0, +1, 0)；
    - 朝下的面（ceiling 类）法线 (0, −1, 0)；
    - 墙面法线 = 该边在平面上的外法线（对 CCW 轮廓是边的右侧，即
      `(uz, −ux)`，uz 为 z 分量的方向导数）。
- 渲染时如需「向内看」的室内视图，由使用方翻转法线/剔面，本模块只管几何。

UV 约定
------
- 世界单位（米），平铺/缩放留给 stylize；
- 水平面：U = x，V = z；
- 竖直面：U = 沿边方向（米），V = 高度 y（米）。
  即 UV 的 u 轴跟着边方向旋转，而不是按整面法线投影 —— 斜墙也不会把 UV
  算歪成「投影」而非「沿墙长度」。

已知局限
--------
- 只做**单环**多边形：带洞的轮廓（内岛）不支持，洞会被忽略/退化；
- 不做布尔运算与墙体合并，每个区域独立成 mesh（相邻房间的重合面会重叠）；
- 不处理门窗开洞（开洞属于 surface/accessory 层）；
- 自交多边形不校验，交给上游约束侧（硬约束门）。
"""
from __future__ import annotations

import math

from xasset.tools.geometry.mesh import ear_cut_triangulation
from xasset.tools.geometry.uv import map_uv_planar

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]

#: 判断「面积为零」的阈值（米²）。小于它视为退化多边形，不产出任何面。
DEGENERATE_AREA = 1e-12
#: 判断「边长为零」的阈值（米）。
DEGENERATE_LEN = 1e-12


# ── 1. 基础几何 ─────────────────────────────────────────────────────────

def _as_2d(poly) -> list[Vec2] | None:
    """把任意点列规整成 `list[(x, z)]`；点数不足 3 返回 None。

    接受 list / tuple / 任何可下标访问的二元序列，坐标先转 float。
    """
    if poly is None:
        return None
    out: list[Vec2] = []
    for p in poly:
        try:
            x, z = float(p[0]), float(p[1])
        except (TypeError, IndexError, ValueError):
            return None
        out.append((x, z))
    return out if len(out) >= 3 else None


def signed_area(poly: list[Vec2]) -> float:
    """多边形的有符号面积（(x, z) 平面，CCW 为正）。

    先平移到包围盒左下角再累加，避免大坐标下的叉积消减误差。
    """
    n = len(poly)
    if n < 3:
        return 0.0
    ox = min(p[0] for p in poly)
    oz = min(p[1] for p in poly)
    total = 0.0
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        total += (x1 - ox) * (z2 - oz) - (x2 - ox) * (z1 - oz)
    return 0.5 * total


def _wall_normal_2d(p0: Vec2, p1: Vec2) -> Vec2:
    """一条轮廓边在平面上的**外法线**（单位长度，离开轮廓内部）。

    对 CCW 轮廓，内部在边的右侧（见模块 docstring 的绕向说明），
    所以外法线 = 边方向的右法向 = (uz, −ux)。
    """
    dx, dz = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dz)
    if length <= DEGENERATE_LEN:
        return (0.0, 0.0)
    return (dz / length, -dx / length)


def face_normal(a: Vec3, b: Vec3, c: Vec3) -> Vec3:
    """三角面 abc 的单位法线（右手法则，(b−a)×(c−a)）。"""
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length <= DEGENERATE_LEN:
        return (0.0, 0.0, 0.0)
    return (nx / length, ny / length, nz / length)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _faces_cover(pts: list[Vec2], faces: list[tuple[int, int, int]]) -> bool:
    """校验三角面是否完整、无重叠地覆盖给定多边形（按面积判断）。

    ear_cut 的输出理论上必然覆盖整个多边形；这里做一次面积对账，
    捕捉「索引错位」类错误（例如 CW 输入时 ear_cut 内部反转导致错剖）。
    """
    poly_area = abs(signed_area(pts))
    total = 0.0
    for i, j, k in faces:
        a, b, c = pts[i], pts[j], pts[k]
        total += abs(
            0.5 * ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
        )
    tol = max(1e-9, poly_area * 1e-9)
    return abs(total - poly_area) <= tol


# ── 2. 水平面（楼板 / 顶板）──────────────────────────────────────────────

def extrude_flat(
    poly: list[Vec2],
    y: float,
    *,
    up: bool = True,
) -> dict:
    """把一个 2D 多边形拉成水平面（楼板或顶板）。

    Parameters
    ----------
    poly : list[(x, z)]
        闭合多边形（不重复首点），绕向不限；少于 3 点或面积为零返回空网格。
    y : float
        水平面的高度（y 坐标，米）。
    up : bool, default True
        True  → 法线 (0, +1, 0)，朝上（楼板 / 地面）；
        False → 法线 (0, −1, 0)，朝下（天花板 / 顶板）。

    Returns
    -------
    dict
        ``vertices`` / ``normals`` / ``uvs`` / ``faces``。
        顶点与输入点一一对应（顺序不变，CW 输入会先反转成 CCW 再保持
        「同一个几何」），索引就是点的下标。

    Notes
    -----
    三角剖分复用 `ear_cut_triangulation`。它要求输入是 CCW（见
    `ear_cut_triangulation` 的约定）；而且它对 CW 输入的处理有缺陷：
    内部反转了多边形，却仍用反转后的下标，映射不回原索引。因此这里
    先统一成 CCW 再调用，最后再用面积对账兜底（见 `_faces_cover`）。

    在 Y 向上的 3D 里，CCW on (x, z) 的面法线是**朝下**的，所以
    `up=True` 时要把每个三角形反过来（交换后两个索引）。
    """
    empty = {"vertices": [], "normals": [], "uvs": [], "faces": []}
    pts = _as_2d(poly)
    if pts is None or abs(signed_area(pts)) <= DEGENERATE_AREA:
        return empty
    if len(set(pts)) < 3:
        return empty

    # ★ 耳切三角剖分要求**输入是 CCW**（CW 输入会让 ear_cut 的内部反转
    # 与索引错位）。这里先统一成 CCW（同一点集、同一个几何），并用
    # 面积对账兜底（见下）。
    if signed_area(pts) < 0:
        pts = list(reversed(pts))

    tris = ear_cut_triangulation([list(p) for p in pts])
    if not tris:
        return empty

    # 绕向：ear_cut 返回的是 CCW（(x, z) 叉积为正）→ 3D 里法线朝下；
    # 朝上（up=True）时把每个三角形反过来（交换后两个索引），
    # 并用面法线再兜底纠正一次。
    faces: list[tuple[int, int, int]] = []
    want = (0.0, 1.0, 0.0) if up else (0.0, -1.0, 0.0)
    for tri in tris:
        i, j, k = int(tri[0]), int(tri[1]), int(tri[2])
        if not (0 <= i < len(pts) and 0 <= j < len(pts) and 0 <= k < len(pts)):
            return empty
        a = (pts[i][0], y, pts[i][1])
        b = (pts[j][0], y, pts[j][1])
        c = (pts[k][0], y, pts[k][1])
        n = face_normal(a, b, c)
        if _dot(n, want) < 0:
            j, k = k, j
        faces.append((i, j, k))

    # 面积对账：三角形覆盖面积必须等于多边形面积，否则视为退化输入
    if not _faces_cover(pts, faces):
        return empty

    vertices: list[Vec3] = [(p[0], float(y), p[1]) for p in pts]
    normals: list[Vec3] = [want] * len(vertices)   # 水平面法线恒定
    uvs = map_uv_planar([list(v) for v in vertices], list(want))
    return {
        "vertices": vertices,
        "normals": normals,
        "uvs": [(float(u), float(v)) for u, v in uvs],
        "faces": faces,
    }


# ── 3. 竖直面（墙）──────────────────────────────────────────────────────

def extrude_wall(
    p0: Vec2,
    p1: Vec2,
    y_low: float,
    y_high: float,
) -> dict:
    """把一条轮廓边拉成一面竖直墙（矩形，两个三角形）。

    Parameters
    ----------
    p0, p1 : (x, z)
        边的两个端点（按轮廓的顺序）。
    y_low, y_high : float
        墙的上下垂直范围（米）。``y_high <= y_low`` 或边长退化时返回空网格。

    Returns
    -------
    dict
        ``vertices``（4 个）/ ``normals``（4 个）/ ``uvs``（4 个）/ ``faces``（2 个）。
        顶点顺序：0=起点底部，1=终点底部，2=终点顶部，3=起点顶部。

    Notes
    -----
    法线 = 该边在平面上的**外法线**（离开轮廓内部），不随高度变化。
    三角形绕向由构造保证：从外侧看两个三角形都是逆时针。
    """
    empty = {"vertices": [], "normals": [], "uvs": [], "faces": []}
    dx, dz = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dz)
    if length <= DEGENERATE_LEN or y_high <= y_low:
        return empty

    nx, nz = _wall_normal_2d(p0, p1)
    normal: Vec3 = (nx, 0.0, nz)

    x0, z0 = p0
    x1, z1 = p1
    vertices: list[Vec3] = [
        (x0, float(y_low), z0),     # 0 起点·底
        (x1, float(y_low), z1),     # 1 终点·底
        (x1, float(y_high), z1),    # 2 终点·顶
        (x0, float(y_high), z0),    # 3 起点·顶
    ]
    normals: list[Vec3] = [normal] * 4
    # UV：U = 沿边长度，V = 高度（世界单位：米）
    uvs: list[Vec2] = [
        (0.0, float(y_low)),
        (length, float(y_low)),
        (length, float(y_high)),
        (0.0, float(y_high)),
    ]

    # 两个三角形，绕向使法线朝外（与 normal 同向）
    faces = [(0, 1, 2), (0, 2, 3)]
    faces = _orient_faces(faces, vertices, normal)
    return {"vertices": vertices, "normals": normals, "uvs": uvs, "faces": faces}


def _orient_faces(
    faces: list[tuple[int, int, int]],
    vertices: list[Vec3],
    normal: Vec3,
) -> list[tuple[int, int, int]]:
    """让每个三角形的绕向法线与给定法线同向（必要时交换后两个索引）。"""
    out: list[tuple[int, int, int]] = []
    for i, j, k in faces:
        n = face_normal(vertices[i], vertices[j], vertices[k])
        if _dot(n, normal) < 0:
            j, k = k, j
        out.append((i, j, k))
    return out


# ── 4. 区域级别辅助 ─────────────────────────────────────────────────────

def extrude_polygon(
    poly: list[Vec2],
    y_low: float,
    y_high: float,
) -> dict:
    """把 2D 多边形拉成一个闭合柱体（底面 + 顶面 + 每条边的墙）。

    通用场景（城市建筑体块、海洋礁石）用，house 的 room 级构建更细：
    楼板/顶板/每段墙各自成 SubMesh。

    Returns
    -------
    dict
        ``bottom`` / ``top``（水平面网格）、``walls``（每条边一个墙面网格）。
    """
    pts = _as_2d(poly)
    if pts is None:
        return {"bottom": {"vertices": [], "normals": [], "uvs": [], "faces": []},
                "top": {"vertices": [], "normals": [], "uvs": [], "faces": []},
                "walls": []}
    walls = []
    for i in range(len(pts)):
        p0 = pts[i]
        p1 = pts[(i + 1) % len(pts)]
        walls.append(extrude_wall(p0, p1, y_low, y_high))
    return {
        "bottom": extrude_flat(pts, y_low, up=False),
        "top": extrude_flat(pts, y_high, up=True),
        "walls": walls,
    }


def quad_area(vertices: list[Vec3], faces: list[tuple[int, int, int]]) -> float:
    """一组三角面的总面积（m²，用于校验）。"""
    total = 0.0
    for i, j, k in faces:
        ax, ay, az = vertices[i]
        bx, by, bz = vertices[j]
        cx, cy, cz = vertices[k]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        total += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
    return total


# ── 5. 已知局限见模块 docstring ─────────────────────────────────────────
