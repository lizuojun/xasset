# xasset/pipeline/stages/understand/corrections.py
"""用户纠正解析 —— 「最高级大脑」的自然语言 → 结构化修正。

## 为什么需要它

`pipeline/technique.py` 的 `Intervention` 已经允许用户在任意介入点说一句
话（"region_2 是 kitchen"、"那块最大的其实是客厅"），
但**自然语言本身不能直接改结果**：
用户说的是"第二间"、"那块大的"、"厨房那块"这种**指代**，
不是我们的 `region_0` 这种 id。

所以正确的链路是：

```
自然语言指令 → LLM 理解（对上号 + 归一类型）→ StructuredCorrection → 应用
```

本模块负责前两步（解析 + 归一化），`SceneUnderstandStage` 负责应用。

## 设计要点

| 要点 | 怎么做 | 为什么 |
|------|--------|--------|
| 目标对上号 | 让 LLM **看全部区域的描述**（id / 类型 / 面积 / 位置）后选一个 | 用户说"那块最大的"时，LLM 能结合面积判断 |
| 类型归一化 | 用 `scene.json` 的词表把"厨房 → kitchen"，**拒绝词表外的值** | 不瞎猜、不污染契约 |
| 降级 | LLM 不可用 / 调用失败 / 输出无法解析 → 返回 `None` | 原有结果保留，不阻断整个流程 |
| 显式指代 | 用户自己写了 `region_2` → 直接对上，不走 LLM | 省一次调用，也防 LLM 认错 |

## 不是 LLM 的活

- 几何（轮廓 / 面积 / 高度）：手（`tools/geometry`）负责，本模块**不碰**
- 契约字段：只改现有字段的**取值**（如 `region_type`），不新增/不改结构
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from xasset.pipeline.stages.understand.multimodal import (
    _TYPE_MAP,
    _extract_json,
)
from xasset.scene.config import SceneConfig


# ── 结构 ────────────────────────────────────────────────────────────────

@dataclass
class StructuredCorrection:
    """一条被 LLM 理解过的用户纠正 —— 可以直接应用到 understand 产物上。

    Attributes
    ----------
    target:
        对上的区域 id（如 ``"region_2"``）。没对上 / 无法确定时为 ``None``。
    operation:
        要做什么。当前只支持 ``"set_type"``（改区域类型）。
    value:
        改成什么 —— 归一化后的 region_type 词表值（如 ``"kitchen"``）。
    instruction:
        用户的原话（保留，便于追溯）。
    reason:
        LLM 给出的理由（自然语言，不参与逻辑）。
    """

    target: str | None = None
    operation: str = "set_type"
    value: str = ""
    instruction: str = ""
    reason: str = ""
    attrs: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """是否是一条可应用的纠正（有目标、有操作、有合法取值）。"""
        return bool(self.target and self.operation == "set_type" and self.value)

    def __repr__(self) -> str:
        return (
            f"StructuredCorrection({self.target!r}, "
            f"{self.operation}={self.value!r})"
        )


# ── 提示词 ──────────────────────────────────────────────────────────────

CORRECTION_SYSTEM_PROMPT = """你是一个建筑图纸标注的纠正助手。

用户看到自动识别出的区域后，会用自然语言指出哪里错了（"这块是厨房"、
"第二间应该是卧室"、"那块最大的其实是客厅"）。
你的任务：把这句话**解析成一条结构化指令**。

规则：
1. **目标必须从给出的区域列表里选**，不要发明新的 id。
   用户说"那块最大的"时看面积；说"第二间"时按列表顺序；
   说"厨房那块"时看当前类型。
2. **区域类型只能用给定的词表值**（如 kitchen / living_room）。
   用户说中文名（"厨房"）或英文（"kitchen"）都要归一成词表值。
3. 用户说"这块划得不对"这类**没有给类型**的话：
   operation 用 "set_type"，value 留空字符串 ""。
4. 完全对不上号 / 听不懂：target 给 null，并在 reason 里说明。
5. 只输出 JSON，不要其它内容。"""

CORRECTION_USER_PROMPT = """现有区域（共 {count} 个）：
{region_list}

注意：{area_note}

可用的区域类型词表：{vocabulary}

用户的纠正：「{instruction}」

