# tests/tools/test_mesh.py
"""geometry 阶段 2D → 3D 拉伸工具测试（tools/geometry/extrude.py）。

覆盖：矩形/凹多边形的水平面与墙面、法线朝向、UV、退化输入、面积对账。
"""
import math

import pytest

from xasset.tools.geometry.extrude import (
    extrude_flat,
    extrude_polygon,
    extrude_wall,
    face_normal,
    quad_area,
    signed_area,
)

# 4m × 3m 矩形（CCW，与 understand 的米制坐标一致）
RECT = [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]
# L 形凹多边形：4×4 去掉右上 2×2，面积 12 m²
L_SHAPE = [(0.0, 0.0), (4.0, 0.0), (4.0, 2.0), (2.0, 2.0), (2.0, 4.0), (0.0, 4.0)]


def _tri_normals(mesh):
    """计算网格每个三角形按绕向得到的法线。"""
    return [
        face_normal(mesh["vertices"][i], mesh["vertices"][j], mesh["vertices"][k])
        for i, j, k in mesh["faces"]
    ]


def _approx_vec(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ── 符号面积 ──

def test_signed_area_ccw_positive():
    assert signed_area(RECT) == pytest.approx(12.0)


def test_signed_area_cw_negative():
    assert signed_area(list(reversed(RECT))) == pytest.approx(-12.0)


def test_signed_area_concave():
    assert signed_area(L_SHAPE) == pytest.approx(12.0)


# ── 水平面 ──

def test_extrude_flat_square_floor():
    mesh = extrude_flat(RECT, 0.0, up=True)
    assert len(mesh["vertices"]) == 4
    assert len(mesh["faces"]) == 2
    assert len(mesh["normals"]) == 4
    assert len(mesh["uvs"]) == 4
    # 顶点 (x, y, z)：y = 0
    assert mesh["vertices"][0] == pytest.approx((0.0, 0.0, 0.0))
    assert mesh["vertices"][1] == pytest.approx((4.0, 0.0, 0.0))
    assert mesh["vertices"][2] == pytest.approx((4.0, 0.0, 3.0))
    # 法线全部朝上
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in mesh["normals"])
    # 三角形绕向与法线一致
    for n in _tri_normals(mesh):
        assert n[1] == pytest.approx(1.0)
    # 面积 = 矩形面积
    assert quad_area(mesh["vertices"], mesh["faces"]) == pytest.approx(12.0)
    # UV：U=X，V=Z（世界单位）
    assert mesh["uvs"][0] == pytest.approx((0.0, 0.0))
    assert mesh["uvs"][2] == pytest.approx((4.0, 3.0))


def test_extrude_flat_ceiling_points_down():
    mesh = extrude_flat(RECT, 2.8, up=False)
    assert all(n == pytest.approx((0.0, -1.0, 0.0)) for n in mesh["normals"])
    for n in _tri_normals(mesh):
        assert n[1] == pytest.approx(-1.0)
    assert all(v[1] == pytest.approx(2.8) for v in mesh["vertices"])
    assert quad_area(mesh["vertices"], mesh["faces"]) == pytest.approx(12.0)


def test_extrude_flat_concave_polygon_area_preserved():
    mesh = extrude_flat(L_SHAPE, 0.0, up=True)
    assert len(mesh["vertices"]) == 6
    # 凹多边形必须由多块三角形铺满，且总面积 = 12
    assert len(mesh["faces"]) == 4
    assert quad_area(mesh["vertices"], mesh["faces"]) == pytest.approx(12.0)


def test_extrude_flat_cw_input_same_geometry():
    """CW 输入也要剖出正确的三角形（ear_cut 的 CW 缺陷由工具兜底）。"""
    ccw = extrude_flat(L_SHAPE, 0.0, up=True)
    cw = extrude_flat(list(reversed(L_SHAPE)), 1.0, up=True)
    assert quad_area(cw["vertices"], cw["faces"]) == pytest.approx(12.0)
    assert len(cw["faces"]) == len(ccw["faces"])
    assert all(n == pytest.approx((0.0, 1.0, 0.0)) for n in cw["normals"])


def test_extrude_flat_degenerate_inputs_empty():
    assert extrude_flat([], 0.0)["faces"] == []
    assert extrude_flat([(0.0, 0.0), (1.0, 0.0)], 0.0)["faces"] == []       # <3 点
    assert extrude_flat([(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)], 0.0)["faces"] == []  # 共线
    assert extrude_flat([(0.0, 0.0), (0.0, 0.0), (0.0, 0.0)], 0.0)["faces"] == []  # 重复点


# ── 墙面 ──

def test_extrude_wall_geometry():
    mesh = extrude_wall((0.0, 0.0), (4.0, 0.0), 0.0, 2.8)
    assert len(mesh["vertices"]) == 4
    assert len(mesh["normals"]) == 4
    assert len(mesh["uvs"]) == 4
    assert len(mesh["faces"]) == 2
    # 顶点：0=起点底，1=终点底，2=终点顶，3=起点顶
    assert mesh["vertices"][0] == pytest.approx((0.0, 0.0, 0.0))
    assert mesh["vertices"][1] == pytest.approx((4.0, 0.0, 0.0))
    assert mesh["vertices"][2] == pytest.approx((4.0, 2.8, 0.0))
    assert mesh["vertices"][3] == pytest.approx((0.0, 2.8, 0.0))


