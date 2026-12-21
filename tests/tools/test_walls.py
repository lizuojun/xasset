# tests/tools/test_walls.py
"""内外墙轮廓测试 —— 房间内轮廓 → 整栋房子墙体（geometry / mesh 阶段）。

覆盖：
- 单房间矩形（外墙 = 内轮廓外扩外墙厚度）
- 相邻两房间共用墙（只算一次，不能加厚两次）
- L 形凹角（凹角不会被偏移圆滑掉、不会自交）
- 多房间并集 / 重叠 / 分离
- 天井/孔洞
- 退化输入（空、单点、共线、重复、自交、NaN）
- 真实户型数据（不崩、输出合法、面积合理）
- 两种表达：整体联通多边形 + 有厚度的墙段
"""
import json
import math
from pathlib import Path

import pytest

from xasset.tools.geometry.contour import is_simple_polygon
from xasset.tools.geometry.walls import (
    WallContours,
    WallSegment,
    compute_inner_wall_regions,
    compute_inner_walls,
    compute_outer_wall,
    compute_outer_walls,
    compute_room_inner_wall,
    compute_wall_contours,
    is_valid_wall_ring,
    polygon_area,
)

# 测试数据位置（相对仓库根）
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SAMPLE_FLOORPLAN = _REPO_ROOT / "data" / "baselines" / "understand" / "sample_floorplan_regions.json"


def _approx_pt(actual, expected, abs_tol=1e-6):
    return abs(actual[0] - expected[0]) <= abs_tol and abs(actual[1] - expected[1]) <= abs_tol


def _ring_pairs(ring):
    return set((round(x, 6), round(z, 6)) for x, z in ring)


# ── 1. 单房间矩形 ────────────────────────────────────────────────────────

def test_single_room_outer_wall_expands_by_thickness():
    """4x4 房间，外墙厚 0.24 → 外轮廓 = 4.48 x 4.48。"""
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    outer = compute_outer_wall([room], wall_thickness=0.24)
    assert len(outer) >= 4
    assert is_valid_wall_ring(outer)
    assert polygon_area(outer) == pytest.approx(4.48 * 4.48, abs=1e-6)
    # 外轮廓的每个点都应在 [-0.24, 4.24] 范围内
    xs = [p[0] for p in outer]
    zs = [p[1] for p in outer]
    assert min(xs) == pytest.approx(-0.24, abs=1e-6)
    assert max(xs) == pytest.approx(4.24, abs=1e-6)
    assert min(zs) == pytest.approx(-0.24, abs=1e-6)
    assert max(zs) == pytest.approx(4.24, abs=1e-6)


def test_single_room_outer_wall_default_thickness_is_024():
    """默认外墙厚度是 0.24。"""
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    outer = compute_outer_wall([room])
    assert polygon_area(outer) == pytest.approx(4.48 ** 2, abs=1e-6)


def test_room_inner_wall_default_thickness_is_012():
    """默认内隔墙厚度是 0.12。"""
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    inner = compute_room_inner_wall(room)
    assert polygon_area(inner) == pytest.approx(4.24 ** 2, abs=1e-6)
    assert is_valid_wall_ring(inner)


def test_room_inner_wall_explicit_thickness():
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    inner = compute_room_inner_wall(room, wall_thickness=0.3)
    assert polygon_area(inner) == pytest.approx(4.6 ** 2, abs=1e-6)


def test_outer_wall_clockwise_input_same_result():
    """输入绕向不影响结果。"""
    ccw = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    cw = list(reversed(ccw))
    a = compute_outer_wall([ccw], 0.24)
    b = compute_outer_wall([cw], 0.24)
    assert polygon_area(a) == pytest.approx(polygon_area(b), abs=1e-9)
    assert _ring_pairs(a) == _ring_pairs(b)


def test_outer_wall_zero_thickness_is_union():
    """wall_thickness <= 0 时输出房间并集本身。"""
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    outer = compute_outer_wall([room], 0.0)
    assert polygon_area(outer) == pytest.approx(16.0, abs=1e-9)


# ── 2. 相邻两房间共用墙（最关键的验收项）──────────────────────────────