按以下 JSON 格式回答（只输出 JSON）：
{{
  "target": "region_0",
  "operation": "set_type",
  "value": "kitchen",
  "reason": "用户指出..."
}}"""


# ── 描述区域 ────────────────────────────────────────────────────────────

def describe_regions(regions: list, *, area_unit: str = "m²") -> str:
    """把区域列表压成给 LLM 看的简短描述。

    每行：id、当前类型（或"未标注"）、面积、大致方位。
    方位用中文直觉词（左上 / 中央 / 右下…），LLM 比数字更认这个。

    容忍三种区域形态：`SceneRegion`（`region_id/region_type/area/boundary`）、
    `RegionView`（见下，mask 视图）、以及同名键的普通 dict。

    参数
    ----
    area_unit:
        面积单位（写进描述里）。mask 视图只有像素数，传 ``"像素"``
        —— 让 LLM 知道那是**相对大小**而不是平方米（否则会拿它和用户说的
        "19m²" 对不上）。
    """
    if not regions:
        return "(没有任何区域)"

    bounds = _bounds_of(regions)
    lines = []
    for r in regions:
        rid = _get(r, "region_id", "?")
        rtype = _get(r, "region_type", "") or "(未标注)"
        area = _get(r, "area", 0) or 0
        pos = _position_hint(_center_of(r), bounds)
        lines.append(
            f"- {rid}: 类型={rtype}, 面积 {float(area):.1f}{area_unit}, 位置={pos}"
        )
    return "\n".join(lines)


def _get(region: Any, key: str, default: Any = None) -> Any:
    """取字段：兼容对象属性与 dict 两种形态。"""
    if isinstance(region, dict):
        return region.get(key, default)
    return getattr(region, key, default)


class RegionView:
    """给 LLM 看的区域描述视图 —— 把 mask 的像素信息包成"像 SceneRegion"。

    mask 只有 `pixel_area` 和归一化中心（没有米制面积 / 轮廓），
    但 LLM 只需要 id、类型、相对面积、方位就能对上"那块最大的"。
    """

    def __init__(
        self,
        region_id: str,
        *,
        region_type: str = "",
        area: float = 0.0,
        center: tuple[float, float] = (0.5, 0.5),
    ) -> None:
        self.region_id = region_id
        self.region_type = region_type
        self.area = area
        #: 归一化中心（x 向右、z 向上），0~1
        self.center = center

    def __repr__(self) -> str:
        return f"RegionView({self.region_id}, area={self.area}, center={self.center})"


def _bounds_of(regions: list) -> tuple[float, float, float, float] | None:
    """所有区域的包围盒 (x0, x1, z0, z1)。没有可用的点 → None。

    容忍三种区域形态：
    - `SceneRegion`：轮廓在 `boundary.points`
    - `corrections.RegionView`：中心在 `.center`
    - 普通 dict：`boundary.points` 或 `attrs["center"]`
    """
    xs: list[float] = []
    zs: list[float] = []
    for r in regions:
        for x, z in _points_of(r):
            xs.append(x)
            zs.append(z)
        center = _center_of(r)
        if center is not None and not list(_points_of(r)):
            # 只有中心没有轮廓（mask 视图）→ 用中心当包围盒的贡献
            xs.append(center[0])
            zs.append(center[1])
    if not xs:
        return None
    return min(xs), max(xs), min(zs), max(zs)


def _points_of(region: Any) -> list[tuple[float, float]]:
    """取区域的轮廓点（SceneRegion 或 dict 两种形态）。"""
    if isinstance(region, dict):
        boundary = region.get("boundary")
        pts = getattr(boundary, "points", None) if boundary is not None else None
        if pts is None and isinstance(boundary, dict):
            pts = boundary.get("points")
        return [(float(p[0]), float(p[1])) for p in (pts or [])]
    pts = getattr(getattr(region, "boundary", None), "points", None) or []
    return [(float(p[0]), float(p[1])) for p in pts]


def _center_of(region: Any) -> tuple[float, float] | None:
    """取区域的中心点。

    区域可能是 `SceneRegion`（轮廓在 `boundary.points` 里），
    也可能是 `_Sketch` 的 mask 描述视图（中心放在 `attrs["center"]` /
    直接是 `.center`），还可能是普通 dict。
    """
    if isinstance(region, dict):
        b = region.get("boundary")
        pts = getattr(b, "points", None) if b is not None else None
        if pts is None and isinstance(b, dict):
            pts = b.get("points")
        if pts:
            return (
                sum(float(p[0]) for p in pts) / len(pts),
                sum(float(p[1]) for p in pts) / len(pts),
            )
        c = region.get("center")
        if c and len(c) == 2:
            return float(c[0]), float(c[1])
        return None

    pts = _points_of(region)
    if pts:
        return (
            sum(p[0] for p in pts) / len(pts),
            sum(p[1] for p in pts) / len(pts),
        )
    c = getattr(region, "center", None)
    if c and len(c) == 2:
        return float(c[0]), float(c[1])
    c = (getattr(region, "attrs", None) or {}).get("center")
    if c and len(c) == 2:
        return float(c[0]), float(c[1])
    return None


def _position_hint(center: tuple[float, float] | None, bounds: tuple | None) -> str:
    """区域的方位提示 —— 相对全部区域包围盒的九宫格方位。"""
    if center is None or bounds is None:
        return "未知"

    cx, cz = center
    x0, x1, z0, z1 = bounds
    w = max(x1 - x0, 1e-6)
    h = max(z1 - z0, 1e-6)
    nx = (cx - x0) / w
    nz = (cz - z0) / h

    # x 向右、z 向上（米制坐标系，原点在整图左下角）
    horiz = "左" if nx < 1 / 3 else ("右" if nx > 2 / 3 else "")
    vert = "下" if nz < 1 / 3 else ("上" if nz > 2 / 3 else "")
    if not horiz and not vert:
        return "中央"
    return vert + horiz


def vocabulary_of(scene_config: SceneConfig | None) -> list[str]:
    """场景的 region_type 词表（来自 scene.json；没配就退回内置常见词）。"""
    if scene_config is not None:
        names = scene_config.region_type_names()
        if names:
            return names
    return sorted(set(_TYPE_MAP.values()))


# ── 显式指代 ────────────────────────────────────────────────────────────

_REGION_ID_RE = re.compile(r"(?:region|room)[_\-\s]?(\d+)", re.IGNORECASE)


def _explicit_region_id(instruction: str, regions: list) -> str | None:
    """指令里如果直接写了 ``region_2`` / ``room_2``，就认它。

    只在**这个 id 真实存在**时才认 —— 写错 id 时交给 LLM 兜底，
    不要拿一条不存在的 id 去改结果。
    """
    known = {str(_get(r, "region_id", "")) for r in regions}
    for m in _REGION_ID_RE.finditer(instruction or ""):
        rid = f"region_{int(m.group(1))}"
        if rid in known:
            return rid
    return None


# ── 类型归一化 ──────────────────────────────────────────────────────────

def normalize_region_type(
    raw: str,
    scene_config: SceneConfig | None = None,
) -> str:
    """把 LLM / 用户给的区域类型名归一化成词表值。

    归一化不了返回空字符串 —— **不要瞎猜**（宁可保留原类型，
    也不要把"奇怪的空间"写进 region_type 污染下游）。

    容忍的写法：中文（客厅）、英文词表值（living_room）、大小写差异、
    "改成 kitchen" 这种带前后缀的。
    """
    if not raw:
        return ""

    vocab = vocabulary_of(scene_config)
    vocab_set = set(vocab)

    text = str(raw).strip().strip("`'\"“”‘’ ")

    # 1. 直接就是词表值（容忍大小写 / 连字符 / 空格）
    cand = text.lower().replace("-", "_").replace(" ", "_")
    if cand in vocab_set:
        return cand

    # 2. 英文词表值嵌在句子里（"改成 kitchen"）—— 容忍连字符/空格/大小写
    #    注意抽出来要比：用户可能写 "改成 Living-Room"
    lowered = text.lower()
    for name in sorted(vocab_set, key=len, reverse=True):
        # 词表值用 _ 连接；用户可能写连字符、空格或直接粘连（"改为kitchen"）
        pattern = name.lower().replace("_", r"[_\-\s]?")
        if re.search(
            rf"(?<![a-z_]){pattern}(?![a-z_])",
            lowered,
        ):
            return name

    # 3. 中文显示名 → 词表值（scene.json 的 display_name + 内置词表兜底）
    mapping: dict[str, str] = {}
    if scene_config is not None:
        for name in vocab_set:
            display = scene_config.display_name_of(name)
            if display and display != name:
                mapping[display] = name
    # 内置词表只作为补充（且只接受在场景词表里存在的值）
    for cn, en in _TYPE_MAP.items():
        if en in vocab_set:
            mapping.setdefault(cn, en)

    if text in mapping:
        return mapping[text]

    # 4. 模糊匹配（"小卧室" → bedroom）—— 长词优先，避免"客厅"抢了"客餐厅"
    for cn in sorted(mapping, key=len, reverse=True):
        if cn in text:
            return mapping[cn]

    return ""


# ── 解析 LLM 输出 ───────────────────────────────────────────────────────

def parse_correction_response(
    text: str,
    instruction: str = "",
    regions: list | None = None,
    scene_config: SceneConfig | None = None,
) -> StructuredCorrection | None:
    """把 LLM 的 JSON 输出解析成 `StructuredCorrection`。

    解析不了 / 取值不合法 → 返回 ``None``（调用方据此保留原结果）。
    """
    raw = _extract_json(text or "")
    if raw is None:
        return None

    operation = str(raw.get("operation", "set_type") or "set_type").strip().lower()
    if operation not in ("set_type",):
        # 其它操作（改几何 / 删除…）不在本模块能力边界内 → 不应用
        return None

    target = raw.get("target")
    if target is None:
        target = raw.get("region_id")
    target = str(target).strip() if target is not None else ""

    # 目标必须是真实存在的区域 id（防 LLM 幻觉出一个不存在的 id）
    if regions is not None and target:
        known = {str(_get(r, "region_id", "")) for r in regions}
        if target not in known:
            return None

    value = normalize_region_type(
        str(raw.get("value", "") or raw.get("region_type", "") or ""),
        scene_config,
    )

    return StructuredCorrection(
        target=target or None,
        operation="set_type",
        value=value,
        instruction=instruction,
        reason=str(raw.get("reason", "") or ""),
    )


# ── 主入口 ──────────────────────────────────────────────────────────────

def parse_correction(
    instruction: str,
    regions: list,
    *,
    scene_type: str = "house",
    scene_config: SceneConfig | None = None,
    target_id: str | None = None,
) -> StructuredCorrection | None:
    """把用户的自然语言纠正解析成结构化指令。

    参数
    ----
    instruction:
        用户原话（"region_2 是厨房"、"那块最大的其实是客厅"）。
    regions:
        当前区域列表（有 region_id / region_type / area / boundary）。
    scene_type / scene_config:
        决定 region_type 词表（来自 scene.json，不硬编码）。
    target_id:
        调用方已经明确指定了目标（如 ``Intervention.target_id``）时传入。

    返回
    ----
    StructuredCorrection | None
        LLM 不可用 / 调用失败 / 解析不了 → ``None``。
        **不抛异常** —— 用户纠正失败不应让整条流程崩。

    策略
    ----
    1. 目标明确（``target_id`` 或指令里直接写了 ``region_2``）→ 不调 LLM，
       只用本地词表归一化"改成什么类型"；
    2. 否则 → 让 LLM 看全部区域描述，对上号 + 归一类型。
    """
    instruction = str(instruction or "").strip()
    if not instruction or not regions:
        return None

    if scene_config is None:
        try:
            from xasset.scene.config import load_scene_config

            scene_config = load_scene_config(scene_type)
        except Exception:
            scene_config = None

    # ── 1. 目标明确：不走 LLM，直接本地归一化类型 ──
    explicit = target_id or _explicit_region_id(instruction, regions)
    if explicit:
        value = normalize_region_type(instruction, scene_config)
        if value:
            return StructuredCorrection(
                target=explicit,
                operation="set_type",
                value=value,
                instruction=instruction,
                reason="(显式目标，本地归一化类型)",
            )
        # 目标明确但类型认不出来 → 还是问一下 LLM（可能用户说的是别的说法）

    # ── 2. 让 LLM 理解 ──
    text = _ask_llm(instruction, regions, scene_config=scene_config)
    if text is None:
        return None

    correction = parse_correction_response(
        text,
        instruction=instruction,
        regions=regions,
        scene_config=scene_config,
    )
    if correction is None:
        return None

    # 调用方给了 target_id 时，以它为准（明确指定，别被 LLM 改）
    if target_id:
        correction.target = target_id
    return correction


def _ask_llm(
    instruction: str,
    regions: list,
    *,
    scene_config: SceneConfig | None = None,
) -> str | None:
    """调 LLM 理解用户纠正。失败返回 None（由调用方降级）。"""
    from xasset.llm import (
        CapabilityMismatch,
        LLMError,
        LLMRequest,
        Message,
        ProviderUnavailable,
        call_llm,
    )

    area_unit = _area_unit_of(regions)
    region_list = describe_regions(regions, area_unit=area_unit)
    vocabulary = ", ".join(vocabulary_of(scene_config)) or "(任意)"
    area_note = (
        "面积列是「像素数」（相对大小，不是平方米）——用户若提到 m²，"
        "请按大小顺序判断，不要按数字硬套。"
        if area_unit != "m²"
        else "面积列是平方米（m²）。"
    )
    request = LLMRequest(
        stage_key="understand",
        messages=[
            Message.system(CORRECTION_SYSTEM_PROMPT),
            Message.user(
                CORRECTION_USER_PROMPT.format(
                    count=len(regions),
                    region_list=region_list,
                    area_note=area_note,
                    vocabulary=vocabulary,
                    instruction=instruction,
                )
            ),
        ],
        max_tokens=512,
        temperature=0.0,
    )

    try:
        resp = call_llm(request)
    except (ProviderUnavailable, CapabilityMismatch, LLMError):
        return None
    except Exception:
        # 任何意外都不应让流程崩 —— 用户纠正只是"锦上添花"
        return None

    if not resp.ok or not resp.text:
        return None
    return resp.text


def _area_unit_of(regions: list) -> str:
    """给 LLM 看的面积单位。

    - `RegionView`（mask 视图）：只有像素数 → 写成「像素」，说明是**相对大小**；
    - `SceneRegion`：米制面积 → 写成「m²」。
    """
    for r in regions:
        if isinstance(r, RegionView):
            return "像素"
        break
    return "m²"
