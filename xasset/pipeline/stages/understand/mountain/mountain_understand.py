# xasset/pipeline/stages/understand/mountain/mountain_understand.py
"""understand 层 Stage —— 山林（mountain）的自然区域。

契约见 `xasset/pipeline/schemas/understand.py`。

与 house 的差别
---------------
house 的区域是「房间」：墙是硬边，轮廓就是房间本身，相邻房间靠墙带分隔。
mountain 的区域是**山地自然类别**（山脊 / 林块 / 草坡 / 溪谷 / 溪流 /
林间空地 / 崖壁，词表见 `data/mountain/scene.json`），自然边界是**渐变的**，
没有墙那种硬边。所以本 Stage 不假装能像户型图那样「按线分割」。

本实现对「区域」与「边界」的定义
--------------------------------
区域 = **输入给定的类型区域轮廓** + 海拔范围。边界是**类型在平面上的划分**
（像地表覆盖类型图那样：每个平面点属于且只属于一种类型），而不是物理硬边。
由此得到三条做法：

1. **不做分割**：直接接受 scene_vector 里的 region 列表（每个区域的
   `floor` + `type` + 海拔），逐个落成 SceneRegion；
   不猜区域、不合并区域、不因面积区间判「非法」。
2. 分区之间不编造硬边：契约里 `semantics.fixed_edges` 留给数据里**明确给出**的
   固定边（崖壁缘 / 陡坡线），输入没给就是空 —— 自然边界是渐变的，
   硬造一条线反而误导下游。
3. 海拔：elevation 的本义是**海拔跨度**（可达数百米），所以 `low` 与
   `height` 都按**绝对海拔**理解（与 house 的「层高」语义不同，见基类
   `elevation_high_is_absolute`）。`elevation.high` 缺省时用
   `data/mountain/scene.json` 的 `default_room_height` 兜底高差。

与 house 的关系
---------------
继承 `SceneUnderstandStage`，复用同一套 scene_vector 解析与 UnderstandOutput
契约，只切换海拔语义、记录山林边界模式；**不改 house 的行为**（house 仍走
「height = low 以上的高度」）。注意基类里那段解析只对 scene_vector 路线与
图片路线在 house 下都有测试覆盖，本子类只覆盖 scene_types 与
`elevation_high_is_absolute`。

当前支持（如实声明）
--------------------
| 输入 | 支持 |
|------|------|
| 结构化 SceneVector（region_types 词表 + 海拔） | ✅ 直接解析 |
| 图片（DEM / 地表覆盖图等） | ❌ 未实现：没有针对山地的分割器 |
"""
from __future__ import annotations

import json
from pathlib import Path

from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stages.understand.interfaces import StubSegmenter
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
from xasset.scene.config import load_scene_config

#: `data/mountain/scene.json` 读不到时的最后兜底（与 house 的 2.8 同性质）。
_FALLBACK_ELEVATION_SPAN = 300.0


def _default_elevation_span(scene_type: str) -> float:
    """兜底海拔高差：读 `data/<scene>/scene.json` 的 `default_room_height`。

    场景知识外置（见 docs/workflow.md）：代码里不写死 300 这个数。读配置失败
    （无文件 / 无该键 / 非正数）不能影响解析，回落到同量级的常量。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return _FALLBACK_ELEVATION_SPAN
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return _FALLBACK_ELEVATION_SPAN
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        value = float(raw.get("default_room_height"))
    except (OSError, ValueError, TypeError):
        return _FALLBACK_ELEVATION_SPAN
    return value if value > 0 else _FALLBACK_ELEVATION_SPAN


class MountainUnderstandStage(SceneUnderstandStage):
    """山林场景的 understand：接受类型区域列表，不做视觉分割。

    继承基类的 stage name / layer（场景按 scene_types 分发）；只覆盖
    scene_types、海拔语义与 scene_vector 路线的少量处理。
    """

    scene_types = ["mountain"]

    #: mountain 的 elevation 语义是**海拔跨度**（绝对高度），不是相对层高。
    elevation_high_is_absolute = True

    def __init__(self, *, segmenter=None, **kwargs) -> None:
        # 修正 C6：mountain 不能继承 house 的黑白线条户型图阈值分割器，
        # 默认用 StubSegmenter（显式注入真实分割器时照常生效）。
        if segmenter is None:
            kwargs.pop("use_threshold_segmenter", None)
            segmenter = StubSegmenter()
        super().__init__(segmenter=segmenter, **kwargs)

    # ── 路线 0：结构化输入 ──────────────────────────────────

    def _from_scene_vector(self, inp) -> UnderstandOutput:
        """从 mountain 的 scene_vector 解析（委托基类，再补山林信息）。

        在基类解析之上补两件事：
        1. 未给海拔上界的 region：`high = low + 兜底高差`
           （`default_room_height`，来自 scene.json）；
        2. 记录 `boundary_mode = "no_hard_boundary"`：本路线不做分割、不猜
           区域，直接采用输入的类型区域划分（山林的自然边界是渐变的，
           如实告知下游）。
        """
        output = super()._from_scene_vector(inp)

        span = _default_elevation_span(inp.scene_type)
        for region in output.regions:
            if region.elevation.high is None:
                region.elevation.high = region.elevation.low + span

        output.attrs["boundary_mode"] = "no_hard_boundary"
        return output


__all__ = ["MountainUnderstandStage"]