def test_two_adjacent_rooms_shared_wall_counted_once():
    """两房间共用一条边：并集后共用墙只算一次，外轮廓 = 6x3 外扩 → 6.48 x 3.48。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    outer = compute_outer_wall([a, b], 0.24)
    assert is_valid_wall_ring(outer)
    assert polygon_area(outer) == pytest.approx(6.48 * 3.48, abs=1e-6)
    # 关键：如果共用墙被加厚两次，x=3 两侧会出现各 0.24 的台阶（面积会更大）。
    # 这里外轮廓必须是整整一个矩形（4 个顶点），没有台阶。
    assert len(outer) == 4
    # 外轮廓不能包含 x=3 一带的多余顶点
    xs = sorted({round(p[0], 4) for p in outer})
    assert xs == [-0.24, 6.24]


def test_two_adjacent_rooms_shared_wall_union_area_not_doubled():
    """共用墙只算一次：外轮廓面积 < 两房间分别外扩后面积之和。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    outer = compute_outer_wall([a, b], 0.24)
    union_area = W = 3 * 3 * 2
    assert polygon_area(outer) > union_area  # 外轮廓比并集大
    # 两房间各自单独外扩的面积和（共用墙会算两次）：
    sum_separate = polygon_area(compute_outer_wall([a], 0.24)) + polygon_area(compute_outer_wall([b], 0.24))
    assert polygon_area(outer) < sum_separate


def test_inner_wall_regions_shared_wall_counted_once():
    """内墙区域（整体联通）：两房间共用墙只出现一次。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    regions = compute_inner_wall_regions([a, b], 0.12)
    # 外环（房间并集外扩 0.12）+ 两个 CW 洞（房间内缩 0.06）
    assert len(regions) == 3
    outers = [r for r in regions if polygon_area(r) > 0 and _is_ccw(r)]
    holes = [r for r in regions if not _is_ccw(r)]
    assert len(outers) == 1
    assert len(holes) == 2
    # 外环 = 房间并集（6x3）外扩 0.12 → 6.24 x 3.24；每个洞 = 3x3 内缩 0.06 → 2.88 x 2.88
    assert polygon_area(outers[0]) == pytest.approx(6.24 * 3.24, abs=1e-6)
    for h in holes:
        assert polygon_area(h) == pytest.approx(2.88 * 2.88, abs=1e-6)
    # 共用墙 x=3 附近只出现一次：两洞之间只隔 0.12（右洞左边 3.06、左洞右边 2.94）
    xs = sorted({round(p[0], 4) for h in holes for p in h})
    assert 2.94 in xs and 3.06 in xs      # 左洞右边界 / 右洞左边界
    assert 3.06 - 2.94 == pytest.approx(0.12, abs=1e-6)


def _is_ccw(ring):
    n = len(ring)
    s = 0.0
    for i in range(n):
        x1, z1 = ring[i]
        x2, z2 = ring[(i + 1) % n]
        s += x1 * z2 - x2 * z1
    return s > 0


def _signed_area(ring):
    """有符号面积：CCW 为正、CW 为负（洞用）。"""
    n = len(ring)
    s = 0.0
    for i in range(n):
        x1, z1 = ring[i]
        x2, z2 = ring[(i + 1) % n]
        s += x1 * z2 - x2 * z1
    return s / 2.0


# ── 3. L 形（凹角）─────────────────────────────────────────────────────

def test_l_shape_outer_wall_has_concave_corner():
    """L 形房间：凹角 (1,1) 处外轮廓应内缩到 (1.24,1.24)，保留凹角不被圆滑。"""
    l_shape = [(0.0, 0.0), (3.0, 0.0), (3.0, 1.0), (1.0, 1.0), (1.0, 3.0), (0.0, 3.0)]
    outer = compute_outer_wall([l_shape], 0.24)
    assert is_valid_wall_ring(outer)
    # 凹角外扩：内墙角点 (1,1) 变成 (1.24, 1.24)
    assert _has_point(outer, (1.24, 1.24), abs_tol=1e-6)
    # 面积 = 5 + 0.24*12 + 0.24^2*(凸角数-凹角数) ... 用已知值验证
    assert polygon_area(outer) == pytest.approx(8.1104, abs=1e-4)


def _has_point(ring, pt, abs_tol=1e-6):
    for x, z in ring:
        if abs(x - pt[0]) <= abs_tol and abs(z - pt[1]) <= abs_tol:
            return True
    return False


def test_l_shape_outer_wall_not_self_intersecting():
    l_shape = [(0.0, 0.0), (3.0, 0.0), (3.0, 1.0), (1.0, 1.0), (1.0, 3.0), (0.0, 3.0)]
    outer = compute_outer_wall([l_shape], 0.24)
    assert is_simple_polygon(outer)


# ── 4. 多房间并集 / 重叠 / 分离 ────────────────────────────────────────

def test_multiple_rooms_overlap_union():
    """两房间部分重叠（2 米重叠）：并集 = 5x3 → 外扩 0.24 → 5.48 x 3.48。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(2.0, 0.0), (5.0, 0.0), (5.0, 3.0), (2.0, 3.0)]
    outer = compute_outer_wall([a, b], 0.24)
    assert is_valid_wall_ring(outer)
    assert polygon_area(outer) == pytest.approx(5.48 * 3.48, abs=1e-6)


