# xasset/tools/geometry/mesh.py
"""Ear-cut 三角剖分工具（从旧 pipeline/utils/mesh_utils.py 迁入，算法保留）。"""
import math


def polygon_area(poly: list[list[float]]) -> float:
    """Compute polygon area using the Shoelace formula (XZ plane, 2D coords)."""
    n = len(poly)
    total = 0.0
    for i in range(n):
        x0, z0 = poly[i][0], poly[i][1]
        x1, z1 = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        total += x0 * z1 - x1 * z0
    return 0.5 * abs(total)


def check_poly_clock(poly: list[list[float]]) -> bool:
    """Return True if polygon is clockwise (XZ plane), False if CCW."""
    n = len(poly)
    area = 0.0
    for i in range(n):
        x0, z0 = poly[i][0], poly[i][1]
        x1, z1 = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        area += x0 * z1 - x1 * z0
    return area < 0  # negative = CW in standard math coords


def _in_triangle(p, a, b, c) -> bool:
    """Test if point p is inside triangle abc (2D)."""
    def cross(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])
    d1 = cross(p, a, b)
    d2 = cross(p, b, c)
    d3 = cross(p, c, a)
    has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
    has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
    return not (has_neg and has_pos)


def _is_ear(poly: list[list[float]], i: int) -> bool:
    """Return True if vertex i is an ear of the polygon."""
    n = len(poly)
    a = poly[(i - 1) % n]
    b = poly[i]
    c = poly[(i + 1) % n]
    cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if cross <= 0:
        return False
    for j in range(n):
        if j in {(i - 1) % n, i, (i + 1) % n}:
            continue
        if _in_triangle(poly[j], a, b, c):
            return False
    return True


def ear_cut_triangulation(poly: list[list[float]]) -> list[list[int]]:
    """
    Ear-cut triangulate a simple polygon (2D, XZ).

    返回 list of [i, j, k]，**索引指向传入的 poly 原始顶点顺序**（无论 CW/CCW）。

    Notes
    -----
    内部需要 CCW 才能做耳切。若传入是 CW，会先反转顶点数组——
    但**反转后必须把索引映射回原列表**，否则返回的三角形指向错误顶点。
    （这个 bug 曾存在：L 形 CW 输入剖出的三角形面积和 9.0，正确应为 5.0。）
    """
    n = len(poly)
    if n < 3:
        return []

    # 若为 CW，内部反转成 CCW；同时记录 → 原索引的映射
    flipped = bool(check_poly_clock(poly))
    if flipped:
        poly = poly[::-1]
        to_original = lambda i: n - 1 - i
    else:
        to_original = lambda i: i

    tris = []
    remaining = list(range(len(poly)))

    while len(remaining) > 3:
        found = False
        for idx in range(len(remaining)):
            local_poly = [poly[j] for j in remaining]
            if _is_ear(local_poly, idx):
                prev_i = remaining[(idx - 1) % len(remaining)]
                curr_i = remaining[idx]
                next_i = remaining[(idx + 1) % len(remaining)]
                tris.append([prev_i, curr_i, next_i])
                remaining.pop(idx)
                found = True
                break
        if not found:
            break

    if len(remaining) == 3:
        tris.append(remaining[:])

    # 索引映射回传入 poly 的原始顺序
    return [[to_original(i) for i in t] for t in tris]


def build_polygon_mesh(
    poly_3d: list[list[float]],
    normal: list[float],
) -> tuple[list[list[float]], list[list[int]]]:
    """
    Triangulate a 3D coplanar polygon (ear-cut on XZ or XY projection).
    Returns (vertices, faces) where faces are indices into vertices.
    normal determines which projection axis to drop for 2D ear-cut.
    """
    ax = max(range(3), key=lambda i: abs(normal[i]))
    if ax == 1:  # Y-up normal → project to XZ
        poly_2d = [[v[0], v[2]] for v in poly_3d]
    elif ax == 0:  # X normal → project to YZ
        poly_2d = [[v[1], v[2]] for v in poly_3d]
    else:  # Z normal → project to XY
        poly_2d = [[v[0], v[1]] for v in poly_3d]

    faces = ear_cut_triangulation(poly_2d)
    return poly_3d, faces