def test_extrude_wall_normal_points_outward():
    """CCW 矩形的底边（0,0)->(4,0)：房间内部在 +z 侧，外法线应为 −z。"""
    mesh = extrude_wall((0.0, 0.0), (4.0, 0.0), 0.0, 2.8)
    assert mesh["normals"][0] == pytest.approx((0.0, 0.0, -1.0))
    for n in _tri_normals(mesh):
        assert _approx_vec(n, (0.0, 0.0, -1.0))


def test_extrude_wall_normal_outward_all_four_edges():
    """四条边的法线分别朝外，且与面绕向一致。"""
    expected = {
        0: (0.0, 0.0, -1.0),   # 底边 → 外法线 −z
        1: (1.0, 0.0, 0.0),    # 右边 → 外法线 +x
        2: (0.0, 0.0, 1.0),    # 顶边 → 外法线 +z
        3: (-1.0, 0.0, 0.0),   # 左边 → 外法线 −x
    }
    for i in range(4):
        p0 = RECT[i]
        p1 = RECT[(i + 1) % 4]
        mesh = extrude_wall(p0, p1, 0.0, 2.8)
        assert mesh["normals"][0] == pytest.approx(expected[i])
        for n in _tri_normals(mesh):
            assert _approx_vec(n, expected[i])
        edge_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        assert quad_area(mesh["vertices"], mesh["faces"]) == pytest.approx(edge_len * 2.8)


def test_extrude_wall_diagonal_edge_normal_unit():
    """斜边：外法线为单位长度的水平向量。"""
    mesh = extrude_wall((0.0, 0.0), (3.0, 4.0), 0.0, 2.0)
    nx, ny, nz = mesh["normals"][0]
    assert abs(math.hypot(nx, nz) - 1.0) < 1e-9
    assert ny == 0.0
    for n in _tri_normals(mesh):
        assert _approx_vec(n, mesh["normals"][0])


def test_extrude_wall_uv_along_edge():
    """UV：U 沿边长（米），V 是高度（米）。"""
    mesh = extrude_wall((0.0, 0.0), (3.0, 4.0), 0.0, 2.5)  # 边长 5
    assert mesh["uvs"][0] == pytest.approx((0.0, 0.0))
    assert mesh["uvs"][1] == pytest.approx((5.0, 0.0))
    assert mesh["uvs"][2] == pytest.approx((5.0, 2.5))
    assert mesh["uvs"][3] == pytest.approx((0.0, 2.5))


def test_extrude_wall_degenerate_empty():
    assert extrude_wall((0.0, 0.0), (0.0, 0.0), 0.0, 2.0)["faces"] == []   # 零长边
    assert extrude_wall((0.0, 0.0), (1.0, 0.0), 2.0, 2.0)["faces"] == []   # 零高度
    assert extrude_wall((0.0, 0.0), (1.0, 0.0), 2.0, 1.0)["faces"] == []   # 反向


# ── 区域级：底面 + 顶面 + 全部墙 ──

def test_extrude_polygon_rect():
    out = extrude_polygon(RECT, 0.0, 2.8)
    assert len(out["walls"]) == 4
    assert quad_area(out["bottom"]["vertices"], out["bottom"]["faces"]) == pytest.approx(12.0)
    assert quad_area(out["top"]["vertices"], out["top"]["faces"]) == pytest.approx(12.0)
    # 底面朝下、顶面朝上
    for n in _tri_normals(out["bottom"]):
        assert n[1] == pytest.approx(-1.0)
    for n in _tri_normals(out["top"]):
        assert n[1] == pytest.approx(1.0)


def test_extrude_polygon_empty():
    out = extrude_polygon([], 0.0, 2.8)
    assert out["walls"] == []
    assert out["top"]["faces"] == []
    assert out["bottom"]["faces"] == []


# ── ear_cut 的 CW 索引映射回归 ──────────────────────────────────────────

def test_ear_cut_cw_indices_map_to_original_polygon():
    """**回归**：CW 输入的三角形索引必须指向传入的原始顶点顺序。

    历史 bug：内部反转为 CCW 后，索引指向反转后的数组，
    导致三角形面积和错误（L 形 CCW 5.0 被剖成 9.0）。
    """
    from xasset.tools.geometry.mesh import ear_cut_triangulation

    L = [[0, 0], [3, 0], [3, 1], [1, 1], [1, 3], [0, 3]]   # 面积 5 的 L 形
    L_cw = list(reversed(L))

    def tri_area(pts, tris):
        return sum(
            abs((pts[t[1]][0] - pts[t[0]][0]) * (pts[t[2]][1] - pts[t[0]][1])
                - (pts[t[2]][0] - pts[t[0]][0]) * (pts[t[1]][1] - pts[t[0]][1])) / 2
            for t in tris
        )

    # CCW 输入
    tris_ccw = ear_cut_triangulation(L)
    assert tri_area(L, tris_ccw) == pytest.approx(5.0)

    # CW 输入 —— 索引要指向 L_cw 本身
    tris_cw = ear_cut_triangulation(L_cw)
    assert tri_area(L_cw, tris_cw) == pytest.approx(5.0)
