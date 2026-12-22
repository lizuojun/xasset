# xasset/pipeline/stages/understand/desert/desert_understand.py
"""understand 层 Stage —— 沙漠（desert）的地貌分区。

契约见 `xasset/pipeline/schemas/understand.py`。**与 house 共用同一套契约**：
desert 只是 region_type / elevation 的取值与语义不同，字段完全一样。

## desert 与 house 的差异（量过的）

| | house | desert |
|---|-------|--------|
| region_type | living_room / bedroom …（data/house/scene.json） | dune / gravel_plain / oasis / dry_riverbed / rock_area（data/desert/scene.json） |
| elevation | 层高：low=0, high=2.8 | **沙丘起伏高度**：数米–百余米，`height` 是 low 以上的相对高度 |
| 轮廓 | 房间（被墙封闭的硬边） | **地貌分区**（自然边界，没有硬边——不编造墙/固定边） |

`region_type` 是开放字符串（契约 0.2 节），所以 desert 的 region_type 直接取
`data/desert/scene.json` 的词表值——本 Stage **不硬编码任何区域名或数值**。

## 路线（与 house 相同，scene_vector 优先）

1. **结构化路线（scene_vector）**——本 Stage 的验证路线。scene_vector 复用
   house 的形状（``{"rooms": [...]}``），每个 room 就是一块地貌分区：
   ``type`` 是 desert 的 region_type，``floor`` 是轮廓（米制），``height``
   是沙丘起伏高度（相对 low 的高度，缺省由 geometry 用 scene.json 的
   ``default_room_height`` = 20m 兜底）。**形状跨场景统一**（见
   `tools/geometry/normalize.py`）。

   | scene_vector 字段 | 落到 SceneRegion |
   |---|---|
   | ``type``（缺省用 `PipelineInput.region_type`） | ``region_type`` |
   | ``floor`` | ``boundary``（Polygon），面积由多边形算出 |
   | ``height`` | ``elevation.high`` = low + height（相对高度语义） |
   | ``low`` | ``elevation.low``（缺省 0） |
   | ``building_id`` / ``level`` | 原样透传（缺省 ``"building_0"`` / 0） |

2. **图片路线**——能力边界如实声明：house 的阈值分割器假设「墙是深色线条、
   房间被墙封闭」，沙漠图（卫星图 / 实景照片 / 彩色地貌图）不满足该假设，
   **不能直接复用**。本 Stage 默认用 `StubSegmenter`（不产出区域，空产物），
   不会用阈值分割器瞎切沙漠图；换成真实分割器时注入 `RegionSegmenter` 即可，
   Stage 代码不用改。

## 自然边界（没有硬边）

沙漠的地貌分区边界是**渐变**的（沙丘过渡到砾漠没有墙）。所以：

- 本 Stage **不做分割、不猜区域、不合并区域**：直接采用输入的划分；
- `semantics` 保持空（输入若给出固定边/开口，如硬岩缘、风口，照实透传）；
- 输出 `attrs["boundary_mode"] = "no_hard_boundary"` 如实告知下游：
  这些轮廓是**分区范围**，不是物理边界，下游应把它当前提而非硬边。

## 高度缺省：补 default_room_height

`height` 缺省（或 0，基类按"无高度"处理）时，本 Stage 直接按
`data/desert/scene.json` 的 ``default_room_height``（20.0m，沙丘起伏高度量级）
补上 `elevation.high = low + default_room_height`——这样 understand 产出的
每个区域都有明确的垂直范围，不用等 geometry 阶段再兜底。

## 与 house 的关系

继承 `SceneUnderstandStage`，复用同一套 scene_vector 解析、归一化与
UnderstandOutput 契约；只覆盖 scene_types 与 scene_vector 路线里「补高度 +
记录自然边界」的少量处理。**不改 house 的行为**（house 仍走「height 相对
low」+ 阈值分割的图片路线）。
"""
from __future__ import annotations

import json
from pathlib import Path

from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stages.understand.interfaces import StubSegmenter
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
from xasset.scene.config import load_scene_config

#: `data/<scene>/scene.json` 读不到时的最后兜底（沙丘起伏高度的量级，
#: 与 data/desert/scene.json 的 default_room_height 同值时仅作兜底）。
_FALLBACK_DEFAULT_HEIGHT = 20.0


def default_height_of(scene_type: str) -> float:
    """读 `data/<scene>/scene.json` 的 ``default_room_height``（读不到用兜底）。

    场景知识外置（见 docs/workflow.md）：代码里不写死 20 这个数。读配置失败
    （无文件 / 无该键 / 非正数）不能影响解析，回落到同量级的常量。
    """
    try:
        cfg = load_scene_config(scene_type)
    except Exception:
        return _FALLBACK_DEFAULT_HEIGHT
    path = Path(cfg.data_dir) / "scene.json" if cfg.data_dir else None
    if path is None or not path.exists():
        return _FALLBACK_DEFAULT_HEIGHT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        value = float(raw.get("default_room_height"))
    except (OSError, ValueError, TypeError):
        return _FALLBACK_DEFAULT_HEIGHT
    return value if value > 0 else _FALLBACK_DEFAULT_HEIGHT


class DesertUnderstandStage(SceneUnderstandStage):
    """沙漠场景的 understand：scene_vector → 地貌分区（SceneRegion 列表）。

    继承基类的 stage name / layer / 契约（场景按 scene_types 分发）；只覆盖
    scene_types 与 scene_vector 路线的少量处理。
    """

    scene_types = ["desert"]

    #: desert 的 elevation 语义是**沙丘起伏高度**：height 是 low 以上的相对高度
    #: （与 house 的层高同为相对语义，与 mountain 的绝对海拔不同）。
    elevation_high_is_absolute = False

    def __init__(self, *, segmenter=None, **kwargs) -> None:
        # 修正 C6：desert 不能继承 house 的黑白线条户型图阈值分割器，
        # 默认用 StubSegmenter（显式注入真实分割器时照常生效）。
        if segmenter is None:
            kwargs.pop("use_threshold_segmenter", None)
            segmenter = StubSegmenter()
        super().__init__(segmenter=segmenter, **kwargs)

    # ── 路线 0：结构化输入 ──────────────────────────────────

    def _from_scene_vector(self, inp) -> UnderstandOutput:
        """从 desert 的 scene_vector 解析（委托基类，再补沙漠信息）。

        在基类解析之上补两件事：
        1. 未给高度上界（``height`` 缺省或 0）的 region：
           ``high = low + default_room_height``（来自 data/desert/scene.json）；
        2. 记录 ``boundary_mode = "no_hard_boundary"``：沙漠的地貌分区边界是
           渐变的，本路线不做分割、不编造硬边，直接采用输入的划分。
        """
        output = super()._from_scene_vector(inp)

        fallback_height = default_height_of(inp.scene_type)
        for region in output.regions:
            if region.elevation.high is None:
                region.elevation.high = region.elevation.low + fallback_height

        output.attrs["boundary_mode"] = "no_hard_boundary"
        return output


__all__ = ["DesertUnderstandStage", "default_height_of"]