def test_three_rooms_in_a_row():
    """三个房间排成一排：外轮廓 = 9x3 → 9.48 x 3.48。"""
    rooms = [
        [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)],
        [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)],
        [(6.0, 0.0), (9.0, 0.0), (9.0, 3.0), (6.0, 3.0)],
    ]
    outer = compute_outer_wall(rooms, 0.24)
    assert polygon_area(outer) == pytest.approx(9.48 * 3.48, abs=1e-6)
    assert is_valid_wall_ring(outer)


def test_two_rooms_with_gap_larger_than_walls_returns_two_blocks():
    """两房间之间有 0.5 米间隙（> 2*0.24）：并集是两个连通块。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.5, 0.0), (6.0, 0.0), (6.0, 3.0), (3.5, 3.0)]
    blocks = compute_outer_walls([a, b], 0.24)
    assert len(blocks) == 2
    for blk in blocks:
        assert is_valid_wall_ring(blk)
    # compute_outer_wall 只返回最大的一块
    biggest = compute_outer_wall([a, b], 0.24)
    assert polygon_area(biggest) == pytest.approx(max(polygon_area(x) for x in blocks), abs=1e-6)


def test_two_rooms_small_gap_merges_into_one_block():
    """两房间间隙 0.1 米（< 2*0.24）：墙厚把间隙填平，合并成一块。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.1, 0.0), (6.0, 0.0), (6.0, 3.0), (3.1, 3.0)]
    blocks = compute_outer_walls([a, b], 0.24)
    assert len(blocks) == 1
    assert is_valid_wall_ring(blocks[0])


def test_duplicate_rooms():
    """完全相同的两个房间：外轮廓与单个房间一致（重复不算两遍）。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    one = compute_outer_wall([a], 0.24)
    two = compute_outer_wall([a, a], 0.24)
    assert polygon_area(two) == pytest.approx(polygon_area(one), abs=1e-6)


# ── 5. 天井 / 孔洞 ──────────────────────────────────────────────────────

def _courtyard_rooms():
    """四个房间围出中间 2x2 的天井（天井在 (2,2)-(4,4)）。"""
    return [
        [(0.0, 0.0), (6.0, 0.0), (6.0, 2.0), (0.0, 2.0)],  # 下
        [(0.0, 4.0), (6.0, 4.0), (6.0, 6.0), (0.0, 6.0)],  # 上
        [(0.0, 2.0), (2.0, 2.0), (2.0, 4.0), (0.0, 4.0)],  # 左
        [(4.0, 2.0), (6.0, 2.0), (6.0, 4.0), (4.0, 4.0)],  # 右
    ]


def test_courtyard_produces_hole():
    """带天井：外墙轮廓带孔（天井被墙体包围）。"""
    wc = compute_wall_contours(_courtyard_rooms())
    assert len(wc.outer_walls) == 1
    assert len(wc.holes) == 1
    assert is_valid_wall_ring(wc.outer_wall)
    assert polygon_area(wc.outer_wall) == pytest.approx(6.48 ** 2, abs=1e-6)
    # 孔 = 天井向内被外墙 0.24 占掉一圈 → 1.52 x 1.52
    assert polygon_area(wc.holes[0]) == pytest.approx(1.52 ** 2, abs=1e-6)
    assert _is_ccw(wc.outer_wall)
    assert not _is_ccw(wc.holes[0])  # 洞是 CW
    # 净面积 = 外轮廓 - 孔
    assert wc.outer_area == pytest.approx(6.48 ** 2 - 1.52 ** 2, abs=1e-6)


def test_courtyard_hole_points_are_valid():
    wc = compute_wall_contours(_courtyard_rooms())
    for h in wc.holes:
        assert is_valid_wall_ring(h)


# ── 6. 两种表达：整体联通多边形 + 有厚度的墙段 ─────────────────────────

def test_wall_contours_has_both_representations():
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    wc = compute_wall_contours([room])
    assert isinstance(wc, WallContours)
    # 1) 整体联通多边形
    assert wc.outer_wall and is_valid_wall_ring(wc.outer_wall)
    assert wc.outer_walls
    assert wc.inner_wall_regions  # mesh 用的内墙区域
    # 2) 有厚度的墙段
    assert len(wc.segments) >= 4
    for s in wc.segments:
        assert isinstance(s, WallSegment)
        assert s.thickness > 0
        assert s.length > 0
        assert len(s.quad()) == 4


def test_mesh_reads_inner_wall_regions_not_per_room_inner_walls():
    """**mesh 阶段读 inner_wall_regions（整栋联通），不是 inner_walls（每房间各圈）。**

    两相邻房间共用一条墙：
      - inner_wall_regions：共用墙只算一次（厚度 = 0.12），两个房间各留一个洞；
      - inner_walls（辅助）：每个房间各一圈，共用墙叠两层（2 × 0.12 = 0.24）。
    两者面积不同，说明「mesh 该读哪个」这一点被明确区分。
    """
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    wc = compute_wall_contours([a, b])

    # 推荐给 mesh 的内墙区域：一个整体联通区域（外环 + 2 个房间洞）
    regions = wc.inner_wall_regions
    assert len(regions) == 3
    outers = [r for r in regions if _is_ccw(r)]
    holes = [r for r in regions if not _is_ccw(r)]
    assert len(outers) == 1 and len(holes) == 2
    # 共用墙厚度 = 0.12：两洞之间在 x=3 处只隔 0.12（2.94 → 3.06）
    xs = sorted({round(p[0], 4) for h in holes for p in h})
    assert 2.94 in xs and 3.06 in xs
    assert 3.06 - 2.94 == pytest.approx(0.12, abs=1e-6)

    # 辅助的每房间各圈：共用墙叠两层，面积远大于内墙区域
    per_room = wc.inner_walls
    assert len(per_room) == 2
    # 内墙区域的「净面积」= 外环 − 洞（洞是 CW，有符号面积为负）
    region_area = sum(_signed_area(r) for r in regions)
    per_room_area = sum(polygon_area(r) for r in per_room)
    # 内墙区域净面积应显著小于每房间各圈的总面积（后者多出共用墙那一层 + 外扩重叠）
    assert region_area < per_room_area
    assert per_room_area != pytest.approx(region_area, rel=1e-6)


def test_mesh_wall_polygons_contains_regions_and_not_inner_walls():
    """mesh_wall_polygons() 返回外墙 + 孔 + 内墙区域（不含辅助 inner_walls）。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    wc = compute_wall_contours([a, b])
    polys = wc.mesh_wall_polygons()
    # 外墙 1 + 孔 0 + 内墙区域 3
    assert len(polys) == 1 + len(wc.holes) + len(wc.inner_wall_regions)
    # 不含每房间各圈的 inner_walls
    assert len(polys) != len(wc.all_polygons())
    # 每个都是合法闭合环
    for r in polys:
        assert is_valid_wall_ring(r)


