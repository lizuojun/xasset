# xasset/tools/geometry/walls.py
"""内外墙轮廓 —— 由若干房间内轮廓求整栋房子的墙体（geometry / mesh 阶段）。

定位：**geometry / mesh 阶段**的墙体生成。understand 阶段已经把每个房间的
**内墙轮廓**（闭合多边形，米制坐标，x 向右、z 向上）算好了；本模块把这些
内轮廓合成为「整栋房子的墙」，供建 mesh 用。

本模块**不假设**墙厚属于每个房间——墙厚只在这一步才确定（可参数化）：

    compute_outer_wall        单条建筑外墙轮廓（面积最大的一块）
    compute_outer_walls       建筑全部外轮廓（每个连通块一条）
    compute_room_inner_wall   单个房间的内隔墙轮廓（辅助）
    compute_inner_wall_regions  整栋内墙实体区域（整体联通，共用墙只算一次）
    compute_wall_contours     一次返回外墙 + 内墙区域 + 墙段（**mesh 阶段主入口**）

**mesh 阶段该读什么**（推荐）：

    ``WallContours.outer_wall`` / ``outer_walls`` + ``holes``
        —— 整栋外墙（一圈闭合多边形，可带孔，例如天井）。
    ``WallContours.inner_wall_regions``
        —— 整栋内墙实体区域（整体联通，共用墙只算一次、厚度 = 内墙厚度）。
    ``WallContours.segments``
        —— 上述两者派生的「有厚度墙段」（中心线 + 厚度 + 法向）。

    ``WallContours.inner_walls`` 是「每个房间各画一圈」的**辅助表达**
    （相邻房间共用墙会叠两层 = 2×墙厚），**不建议直接用于 mesh**。

两种表达（同一份几何）：
    1. **整体联通多边形**（`outer_walls` + `holes`、`inner_wall_regions`）：
       整栋房子所有房间并集后的墙体区域，房间之间的共用墙被并集消掉（只算一次）。
    2. **有厚度的墙段集合**（`WallContours.segments`）：
       每条墙段 = 一条中心线（起点、终点、法向）+ 厚度，可由轮廓派生。

算法思路（纯 Python，零外部依赖）
----------------------------------
1. **并集**（`_union_rings`）：
   a. 把每个房间转成若干「多边形」——房间本身 + 每条边的外扩条带（矩形）+
      每个凸角的 miter 角片（kite）；凹角不加角片（外扩时凹角自然缩进）。
   b. 所有多边形两两求交、在交点处打断，得到原子段。
   c. 对每条原子段，在左右两侧各取一个微小采样点，用**奇偶规则**判断是否落在
      任一多边形内（覆盖数 > 0 即「区域内」）。
   d. 两侧覆盖状态不同 → 该段是边界；方向取「区域内侧在左」。
   e. 边界段首尾相接成环：分叉点用「贴内侧、转角最小」选边；CCW 是外边界、
      CW 是洞。洞用奇偶规则挂到包含它的外边界上。
2. **偏移**（`_offset_polygons`）：把房间并集结果再按同一套「条带 + 角片」外扩
   外墙厚度，再做一次并集。这样并集后的「共用墙」只会向外扩一次，不会重复加厚。
3. **内墙区域**（`compute_inner_wall_regions`）：并集外扩内墙厚度、再挖掉每个
   房间内缩内墙厚度/2 的区域，得到整体联通的内墙实体。

精度特性
--------
- 几何判定容差 EPS = 1e-9 米；坐标先平移到包围盒左下角再算，避免大坐标的
  叉积消减误差。
- 边界判定用采样点（probe = max(1e-7, 跨度×1e-9) 米），落在 1e-9 米量级；
  对 0.01 米以上的特征都稳定。
- 输出只做去重（1e-9 米）与共线合并（1e-9 米），不改变形状；不保证点数最少。
- 面积误差：构造用例实测 ≤1e-9 m²（如 4x4 房间外墙应为 4.48²=20.0704）。

已知局限
--------
- 不支持「岛中岛」（一个房间完全包住另一个房间、中间又是实体）。
- 求交是 O(n²) 暴力法；房间很多（几百条边）时性能下降，典型户型（7 个
  房间约 170 条边）在毫秒级。
- 支持自交的房间内轮廓（understand 的真实输出里就有），按奇偶规则处理。
- 极窄的「指状」凹槽（宽度 < 2×墙厚）在偏移后可能被并集合并掉（物理上
  也确实是被墙填平了），这是预期行为。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from xasset.tools.geometry.contour import ensure_ccw, is_simple_polygon

Vec2 = tuple[float, float]

#: 几何判定绝对容差（米）。用于点与点、点与线的重合判断。
EPS = 1e-9
#: 追踪时「同一个顶点」的聚类容差（米）。浮点误差导致走不回原点时靠它兜底。
SNAP_EPS = 1e-7
#: 无符号面积阈值（米²），低于此视为退化输入。
DEGENERATE_AREA = 1e-12
#: 零长度线段阈值（米）。
DEGENERATE_LEN = 1e-12
#: 同向重合段归并时的方向量化步长（弧度）。
_DIR_QUANT = 1e-4
#: 判断「两段是否重合」时中点位置的量化容差（米）。
_MID_QUANT = 1e-8


# ── 1. 基础几何工具 ─────────────────────────────────────────────────────

def _area2(pts: list[Vec2]) -> float:
    """多边形的有符号面积 ×2（CCW 为正）。

    先平移到包围盒左下角再累加，避免大坐标下的叉积消减误差。
    """
    n = len(pts)
    if n < 3:
        return 0.0
    ox = min(p[0] for p in pts)
    oz = min(p[1] for p in pts)
    s = 0.0
    for i in range(n):
        x1, z1 = pts[i]
        x2, z2 = pts[(i + 1) % n]
        s += (x1 - ox) * (z2 - oz) - (x2 - ox) * (z1 - oz)
    return s


def polygon_area(pts: list[Vec2]) -> float:
    """多边形面积（m²，非负）。"""
    return abs(_area2(pts)) / 2.0


def _clean_ring(pts: list[Vec2], eps: float = EPS) -> list[Vec2]:
    """规整一个闭合点列：去连续重复点、去零长度边、合并共线点。

    输入可能是「首尾重复」的闭合点列，这里统一去掉重复的尾点。
    自交多边形不做处理（由上层按奇偶规则处理）。
    """
    out: list[Vec2] = []
    for p in pts:
        x, z = float(p[0]), float(p[1])
        if not (math.isfinite(x) and math.isfinite(z)):
            continue
        if out and abs(out[-1][0] - x) <= eps and abs(out[-1][1] - z) <= eps:
            continue
        out.append((x, z))
    if len(out) > 1 and abs(out[0][0] - out[-1][0]) <= eps and abs(out[0][1] - out[-1][1]) <= eps:
        out.pop()
    for _ in range(8):
        n = len(out)
        if n < 3:
            break
        keep: list[Vec2] = []
        removed = False
        for i in range(n):
            a = out[(i - 1) % n]
            b = out[i]
            c = out[(i + 1) % n]
            abx, abz = b[0] - a[0], b[1] - a[1]
            bcx, bcz = c[0] - b[0], c[1] - b[1]
            lab = math.hypot(abx, abz)
            lbc = math.hypot(bcx, bcz)
            if lab <= eps or lbc <= eps:
                removed = True
                continue
            cross = abx * bcz - abz * bcx
            if abs(cross) <= eps * lab * lbc and (abx * bcx + abz * bcz) >= 0:
                removed = True
                continue
            keep.append(b)
        out = keep
        if not removed:
            break
    return out


def _ring_from_pts(pts: list[Vec2], *, ccw: bool = True) -> list[Vec2]:
    """规整并统一绕向。"""
    ring = _clean_ring(pts)
    if len(ring) < 3:
        return []
    return ensure_ccw(ring) if ccw else ring


def _on_segment(a: Vec2, b: Vec2, p: Vec2, eps: float = EPS) -> bool:
    """点 p 是否在线段 ab 上（含端点）。"""
    abx, abz = b[0] - a[0], b[1] - a[1]
    apx, apz = p[0] - a[0], p[1] - a[1]
    lab2 = abx * abx + abz * abz
    if lab2 <= eps * eps:
        return abs(apx) <= eps and abs(apz) <= eps
    lab = math.sqrt(lab2)
    if abs(abx * apz - abz * apx) > eps * lab:
        return False
    dot = apx * abx + apz * abz
    return -eps * lab <= dot <= lab2 + eps * lab


def _segments_touch(a: Vec2, b: Vec2, c: Vec2, d: Vec2, eps: float = EPS) -> bool:
    """两条线段是否相交/接触（端点接触、共线重叠都算）。"""
    def cross(o: Vec2, p: Vec2, q: Vec2) -> float:
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    e1, e2 = cross(c, d, a), cross(c, d, b)
    e3, e4 = cross(a, b, c), cross(a, b, d)
    if ((e1 > 0 and e2 < 0) or (e1 < 0 and e2 > 0)) and \
       ((e3 > 0 and e4 < 0) or (e3 < 0 and e4 > 0)):
        return True
    return (
        _on_segment(a, b, c, eps)
        or _on_segment(a, b, d, eps)
        or _on_segment(c, d, a, eps)
        or _on_segment(c, d, b, eps)
    )


def _params_on_ab(a: Vec2, b: Vec2, c: Vec2, d: Vec2, eps: float = EPS) -> list[float]:
    """线段 cd 与 ab 的交点在 ab 上的参数 t（0=a，1=b）列表。

    共线重叠时返回对方两个端点在 ab 上的投影参数；不相交返回 []。
    """
    out: list[float] = []
    if not _segments_touch(a, b, c, d, eps):
        return out
    rx, rz = b[0] - a[0], b[1] - a[1]
    sx, sz = d[0] - c[0], d[1] - c[1]
    lab = math.hypot(rx, rz)
    if lab <= eps:
        return out
    den = rx * sz - rz * sx
    if abs(den) > eps * max(1.0, lab * math.hypot(sx, sz)):
        t = ((c[0] - a[0]) * sz - (c[1] - a[1]) * sx) / den
        if -eps <= t * lab <= lab * (1.0 + eps):
            out.append(min(1.0, max(0.0, t)))
        return out
    for q in (c, d):
        if _on_segment(a, b, q, eps):
            out.append(min(1.0, max(0.0, ((q[0] - a[0]) * rx + (q[1] - a[1]) * rz) / (lab * lab))))
    return out


def _point_in_polygon(p: Vec2, poly: list[Vec2]) -> bool:
    """奇偶规则判断点是否在多边形内（边界上的点按「内」处理）。"""
    x, z = p
    n = len(poly)
    inside = False
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        if _on_segment(a, b, p):
            return True
        if (a[1] > z) != (b[1] > z):
            xin = a[0] + (z - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if xin > x:
                inside = not inside
    return inside


def _centroid(pts: list[Vec2]) -> Vec2:
    n = len(pts)
    if n == 0:
        return (0.0, 0.0)
    return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)


def _interior_sample(ring: list[Vec2]) -> Vec2:
    """取一个尽量落在环内部的点（质心不成立时退回水平中线交点区间中点）。"""
    c = _centroid(ring)
    if _point_in_polygon(c, ring):
        return c
    minz = min(p[1] for p in ring)
    maxz = max(p[1] for p in ring)
    midz = (minz + maxz) / 2.0
    xs: list[float] = []
    n = len(ring)
    for i in range(n):
        a = ring[i]
        b = ring[(i + 1) % n]
        if (a[1] > midz) != (b[1] > midz):
            xs.append(a[0] + (midz - a[1]) * (b[0] - a[0]) / (b[1] - a[1]))
    xs.sort()
    for i in range(0, len(xs) - 1, 2):
        p = ((xs[i] + xs[i + 1]) / 2.0, midz)
        if _point_in_polygon(p, ring):
            return p
    return c


def _is_convex_vertex(prev: Vec2, v: Vec2, nxt: Vec2) -> bool:
    """CCW 多边形里顶点 v 是否凸（内角 < 180°）。"""
    r = (v[0] - prev[0], v[1] - prev[1])
    s = (nxt[0] - v[0], nxt[1] - v[1])
    return r[0] * s[1] - r[1] * s[0] > 0


def _outward_normal(a: Vec2, b: Vec2) -> Vec2:
    """CCW 有向边 a→b 的外法向（右法向）：(dz, −dx) 单位化。"""
    dx, dz = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dz)
    if L <= 0:
        return (0.0, 0.0)
    return (dz / L, -dx / L)


def _polygons_bbox(polygons: list[list[Vec2]]) -> tuple[float, float, float, float]:
    xs = [p[0] for poly in polygons for p in poly]
    zs = [p[1] for poly in polygons for p in poly]
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(zs), max(xs), max(zs))


def _coverage(pt: Vec2, polygons: list[list[Vec2]]) -> int:
    """点落在多少个多边形内（每个多边形单独用奇偶规则判）。"""
    n = 0
    for poly in polygons:
        if _point_in_polygon(pt, poly):
            n += 1
    return n


def _polygon_bbox(poly: list[Vec2]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in poly]
    zs = [p[1] for p in poly]
    return (min(xs), min(zs), max(xs), max(zs))


def _point_in_polygon_fast(x: float, z: float, poly: list[Vec2]) -> bool:
    """奇偶规则判定（内联优化版，不做 on-segment 的容差检查）。"""
    n = len(poly)
    inside = False
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        if (a[1] > z) != (b[1] > z):
            xin = a[0] + (z - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if xin > x:
                inside = not inside
    return inside


def _coverage_bboxed(
    pt: Vec2,
    polygons: list[list[Vec2]],
    boxes: list[tuple[float, float, float, float]],
    margin: float,
) -> int:
    """带包围盒预过滤的覆盖数（速度优先，采样点不压在边界上）。"""
    x, z = pt
    n = 0
    for poly, (bx0, bz0, bx1, bz1) in zip(polygons, boxes):
        if x < bx0 - margin or x > bx1 + margin or z < bz0 - margin or z > bz1 + margin:
            continue
        if _point_in_polygon_fast(x, z, poly):
            n += 1
    return n


# ── 2. 偏移：条带 + 角片（miter offset）─────────────────────────────────

def _offset_region(
    pts: list[Vec2],
    d: float,
    *,
    inward: bool = False,
) -> list[list[Vec2]]:
    """把 CCW 多边形偏移 d，返回一组多边形（并集 = 偏移后的区域）。

    向外偏移（inward=False）的「miter offset」：
      - 原多边形；
      - 每条边向外平移 d 的矩形条带；
      - 每个**凸角**补 miter 角片（kite），凹角不补（凹角外扩时自然缩进）。
    这组多边形的并集正好是「多边形扩张 d」的 miter 版本。

    向内偏移（inward=True，做的是「收缩」）：
      - 用「区域内缩 d」= 「区域 ∩ 每条边向内平移 d 的半平面」的交；
      - 实现：把每条边向内平移 d 的**半平面**用大矩形表示，取交；
        或者更简单：用「边条带」的补 —— 这里用半平面法：
        对 CCW 多边形，区域 = ∩_i {x : cross(e_i, x - a_i) >= 0}；
        内缩 d 后每条边向内平移 d 得到新的半平面。
      - 因为我们的调用场景 d = inner_thickness/2 较小（0.06m），
        且房间形状多为正交/简单，这里直接返回「半平面交」得到的多边形
        （若交为空则返回空）。

    注意：内缩只用于「挖掉内墙两侧的余量」，不追求任意复杂凹多边形的精确
    内缩；这里实现半平面交（对凸多边形精确，对凹多边形得到更保守的结果）。
    """
    ring = _ring_from_pts(pts)
    if not ring:
        return []
    if not inward:
        n = len(ring)
        polys: list[list[Vec2]] = [list(ring)]
        if d <= 0:
            return polys
        for i in range(n):
            a, b = ring[i], ring[(i + 1) % n]
            nx, nz = _outward_normal(a, b)
            polys.append([
                (a[0], a[1]),
                (a[0] + nx * d, a[1] + nz * d),
                (b[0] + nx * d, b[1] + nz * d),
                (b[0], b[1]),
            ])
        for i in range(n):
            prev, v, nxt = ring[(i - 1) % n], ring[i], ring[(i + 1) % n]
            if not _is_convex_vertex(prev, v, nxt):
                continue
            npv = _outward_normal(prev, v)
            nnv = _outward_normal(v, nxt)
            mp = (v[0] + npv[0] * d, v[1] + npv[1] * d)
            mn = (v[0] + nnv[0] * d, v[1] + nnv[1] * d)
            r = (v[0] - prev[0], v[1] - prev[1])
            s = (nxt[0] - v[0], nxt[1] - v[1])
            den = r[0] * s[1] - r[1] * s[0]
            if abs(den) <= 1e-18:
                continue
            t = ((mn[0] - mp[0]) * s[1] - (mn[1] - mp[1]) * s[0]) / den
            m = (mp[0] + r[0] * t, mp[1] + r[1] * t)
            polys.append([v, mp, m, mn])
        return polys

    # 向内收缩：半平面交
    return _inset_convex(ring, d)


def _inset_convex(ring: list[Vec2], d: float) -> list[list[Vec2]]:
    """把多边形向内收缩 d（半平面交，适用于凸多边形，对凹多边形是保守近似）。

    区域 = ∩ {x : 在每条边左侧}；内缩后每条边向内平移 d：
    边 a→b 的左侧半平面是 cross(b-a, x-a) >= 0。
    内缩 d 等价于 cross(b-a, x-a) >= d*|b-a|。
    用 Sutherland-Hodgman 裁剪实现。
    """
    if d <= 0:
        return [list(ring)]
    xs = [p[0] for p in ring]
    zs = [p[1] for p in ring]
    minx, maxx = min(xs) - 1.0, max(xs) + 1.0
    minz, maxz = min(zs) - 1.0, max(zs) + 1.0
    poly: list[Vec2] = [(minx, minz), (maxx, minz), (maxx, maxz), (minx, maxz)]
    n = len(ring)
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        ex, ez = b[0] - a[0], b[1] - a[1]
        L = math.hypot(ex, ez)
        if L <= 1e-12:
            continue
        # 左侧半平面：cross(e, x-a) >= d*L
        def dist(p: Vec2) -> float:
            return ex * (p[1] - a[1]) - ez * (p[0] - a[0]) - d * L
        poly = _clip_halfplane(poly, dist)
        if not poly:
            return []
    if len(poly) < 3 or abs(_area2(poly)) <= DEGENERATE_AREA:
        return []
    return [poly]


def _clip_halfplane(poly: list[Vec2], f) -> list[Vec2]:
    """Sutherland-Hodgman：保留 f(p) >= 0 的部分。"""
    out: list[Vec2] = []
    n = len(poly)
    for i in range(n):
        p = poly[i]
        q = poly[(i + 1) % n]
        fp = f(p)
        fq = f(q)
        if fp >= 0:
            out.append(p)
            if fq < 0:
                t = fp / (fp - fq)
                out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        elif fq >= 0:
            t = fp / (fp - fq)
            out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
    return out


# 兼容旧名（内部调用）。
def _offset_polygons(pts: list[Vec2], d: float, *, inward: bool = False) -> list[list[Vec2]]:
    return _offset_region(pts, d, inward=inward)


# ── 3. 多边形并集（覆盖数判定 + 边界追踪）──────────────────────────────

def _segment_curve(ring: list[Vec2]) -> list[tuple[float, float, float, float]]:
    """闭合环 → 无向线段列表 (x1, z1, x2, z2)。"""
    n = len(ring)
    return [(ring[i][0], ring[i][1], ring[(i + 1) % n][0], ring[(i + 1) % n][1]) for i in range(n)]


def _union_rings(polygons: list[list[Vec2]], *, eps: float = EPS) -> list[list[Vec2]]:
    """求一组多边形的并集边界环（CCW 外边界 + CW 洞）。

    Returns
    -------
    list[list[Vec2]]
        闭合环列表；CCW 为外边界，CW 为洞（不做嵌套整理，调用方按需）。
    """
    rings_in: list[list[Vec2]] = []
    for poly in polygons:
        r = _ring_from_pts(poly)
        if r:
            rings_in.append(r)
    if not rings_in:
        return []

    # 所有边（无向）交给打断
    segs: list[tuple[float, float, float, float]] = []
    for r in rings_in:
        segs.extend(_segment_curve(r))

    boxes = [
        (min(s[0], s[2]), min(s[1], s[3]), max(s[0], s[2]), max(s[1], s[3]))
        for s in segs
    ]
    cuts: list[list[float]] = [[0.0, 1.0] for _ in range(len(segs))]
    for i in range(len(segs)):
        si = segs[i]
        a = (si[0], si[1])
        b = (si[2], si[3])
        bi = boxes[i]
        for j in range(i + 1, len(segs)):
            bj = boxes[j]
            if bi[2] + eps < bj[0] or bj[2] + eps < bi[0] \
               or bi[3] + eps < bj[1] or bj[3] + eps < bi[1]:
                continue
            sj = segs[j]
            c = (sj[0], sj[1])
            d = (sj[2], sj[3])
            ts = _params_on_ab(a, b, c, d, eps)
            if ts:
                cuts[i].extend(ts)
            ts2 = _params_on_ab(c, d, a, b, eps)
            if ts2:
                cuts[j].extend(ts2)

    # 生成原子段 + 覆盖数过滤
    bbox = _polygons_bbox(rings_in)
    span = max(bbox[2] - bbox[0], bbox[3] - bbox[1], 1.0)
    probe = max(eps * 100.0, span * 1e-9)
    poly_boxes = [_polygon_bbox(p) for p in rings_in]

    atoms: list[tuple[float, float, float, float]] = []
    for i in range(len(segs)):
        x1, z1, x2, z2 = segs[i]
        uniq = _dedupe_params(sorted(cuts[i]), 1e-12)
        for k in range(len(uniq) - 1):
            ta, tb = uniq[k], uniq[k + 1]
            if tb - ta <= 1e-14:
                continue
            ax, az = x1 + (x2 - x1) * ta, z1 + (z2 - z1) * ta
            bx, bz = x1 + (x2 - x1) * tb, z1 + (z2 - z1) * tb
            dx, dz = bx - ax, bz - az
            L = math.hypot(dx, dz)
            if L <= DEGENERATE_LEN:
                continue
            ux, uz = dx / L, dz / L
            mx, mz = (ax + bx) / 2.0, (az + bz) / 2.0
            left_in = _coverage_bboxed((mx - uz * probe, mz + ux * probe), rings_in, poly_boxes, probe) > 0
            right_in = _coverage_bboxed((mx + uz * probe, mz - ux * probe), rings_in, poly_boxes, probe) > 0
            if left_in == right_in:
                continue
            # 方向：区域内侧在左
            if left_in:
                atoms.append((ax, az, bx, bz))
            else:
                atoms.append((bx, bz, ax, az))

    if not atoms:
        return []

    # 去重（重复/完全相同的多边形会在原子段层面重复出现）
    atoms = _dedupe_atoms(atoms)
    return _trace_rings(atoms, eps=eps)


def _dedupe_atoms(
    atoms: list[tuple[float, float, float, float]],
    quant: float = _MID_QUANT,
) -> list[tuple[float, float, float, float]]:
    """去掉完全相同的原子段（同方向、同起终点），保留一条。"""
    seen: set[tuple] = set()
    out: list[tuple[float, float, float, float]] = []
    for (x1, z1, x2, z2) in atoms:
        key = (
            int(round(x1 / quant)), int(round(z1 / quant)),
            int(round(x2 / quant)), int(round(z2 / quant)),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append((x1, z1, x2, z2))
    return out


def _dedupe_params(ts: list[float], tol: float) -> list[float]:
    out: list[float] = []
    for t in ts:
        if not out or abs(t - out[-1]) > tol:
            out.append(t)
    return out


def _trace_rings(atoms: list[tuple[float, float, float, float]], *, eps: float = EPS) -> list[list[Vec2]]:
    """把边界原子段首尾相接成环。分叉点按「贴内侧走」选边。"""
    snap = max(SNAP_EPS, eps)
    grid: dict[tuple[int, int], list[int]] = {}
    pts: list[Vec2] = []

    def pid(x: float, z: float) -> int:
        gx, gz = int(math.floor(x / snap)), int(math.floor(z / snap))
        for ddx in (-1, 0, 1):
            for ddz in (-1, 0, 1):
                for idx in grid.get((gx + ddx, gz + ddz), ()):
                    p = pts[idx]
                    if math.hypot(p[0] - x, p[1] - z) <= snap:
                        return idx
        idx = len(pts)
        pts.append((x, z))
        grid.setdefault((gx, gz), []).append(idx)
        return idx

    edges: list[tuple[int, int, float, float, float, float]] = []
    for (x1, z1, x2, z2) in atoms:
        e0 = pid(x1, z1)
        e1 = pid(x2, z2)
        if e0 == e1:
            continue
        edges.append((e0, e1, x1, z1, x2, z2))
    if not edges:
        return []

    outgoing: dict[int, list[int]] = {}
    for k, e in enumerate(edges):
        outgoing.setdefault(e[0], []).append(k)

    used = [False] * len(edges)
    rings: list[list[Vec2]] = []

    for start_k in range(len(edges)):
        if used[start_k]:
            continue
        used[start_k] = True
        start_id = edges[start_k][0]
        ring: list[Vec2] = [(edges[start_k][2], edges[start_k][3])]
        cur = start_k
        closed = False
        guard = 0
        limit = len(edges) * 4 + 16
        while guard < limit:
            guard += 1
            e = edges[cur]
            nxt = e[1]
            cand = [k for k in outgoing.get(nxt, ()) if not used[k]]
            if not cand:
                if nxt == start_id:
                    closed = True
                break
            pick = _pick_next(edges, e, cand)
            used[pick] = True
            ring.append((edges[pick][2], edges[pick][3]))
            cur = pick
        if not closed:
            continue
        ring = _clean_ring(ring)
        if len(ring) < 3:
            continue
        if abs(_area2(ring)) <= DEGENERATE_AREA:
            continue
        rings.append(ring)
    return rings


def _pick_next(
    edges: list[tuple[int, int, float, float, float, float]],
    e: tuple[int, int, float, float, float, float],
    cand: list[int],
) -> int:
    """在分叉点选下一条边：区域在左时，取「进入方向反向 → 离开方向」转角最小的。"""
    if len(cand) == 1:
        return cand[0]
    ex = e[4] - e[2]
    ez = e[5] - e[3]
    ang_in = math.atan2(-ez, -ex)
    best = cand[0]
    best_key = None
    for k in cand:
        c = edges[k]
        ang_out = math.atan2(c[5] - c[3], c[4] - c[2])
        delta = (ang_out - ang_in) % (2.0 * math.pi)
        key = delta if delta > 1e-12 else 2.0 * math.pi
        if best_key is None or key < best_key:
            best = k
            best_key = key
    return best


# ── 4. 结果类型 ─────────────────────────────────────────────────────────

@dataclass
class WallSegment:
    """一条有厚度的墙段（供 mesh 阶段拉伸）。

    Attributes
    ----------
    start, end : Vec2
        中心线起点、终点。
    thickness : float
        墙厚（米）。
    normal : Vec2
        单位法向（指向中心线一侧，用于生成矩形截面）。
    kind : str
        "outer" 外墙 / "inner" 内隔墙。
    """

    start: Vec2
    end: Vec2
    thickness: float
    normal: Vec2
    kind: str = "outer"

    @property
    def length(self) -> float:
        return math.hypot(self.end[0] - self.start[0], self.end[1] - self.start[1])

    def quad(self) -> list[Vec2]:
        """墙段的矩形截面（4 个顶点的闭合多边形，CCW）。"""
        h = self.thickness / 2.0
        nx, nz = self.normal
        a = (self.start[0] + nx * h, self.start[1] + nz * h)
        b = (self.end[0] + nx * h, self.end[1] + nz * h)
        c = (self.end[0] - nx * h, self.end[1] - nz * h)
        d = (self.start[0] - nx * h, self.start[1] - nz * h)
        return [a, b, c, d]


@dataclass
class WallContours:
    """一次内外墙计算的结果（整栋房子的墙体）。

    **mesh 阶段读什么（推荐）**
    ----------------------------
    mesh 阶段请读这两个（整栋「整体联通」的表达）：

    - ``outer_wall`` / ``outer_walls`` + ``holes``
      整栋**外墙轮廓**：所有房间内轮廓并集后向外偏移外墙厚度，一圈闭合多边形
      （可带洞，例如天井）。共用墙在并集里被消掉，只算一次。
    - ``inner_wall_regions``
      整栋**内隔墙实体区域**（整体联通）：
      ``房间并集外扩 inner_wall_thickness`` 再挖掉 ``每个房间内缩
      inner_wall_thickness/2``。相邻房间的共用墙只出现一次、厚度 =
      ``inner_wall_thickness``；每个房间内部被挖成洞。
      **这是给 mesh 阶段的内墙数据。**
    - ``segments``（可选）
      由上面两者派生的「有厚度墙段」：每条边 = 一段墙（中心线 + 厚度 + 法向），
      与 ``outer_walls`` / ``inner_wall_regions`` 是同一份几何的另一种表达。

    **不要直接用于 mesh**
    ----------------------
    - ``inner_walls``：**每个房间各画一圈**的辅助表达（= 单房间内轮廓外扩
      ``inner_wall_thickness``）。相邻两房间共用墙时会**叠两层**（2×墙厚），
      不是整栋房子的墙体；只适合调试 / 按房间看轮廓。
    - ``holes`` 是外墙轮廓的洞（CW），要和 ``outer_walls`` 一起看（不是独立墙体）。

    Attributes
    ----------
    outer_wall : list[Vec2]
        建筑外墙轮廓（单条闭合多边形，CCW）。所有房间并集后向外偏移
        `outer_wall_thickness`。空输入/全退化输入时为空列表。
        有多个连通块时给面积最大的那块（要全部用 `outer_walls`）。
    outer_walls : list[list[Vec2]]
        建筑全部外轮廓（每个连通块一条，按面积降序，CCW）。
    holes : list[list[Vec2]]
        外墙轮廓里的孔（天井/内院），CW；没有孔时为空列表。
        与 `outer_walls` 一起构成「外墙区域」。
    inner_wall_regions : list[list[Vec2]]
        **mesh 阶段推荐的内墙**：整栋房子的内墙实体区域（整体联通）——
        CCW 外边界 + 若干个 CW 洞（每个房间的内缩区域）。
        共用墙只算一次、厚度 = `inner_wall_thickness`。
        定义 = 房间并集外扩（`inner_wall_thickness`）再挖掉每个房间
        内缩（`inner_wall_thickness/2`）。
    inner_walls : list[list[Vec2]]
        **辅助表达，不建议用于 mesh**：每个房间单独一圈
        （= 房间内轮廓向外偏移 inner_wall_thickness）。
        与有效房间一一对应，退化房间跳过、不占位。
        相邻房间共用墙会叠两层（2×墙厚）。
    segments : list[WallSegment]
        有厚度的墙段：`outer_walls` 每条边（kind="outer"）+
        `inner_wall_regions` 每条边（kind="inner"）。
    room_count : int
    outer_wall_thickness : float
    inner_wall_thickness : float
    """

    outer_wall: list[Vec2] = field(default_factory=list)
    outer_walls: list[list[Vec2]] = field(default_factory=list)
    holes: list[list[Vec2]] = field(default_factory=list)
    inner_wall_regions: list[list[Vec2]] = field(default_factory=list)
    inner_walls: list[list[Vec2]] = field(default_factory=list)
    segments: list[WallSegment] = field(default_factory=list)
    room_count: int = 0
    outer_wall_thickness: float = 0.24
    inner_wall_thickness: float = 0.12

    @property
    def outer_area(self) -> float:
        """外墙轮廓面积（外轮廓减洞）。"""
        return sum(polygon_area(r) for r in self.outer_walls) - sum(polygon_area(r) for r in self.holes)

    def mesh_wall_polygons(self) -> list[list[Vec2]]:
        """**mesh 阶段该用的墙体多边形**（推荐入口）。

        返回整栋房子的墙体区域多边形：

            outer_walls（外墙外边界，CCW） + holes（外墙的洞，CW）
            + inner_wall_regions（内墙实体区域：CCW 外边界 + CW 洞）

        其中的环按「外边界 + 洞」成对理解：外墙区域 = outer_walls 减 holes；
        内墙区域 = inner_wall_regions 里的 CCW 外边界减 CW 洞。
        不含 ``inner_walls``（每房间各圈、共用墙叠两层，不用于 mesh）。
        """
        out: list[list[Vec2]] = []
        out.extend(self.outer_walls)
        out.extend(self.holes)
        out.extend(self.inner_wall_regions)
        return out

    def all_polygons(self) -> list[list[Vec2]]:
        """外墙/孔/内墙的全部闭合多边形（含辅助 inner_walls，供可视化/调试）。"""
        out = list(self.outer_walls) + list(self.holes) + list(self.inner_wall_regions) + list(self.inner_walls)
        return out


def _build_segments(
    outer_walls: list[list[Vec2]],
    inner_regions: list[list[Vec2]],
    inner_walls: list[list[Vec2]],
    outer_thickness: float,
    inner_thickness: float,
) -> list[WallSegment]:
    """从轮廓环派生「有厚度的墙段」（每条边一段，中心线在轮廓线上）。

    外墙段来自 `outer_walls`（整栋外墙轮廓），内墙段来自**整栋联通**的
    `inner_regions`（内墙区域）的每条边——每段墙的中心线就是轮廓边，
    厚度 = 给定墙厚，法向指向区域外侧；`inner_walls`（每房间单圈）不产出
    墙段，避免与 `inner_regions` 重复表达同一面墙。
    """
    segs: list[WallSegment] = []

    def add(ring: list[Vec2], thickness: float, kind: str) -> None:
        n = len(ring)
        for i in range(n):
            a = ring[i]
            b = ring[(i + 1) % n]
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            if L <= DEGENERATE_LEN:
                continue
            nx, nz = _outward_normal(a, b)
            segs.append(WallSegment(start=a, end=b, thickness=thickness,
                                    normal=(nx, nz), kind=kind))

    for r in outer_walls:
        add(r, outer_thickness, "outer")
    for r in inner_regions:
        add(r, inner_thickness, "inner")
    return segs


# ── 5. 对外接口 ─────────────────────────────────────────────────────────

def _valid_rings(room_polygons: list[list[tuple[float, float]]]) -> list[list[Vec2]]:
    """把输入房间列表规整成有效环列表（跳过空、退化、不规则输入）。"""
    rings: list[list[Vec2]] = []
    for poly in room_polygons or []:
        if not poly or len(poly) < 3:
            continue
        r = _ring_from_pts(poly)
        if r:
            rings.append(r)
    return rings


def _offset_ring_absolute(ring: list[Vec2], thickness: float) -> list[list[Vec2]]:
    """单个多边形向外偏移 thickness，返回外边界环列表（CCW）。

    thickness <= 0 时返回规整后的多边形本身。
    """
    if not ring:
        return []
    if thickness <= 0:
        return [list(ring)]
    polys = _offset_polygons(ring, thickness)
    unioned = _union_rings(polys)
    out = [r for r in unioned if _area2(r) > 0]
    out.sort(key=lambda r: -polygon_area(r))
    return out


def compute_outer_wall(
    room_polygons: list[list[tuple[float, float]]],
    wall_thickness: float = 0.24,
) -> list[tuple[float, float]]:
    """计算建筑外墙轮廓（房间并集后向外偏移 wall_thickness）。

    Parameters
    ----------
    room_polygons : list[list[tuple[float, float]]]
        若干房间的**内轮廓**（闭合多边形，每条 3+ 个顶点；绕向不限；
        可以共享边、重叠、自交、彼此分离）。空/退化多边形会被跳过。
    wall_thickness : float, default 0.24
        外墙厚度（米）。<=0 时返回房间并集本身。

    Returns
    -------
    list[tuple[float, float]]
        建筑外墙轮廓：**单条**闭合多边形（不重复首点），CCW。
        空输入/全退化返回空列表；多个连通块时返回面积最大的那块。
    """
    rings = _offset_rings_absolute(_valid_rings(room_polygons), wall_thickness, keep="outer")
    return rings[0] if rings else []


def _offset_rings_absolute(
    rings: list[list[Vec2]],
    thickness: float,
    *,
    keep: str = "outer",
) -> list[list[Vec2]]:
    """房间列表 → 并集 → 整体外扩 thickness → 外边界环列表。

    keep="outer" 只返回外边界（CCW）；"largest" 只返回最大一条；
    "all" 包含洞（CW）。
    """
    if not rings:
        return []
    polygons: list[list[Vec2]] = []
    for r in rings:
        if thickness > 0:
            polygons.extend(_offset_polygons(r, thickness))
        else:
            polygons.append(list(r))
    unioned = _union_rings(polygons)
    if not unioned:
        return []
    outers = [r for r in unioned if _area2(r) > 0]
    holes = [r for r in unioned if _area2(r) < 0]
    outers.sort(key=lambda r: -polygon_area(r))
    if keep == "largest":
        outers = outers[:1]
    return outers if keep != "all" else outers + holes


def compute_outer_walls(
    room_polygons: list[list[tuple[float, float]]],
    wall_thickness: float = 0.24,
) -> list[list[tuple[float, float]]]:
    """计算建筑的全部外轮廓（房间并集的每个连通块一条，按面积降序）。"""
    return _offset_rings_absolute(_valid_rings(room_polygons), wall_thickness, keep="outer")


def compute_room_inner_wall(
    room_polygon: list[tuple[float, float]],
    wall_thickness: float = 0.12,
) -> list[tuple[float, float]]:
    """计算单个房间的内隔墙轮廓（房间内轮廓向外偏移内墙厚度）。

    假设（与外墙一致的「内轮廓 + 墙厚」语义）：
        房间内轮廓是「墙内侧面」。房间一侧的墙从内侧面往墙里占满
        wall_thickness，所以内隔墙轮廓 = 内轮廓向外偏移 wall_thickness。
        相邻两间房若内轮廓边界重合（共用一条边），两侧各画一个墙厚会在
        共用墙上叠两层（2×墙厚）——这是「两侧各有一面墙」的表达；
        需要「整栋房子共用墙只算一次」时请用 `compute_outer_wall` /
        `compute_wall_contours`（并集后共用墙自动只算一次）。
        若内轮廓之间本来就留了墙厚（相距 2×wall_thickness），偏移结果正好
        落进这条间隙里。

    Parameters
    ----------
    room_polygon : list[tuple[float, float]]
        房间内轮廓（闭合多边形，绕向不限；可自交）。
    wall_thickness : float, default 0.12
        内隔墙厚度（米）。<=0 时返回规整后的房间内轮廓。

    Returns
    -------
    list[tuple[float, float]]
        闭合多边形（不重复首点），CCW；空/退化输入返回空列表。
    """
    ring = _ring_from_pts(room_polygon)
    if not ring:
        return []
    res = _offset_ring_absolute(ring, wall_thickness)
    return res[0] if res else []


def compute_inner_wall_regions(
    room_polygons: list[list[tuple[float, float]]],
    wall_thickness: float = 0.12,
) -> list[list[tuple[float, float]]]:
    """计算整栋房子的**内隔墙区域**（整体联通，共用墙只算一次）。

    **这是 mesh 阶段的内墙数据（推荐）**：整栋房子的内墙实体 = 一圈整体
    联通的区域（房间之间的共用墙只出现一次、厚度 = wall_thickness），
    不是每个房间各算各的。

    定义：``(房间并集向外偏移 wall_thickness) − (每个房间各自向内收缩
    wall_thickness/2)``。这样：
      - 相邻两房间的共用墙只出现一次、厚度 = ``wall_thickness``；
      - 墙的两侧各留 ``wall_thickness/2``（不会把墙全推到某一侧）；
      - 房间内部的区域被挖空（孔），拿到的就是「墙实体」那一圈。

    Parameters
    ----------
    room_polygons : 房间内轮廓列表（绕向不限、可共享边、可重叠、可自交）。
    wall_thickness : 内隔墙厚度（米），默认 0.12。

    Returns
    -------
    list[list[tuple[float, float]]]
        内墙区域的多边形列表（每条是一个闭合环：CCW 外边界 / CW 洞）。
        没有内墙（例如只有一个房间且房间就是墙厚）时返回空列表。

    Notes
    -----
    实现上用「并集 + 差集」：先 `_offset_polygons(room, t)` 求并集外扩，
    再把每个「房间内缩 t/2」的多边形作为负区域参与覆盖数判定
    （覆盖数 = 外扩区域 − 内缩区域 > 0 即墙实体）。
    """
    rooms = _valid_rings(room_polygons)
    if not rooms or wall_thickness <= 0:
        return []
    # 外扩区域 = 房间并集 + 外扩条带/角片（覆盖数 > 0 的区域）
    outer_polys: list[list[Vec2]] = []
    for r in rooms:
        outer_polys.extend(_offset_polygons(r, wall_thickness))
    # 内缩区域（要挖掉） = 每个房间向内收缩 t/2
    inner_polys: list[list[Vec2]] = []
    for r in rooms:
        sub = _offset_polygons(r, wall_thickness / 2.0, inward=True)
        inner_polys.extend(sub)
    return _difference_union(outer_polys, inner_polys)


def _difference_union(
    outer_polys: list[list[Vec2]],
    inner_polys: list[list[Vec2]],
) -> list[list[Vec2]]:
    """覆盖数判定：``覆盖(outer) − 覆盖(inner) > 0`` 的区域边界环。

    outer / inner 都是「多边形列表，几何并集就是区域」。
    返回闭合环（CCW 外边界 / CW 洞）。
    """
    rings_in: list[list[Vec2]] = []
    for p in outer_polys + inner_polys:
        r = _ring_from_pts(p)
        if r:
            rings_in.append(r)
    if not rings_in:
        return []
    # 收集所有边并求解
    segs: list[tuple[float, float, float, float]] = []
    for r in rings_in:
        segs.extend(_segment_curve(r))
    boxes = [(min(s[0], s[2]), min(s[1], s[3]), max(s[0], s[2]), max(s[1], s[3])) for s in segs]
    cuts: list[list[float]] = [[0.0, 1.0] for _ in range(len(segs))]
    for i in range(len(segs)):
        si = segs[i]
        a, b = (si[0], si[1]), (si[2], si[3])
        bi = boxes[i]
        for j in range(i + 1, len(segs)):
            bj = boxes[j]
            if bi[2] < bj[0] or bj[2] < bi[0] or bi[3] < bj[1] or bj[3] < bi[1]:
                continue
            sj = segs[j]
            c, d = (sj[0], sj[1]), (sj[2], sj[3])
            ts = _params_on_ab(a, b, c, d)
            if ts:
                cuts[i].extend(ts)
            ts2 = _params_on_ab(c, d, a, b)
            if ts2:
                cuts[j].extend(ts2)

    outer_rings = [_ring_from_pts(p) for p in outer_polys]
    inner_rings = [_ring_from_pts(p) for p in inner_polys]
    outer_rings = [r for r in outer_rings if r]
    inner_rings = [r for r in inner_rings if r]
    bbox = _polygons_bbox(outer_rings + inner_rings)
    span = max(bbox[2] - bbox[0], bbox[3] - bbox[1], 1.0)
    probe = max(EPS * 100.0, span * 1e-9)
    outer_boxes = [_polygon_bbox(p) for p in outer_rings]
    inner_boxes = [_polygon_bbox(p) for p in inner_rings]

    def inside(pt: Vec2) -> bool:
        co = _coverage_bboxed(pt, outer_rings, outer_boxes, probe) > 0
        ci = _coverage_bboxed(pt, inner_rings, inner_boxes, probe) > 0
        return co and not ci

    atoms: list[tuple[float, float, float, float]] = []
    for i in range(len(segs)):
        x1, z1, x2, z2 = segs[i]
        uniq = _dedupe_params(sorted(cuts[i]), 1e-12)
        for k in range(len(uniq) - 1):
            ta, tb = uniq[k], uniq[k + 1]
            if tb - ta <= 1e-14:
                continue
            ax, az = x1 + (x2 - x1) * ta, z1 + (z2 - z1) * ta
            bx, bz = x1 + (x2 - x1) * tb, z1 + (z2 - z1) * tb
            dx, dz = bx - ax, bz - az
            L = math.hypot(dx, dz)
            if L <= DEGENERATE_LEN:
                continue
            ux, uz = dx / L, dz / L
            mx, mz = (ax + bx) / 2.0, (az + bz) / 2.0
            left_in = inside((mx - uz * probe, mz + ux * probe))
            right_in = inside((mx + uz * probe, mz - ux * probe))
            if left_in == right_in:
                continue
            if left_in:
                atoms.append((ax, az, bx, bz))
            else:
                atoms.append((bx, bz, ax, az))
    if not atoms:
        return []
    atoms = _dedupe_atoms(atoms)
    return _trace_rings(atoms)


def compute_inner_walls(
    room_polygons: list[list[tuple[float, float]]],
    wall_thickness: float = 0.12,
) -> list[list[tuple[float, float]]]:
    """批量计算**每个房间各一圈**的内隔墙轮廓（辅助表达，**不建议直接用于 mesh**）。

    每个房间单独内轮廓外扩 wall_thickness，互不影响。相邻两房间共用墙时
    会**叠两层**（2×墙厚）——这是「每个房间自己的墙」的表达；整栋房子
    的墙体请用 `compute_inner_wall_regions`（整栋联通，共用墙只算一次）。

    返回顺序与有效房间一一对应（退化房间跳过、不占位）。
    """
    out: list[list[tuple[float, float]]] = []
    for poly in room_polygons or []:
        ring = compute_room_inner_wall(poly, wall_thickness)
        if ring:
            out.append(ring)
    return out


def compute_wall_contours(
    room_polygons: list[list[tuple[float, float]]],
    *,
    inner_wall_thickness: float = 0.12,
    outer_wall_thickness: float = 0.24,
) -> WallContours:
    """一次计算「整栋房子的墙体」：整体联通外墙 + 内墙区域 + 带厚度的墙段。

    **mesh 阶段请读**：``outer_wall`` / ``outer_walls`` + ``holes``（整栋外墙，
    一圈、可带孔）和 ``inner_wall_regions``（整栋内墙实体区域，整体联通、
    共用墙只算一次）；需要墙段时读 ``segments``。
    ``inner_walls`` 是「每个房间各圈」的辅助表达（共用墙叠两层），
    **不建议直接用于 mesh**。

    Parameters
    ----------
    room_polygons : 房间内轮廓列表（绕向不限、可共享边、可重叠、可自交）。
    inner_wall_thickness : 内隔墙厚度（米），默认 0.12。
    outer_wall_thickness : 外墙厚度（米），默认 0.24。

    Returns
    -------
    WallContours
        outer_wall      整栋外墙轮廓（房间并集后整体外扩，单一闭合多边形）
        outer_walls     全部连通块的外轮廓
        holes           外墙里的孔（CW）
        inner_wall_regions  整栋内墙实体区域（整体联通，**mesh 用这个**）
        inner_walls     每个房间单独的内墙轮廓（辅助表达，共用墙叠两层）
        segments        有厚度的墙段（中心线 + 厚度 + 法向，由上面两者派生）
    """
    rooms = _valid_rings(room_polygons)
    all_rings = _offset_rings_absolute(rooms, outer_wall_thickness, keep="all")
    outers = [r for r in all_rings if _area2(r) > 0]
    holes = [r for r in all_rings if _area2(r) < 0]
    outer_wall = outers[0] if outers else []
    inner = compute_inner_walls(rooms, inner_wall_thickness)
    inner_regions = compute_inner_wall_regions(rooms, inner_wall_thickness)
    segments = _build_segments(outers, inner_regions, inner, outer_wall_thickness, inner_wall_thickness)
    return WallContours(
        outer_wall=outer_wall,
        outer_walls=outers,
        holes=holes,
        inner_wall_regions=inner_regions,
        inner_walls=inner,
        segments=segments,
        room_count=len(rooms),
        outer_wall_thickness=outer_wall_thickness,
        inner_wall_thickness=inner_wall_thickness,
    )


# ── 6. 辅助 ─────────────────────────────────────────────────────────────

def is_valid_wall_ring(polygon: list[Vec2]) -> bool:
    """检查一条轮廓是否是闭合、非自交、面积非零的多边形（供调用方校验）。"""
    if len(polygon) < 3:
        return False
    if abs(_area2(polygon)) <= DEGENERATE_AREA:
        return False
    return is_simple_polygon(polygon)