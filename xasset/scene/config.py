# xasset/scene/config.py
"""场景定义加载 —— 场景知识的唯一入口。

**这是"少做重复、可扩展"的关键模块。**

问题（重构前）：
    面积先验在两处硬编码——`scene_understand.py` 里一份字典，
    `data/house/rules.json` 里一份。改一处不同步；加 urban 要再复制一份。

解决：
    所有场景知识（区域词表、面积先验、显示名）统一放 `data/<scene>/scene.json`，
    **代码里不出现任何具体数值或区域名**。加新场景只需加一份配置文件。

设计原则见 docs/scene-config.md。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

# 默认场景数据目录（可被测试覆盖）
_DEFAULT_DATA_ROOT = Path(__file__).resolve().parents[2] / "data"


@dataclass
class RegionTypeSpec:
    """一个区域类型的定义。"""

    region_type: str
    display_name: str = ""
    typical_area_m2: tuple[float, float] | None = None

    def __repr__(self) -> str:
        return f"RegionTypeSpec({self.region_type!r}, area={self.typical_area_m2})"


@dataclass
class SceneConfig:
    """一个场景的完整定义。"""

    scene: str
    display_name: str = ""
    version: int = 1
    region_types: dict[str, RegionTypeSpec] = field(default_factory=dict)
    fallback_typical_area_m2: tuple[float, float] = (8.0, 25.0)
    rules_file: str | None = None
    data_dir: Path | None = None
    #: 「贴地」区域类型：只有地面、不参成立体体块（如 urban 的 road/plaza）。
    #: 语义来自 scene.json 的 ``ground_region_types``；house 不区分（为空）。
    #: 这是场景知识的外置——geometry 阶段据此决定该区域是否拉高度。
    ground_region_types: frozenset[str] = field(default_factory=frozenset)
    #: 「多体块」区域类型：一个区域的轮廓由多个分离的环组成（如 rural 的
    #: village_block / orchard）。语义来自 scene.json 的 ``external_groups``：
    #: understand 的 scene_vector 路线可对这类区域接受 ``rings``（或 ``bodies``）
    #: 列表，几何仍落在同一个 SceneRegion.boundary 与同一个 area 上。
    #: 未配置的场景（house 等）为空，行为不变。
    external_groups: frozenset[str] = field(default_factory=frozenset)

    # ── 区域类型查询 ────────────────────────────────────────

    def has_region_type(self, region_type: str) -> bool:
        return region_type in self.region_types

    def get_region_type(self, region_type: str) -> RegionTypeSpec | None:
        return self.region_types.get(region_type)

    def region_type_names(self) -> list[str]:
        return list(self.region_types)

    def is_ground_region_type(self, region_type: str) -> bool:
        """该区域类型是否「只有地面、不拉高度」（如 urban 的 road/plaza）。

        未配置 ``ground_region_types`` 的场景（house）恒 False——
        保持 house 的「每个区域都是一个有高度的体块」语义不变。
        """
        return region_type in self.ground_region_types

    def is_external_group(self, region_type: str) -> bool:
        """该区域类型是否支持「多体块」轮廓（rings / bodies）。

        未配置 ``external_groups`` 的场景（house）恒 False——
        house 的房间永远是单环，行为不变。
        """
        return region_type in self.external_groups

    def display_name_of(self, region_type: str) -> str:
        spec = self.region_types.get(region_type)
        return spec.display_name if spec and spec.display_name else region_type

    # ── 面积先验（原来在两处硬编码，现在唯一来源）────────────

    def typical_area(self, region_type: str) -> tuple[float, float]:
        """该区域类型的典型面积区间。

        未知类型返回 fallback，**不会抛异常**——因为识别出未知类型是常见情况
        （如老房子里的"储藏间"），不应该让整个流程失败。
        """
        spec = self.region_types.get(region_type)
        if spec and spec.typical_area_m2:
            return spec.typical_area_m2
        return self.fallback_typical_area_m2

    def largest_region_area(self) -> tuple[float, float]:
        """推断像素→米尺度时，"最大那块区域"的参照面积区间。

        为什么不用 `typical_area(最大区域的类型)`：
        最大区域的类型来自 LLM 猜测，猜错会把整张图尺度带偏
        （实测：误标成 hallway 后整体缩了 3 倍多）。

        为什么也不取"所有类型的最大上限"：
        那等于假设最大家就是最大的客厅（45m²），实测会把所有面积放大一倍。

        **取 fallback 区间**（本项目的经验值 8~25m²）：
        它是"一个房间大致多大"的中位数经验值，
        比"某个特定类型"稳，比"最大类型上限"保守。
        """
        return self.fallback_typical_area_m2

    # ── 规则文件路径 ────────────────────────────────────────

    def rules_path(self) -> Path | None:
        if not self.rules_file or self.data_dir is None:
            return None
        p = self.data_dir / self.rules_file
        return p if p.exists() else None


# ── 加载 ────────────────────────────────────────────────────────────────

@lru_cache(maxsize=16)
def _load_scene_config(scene: str, data_root_str: str) -> SceneConfig:
    """带缓存的加载（同一场景不重复读盘）。"""
    root = Path(data_root_str)
    path = root / scene / "scene.json"
    if not path.exists():
        raise FileNotFoundError(
            f"场景 '{scene}' 的配置文件不存在: {path}\n"
            f"新增场景需要先创建 data/{scene}/scene.json（结构可参考 data/house/scene.json）"
        )

    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)

    region_types: dict[str, RegionTypeSpec] = {}
    for rt_name, rt_def in (raw.get("region_types") or {}).items():
        area = rt_def.get("typical_area_m2")
        region_types[rt_name] = RegionTypeSpec(
            region_type=rt_name,
            display_name=rt_def.get("display_name", ""),
            typical_area_m2=(float(area[0]), float(area[1])) if area else None,
        )

    fb = raw.get("fallback_typical_area_m2") or [8.0, 25.0]

    ground_types = frozenset(
        str(name) for name in (raw.get("ground_region_types") or [])
    )
    external_groups = frozenset(
        str(name) for name in (raw.get("external_groups") or [])
    )

    return SceneConfig(
        scene=raw.get("scene", scene),
        display_name=raw.get("display_name", ""),
        version=int(raw.get("version", 1)),
        region_types=region_types,
        fallback_typical_area_m2=(float(fb[0]), float(fb[1])),
        rules_file=raw.get("rules_file"),
        data_dir=root / scene,
        ground_region_types=ground_types,
        external_groups=external_groups,
    )


def load_scene_config(
    scene: str,
    data_root: str | Path | None = None,
) -> SceneConfig:
    """加载场景定义。

    Parameters
    ----------
    scene : 场景标识（"house" / "urban" / ...）
    data_root : 数据根目录，默认项目根的 data/
    """
    root = Path(data_root) if data_root else _DEFAULT_DATA_ROOT
    return _load_scene_config(scene, str(root))


def available_scenes(data_root: str | Path | None = None) -> list[str]:
    """列出所有已定义的场景（有 scene.json 的目录）。"""
    root = Path(data_root) if data_root else _DEFAULT_DATA_ROOT
    if not root.exists():
        return []
    return sorted(
        p.parent.name for p in root.glob("*/scene.json")
    )