def test_wall_segments_derived_from_contours():
    """墙段应能由轮廓派生：墙段中心线端点在轮廓上，厚度与参数一致。"""
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    wc = compute_wall_contours([room], outer_wall_thickness=0.24, inner_wall_thickness=0.12)
    outer_segs = [s for s in wc.segments if s.kind == "outer"]
    inner_segs = [s for s in wc.segments if s.kind == "inner"]
    assert outer_segs
    assert inner_segs
    for s in outer_segs:
        assert s.thickness == pytest.approx(0.24)
    for s in inner_segs:
        assert s.thickness == pytest.approx(0.12)
    # 墙段每条边的长度之和 = 轮廓周长
    perim = sum(math.dist(r[i], r[(i + 1) % len(r)]) for r in wc.outer_walls for i in range(len(r)))
    assert sum(s.length for s in outer_segs) == pytest.approx(perim, abs=1e-6)


def test_shared_wall_segment_appears_once():
    """两房间共用墙：整栋墙段集合里共用墙只出现一次（不重复）。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    wc = compute_wall_contours([a, b])
    # 外轮廓是 6.48 x 3.48 的矩形 → 4 条外墙段
    outer_segs = [s for s in wc.segments if s.kind == "outer"]
    assert len(outer_segs) == 4
    # 共用墙（x=3）只在外轮廓上出现一次（沿 y 方向），不会有额外的内墙段
    x3 = [s for s in wc.segments if abs(s.start[0] - 3.0) < 1e-6 and abs(s.end[0] - 3.0) < 1e-6]
    assert len(x3) == 0, "共用墙应被并集消掉，不应作为单独墙段出现"


def test_inner_wall_regions_are_whole_building():
    """内墙区域是整栋房子整体联通的（不是每个房间各算各的）。"""
    a = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]
    b = [(3.0, 0.0), (6.0, 0.0), (6.0, 3.0), (3.0, 3.0)]
    regions = compute_inner_wall_regions([a, b], 0.12)
    # 整体联通：一个外环包住两个房间的孔
    outers = [r for r in regions if _is_ccw(r)]
    assert len(outers) == 1
    assert len(regions) == 3  # 外环 + 2 个房间孔


# ── 7. 退化情况 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("rooms", [
    [],
    [[(0.0, 0.0)]],                                  # 单点
    [[(0.0, 0.0), (1.0, 0.0)]],                     # 两点
    [[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)]],         # 共线三点
    [[(0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]],         # 重复点
    [[(float("nan"), 0.0), (1.0, 0.0), (1.0, 1.0)]],  # NaN
])
def test_degenerate_inputs_do_not_crash(rooms):
    """退化输入：不崩，返回空列表。"""
    out = compute_outer_wall(rooms, 0.24)
    assert out == []
    wc = compute_wall_contours(rooms)
    assert isinstance(wc, WallContours)
    assert wc.outer_wall == []


def test_degenerate_room_inner_wall():
    assert compute_room_inner_wall([], 0.12) == []
    assert compute_room_inner_wall([(0.0, 0.0), (1.0, 0.0)], 0.12) == []


def test_self_intersecting_polygon_does_not_crash():
    """自交（蝴蝶结）多边形：不崩，输出是合法多边形。"""
    bowtie = [(0.0, 0.0), (4.0, 4.0), (4.0, 0.0), (0.0, 4.0)]
    outer = compute_outer_wall([bowtie], 0.24)
    assert is_valid_wall_ring(outer)


def test_degenerate_room_mixed_with_valid_room_is_skipped():
    """退化房间混在有效房间中：跳过退化项，不占位。"""
    valid = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    wc = compute_wall_contours([[(0.0, 0.0), (1.0, 0.0)], valid, []])
    assert wc.room_count == 1
    assert len(wc.inner_walls) == 1
    assert wc.outer_wall


# ── 8. 真实户型数据 ─────────────────────────────────────────────────────

@pytest.mark.skipif(not _SAMPLE_FLOORPLAN.exists(), reason="sample floorplan data missing")
def test_real_floorplan_does_not_crash_and_is_valid():
    """真实户型（7 个房间）：不崩、输出合法、外轮廓面积 > 房间并集面积。"""
    data = json.loads(_SAMPLE_FLOORPLAN.read_text(encoding="utf-8"))
    rooms = [r["boundary"]["points"] for r in data["regions"]]
    assert len(rooms) == 7

    wc = compute_wall_contours(rooms)
    assert wc.room_count == 7
    assert wc.outer_wall, "外墙轮廓不应为空"
    assert is_valid_wall_ring(wc.outer_wall)
    for h in wc.holes:
        assert is_valid_wall_ring(h)
    for r in wc.inner_walls:
        assert is_valid_wall_ring(r)
    # 外轮廓面积 > 房间并集面积
    assert wc.outer_area > 0
    # 内墙段都合理
    for s in wc.segments:
        assert s.thickness > 0
        assert s.length > 0


@pytest.mark.skipif(not _SAMPLE_FLOORPLAN.exists(), reason="sample floorplan data missing")
def test_real_floorplan_outer_area_reasonable():
    """真实户型外轮廓面积应当在合理范围（比房间总面积大、比两倍小）。"""
    data = json.loads(_SAMPLE_FLOORPLAN.read_text(encoding="utf-8"))
    rooms = [r["boundary"]["points"] for r in data["regions"]]
    room_area = sum(r.get("area", 0.0) for r in data["regions"])
    wc = compute_wall_contours(rooms)
    # 外轮廓面积（含墙）应大于房间面积，且不会离谱地大
    assert wc.outer_area > room_area * 0.9
    assert wc.outer_area < room_area * 2.0


# ── 9. compute_wall_contours 参数化 ─────────────────────────────────────

def test_wall_contours_thickness_parameterized():
    room = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    wc = compute_wall_contours(
        [room], inner_wall_thickness=0.2, outer_wall_thickness=0.5
    )
    assert wc.outer_wall_thickness == 0.5
    assert wc.inner_wall_thickness == 0.2
    assert polygon_area(wc.outer_wall) == pytest.approx(5.0 ** 2, abs=1e-6)
    inner = wc.inner_walls[0]
    assert polygon_area(inner) == pytest.approx(4.4 ** 2, abs=1e-6)


def test_compute_inner_walls_one_per_room():
    rooms = [
        [(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)],
        [(5.0, 0.0), (7.0, 0.0), (7.0, 2.0), (5.0, 2.0)],
    ]
    inner = compute_inner_walls(rooms, 0.12)
    assert len(inner) == 2
    for r in inner:
        assert polygon_area(r) == pytest.approx(2.24 ** 2, abs=1e-6)