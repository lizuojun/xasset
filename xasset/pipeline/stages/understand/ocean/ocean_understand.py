# xasset/pipeline/stages/understand/ocean/ocean_understand.py
"""understand 层 Stage —— 海洋（ocean）场景的海域分区。

契约见 `xasset/pipeline/schemas/understand.py`。**与 house 共用同一套契约**：
ocean 只是 region_type 词表与 elevation 语义不同，字段完全一样。

## ocean 与 house 的差异（量过的）

| | house | ocean |
|---|-------|-------|
| region_type | living_room / bedroom … | deep_water / shoal / reef / channel / shoreline / island（data/ocean/scene.json） |
| elevation | 层高：low=0, high=2.8 | **水深：水下为负**（契约 ElevationRange 注释：`ocean | -120 | 0 | 水深（水下为负）`） |
| 轮廓 | 房间（被墙封闭） | 海域分区（自然边界，不封闭、无墙） |

`region_type` 是开放字符串（契约 0.2 节），本 Stage **不硬编码任何区域名**，
词表来自 `data/ocean/scene.json`。

## 两条路线

1. **结构化路线（scene_vector）**——MVP 验证路线。scene_vector 复用 house
   的形状（``{"rooms": [...]}``），每个 room 就是一块海域分区：

   | scene_vector 字段 | 落到 SceneRegion |
   |---|---|
   | ``type`` | ``region_type``（缺省用 ``PipelineInput.region_type``） |
   | ``floor`` | ``boundary``（Polygon，XZ 平面，米），面积由多边形算出 |
   | ``low`` | ``elevation.low`` = 海底水深（负值，如 -120） |
   | ``high`` | ``elevation.high`` = 水面/上界（缺省 0 = 海平面） |
   | ``height`` | 兼容写法：水深**深度**（正数），high = low + height（见下） |
   | ``level`` / ``building_id`` | 原样透传（海洋里无实际意义，默认 0 / building_0） |

2. **图片路线**——当前能力边界如实声明：
   - house 的阈值分割器假设「墙是深色线条、房间被墙封闭」，海洋图（海图、
     等深线、卫星图）不满足该假设，**不能直接复用**；
   - 本 Stage 继承 house 的「先验 → 分割 → 校准 → 复核」技法，但把默认的
     分割器换成 `StubSegmenter`（不产出区域）——**不会**用阈值分割器瞎切
     海图；换成真实分割器（SAM 类）只需注入 `segmenter`。

## elevation 语义（与 house 的差异落点）

`elevation` 是中性字段（契约 0.2 节）：house 填层高（0~2.8），ocean 填**水深**
（水下为负，可达千余米），契约注释写的例子是 ``low=-120, high=0``。

- **low = 海底**（负值或 0），**high = 水面/上界**（通常 0，即海平面）。
- 与 house 的 `height` 相对语义不同：house 的 `height` 是「low 以上的高度」，
  ocean 的 `height` 是「水深深度」（正数）—— 所以 ``high = low + height``
  （例如 low=-120, height=120 → high=0）。这与基类的 `low + height` 公式
  一致（本 Stage 继承基类的 scene_vector 解析，不需要另写一份）。
- 若 scene_vector 直接给了 ``high``（绝对上界），优先用它。
- ``high`` 缺省且 ``height`` 也缺省：保持 ``None``（不替上游猜水面，如实
  "无明确上界"）。geometry 阶段把 ``high=None`` 按 **0.0（海平面）** 落地：
  ocean 的 elevation 是水深，high 的语义就是海平面 0。
- ``low`` 缺省：按 0 落地（水面/岸线等贴水面的区域）。

## 与 house 的关系

继承 `SceneUnderstandStage`，复用同一套 scene_vector 解析、硬约束校验门与
图片路线的技法骨架；只覆盖 `scene_types`、默认分割器与 `_from_scene_vector`
里记录海洋语义（边界模式）。**不改 house 的行为**（house 仍走 house 的默认
分割器与层高语义）。

硬约束校验门沿用基类：house 的门（门宽/最小房间面积）只对 house 的
region_type 生效（`standards.py` 的映射只含 house 词表），ocean 的类型不会
命中，不会误报。
"""
from __future__ import annotations

from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stages.understand.interfaces import StubSegmenter
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage

__all__ = ["OceanUnderstandStage"]


class OceanUnderstandStage(SceneUnderstandStage):
    """海洋场景的 understand：海域分区（region_type + 水深）。

    继承 house 的 `SceneUnderstandStage`（stage name / layer / 技法骨架 /
    scene_vector 解析不变），只覆盖：
    - ``scene_types`` → ``["ocean"]``（registry 按 scene_type 分发）；
    - 默认分割器 → `StubSegmenter`（海图不适用 house 的阈值分割器）；
    - ``_from_scene_vector`` 补海洋语义记录（边界模式、水深语义）。
    """

    name = "scene_understand_ocean"
    scene_types = ["ocean"]

    def __init__(self, *, segmenter=None, **kwargs) -> None:
        # 手的默认值：ocean 不用 house 的阈值分割器（只对线条户型图有效）。
        # 显式注入的 segmenter 照常使用（图片路线可换 SAM 类分割器）。
        if segmenter is None:
            kwargs.pop("use_threshold_segmenter", None)
            segmenter = StubSegmenter()
        super().__init__(segmenter=segmenter, **kwargs)

    # ── 路线 0：结构化输入 ──────────────────────────────────

    def _from_scene_vector(self, inp) -> UnderstandOutput:
        """从 ocean 的 scene_vector 解析（委托基类，再补海洋语义）。

        基类的解析已经给出了 ``elevation = ElevationRange(low, high)``：
        - ``low`` = 海底水深（负值）；
        - ``high`` = 水面/上界（缺省 None → 无明确上界，如开阔水域）；
        - ``height`` 给了的话 = 深度，high = low + height（→ 0 海平面）。

        这里补三件海洋特有的事：
        1. **depth=0 的写法**（岸线 ``low=0, height=0``）：基类用
           ``room.get("height") or ...`` 会把 0 当成缺省丢掉 → 这里按
           「height 显式给了 0」重算 ``high = low + 0``（= 0，海平面）；
        2. ``boundary_mode = "natural"``：海域分区是自然边界，不做墙那种硬边；
        3. ``depth_semantics = "below_sea_level"``：如实告知下游 elevation 的
           符号语义（水下为负），geometry 据此决定 mesh 朝向。

        这些差异只进 attrs / elevation 数值，契约不新增字段。
        """
        output: UnderstandOutput = super()._from_scene_vector(inp)
        rooms = list((inp.scene_vector or {}).get("rooms", []))
        by_id = {str(r.get("id", f"room_{i}")): r for i, r in enumerate(rooms)}
        for region in output.regions:
            room = by_id.get(region.region_id)
            if room is None:
                continue
            if room.get("high") is not None:
                continue  # 显式 high 优先，已由基类落好
            height = room.get("height")
            if height is not None and float(height) == 0.0:
                # 基类把 height=0 当缺省丢掉了 → depth 0 = 贴海平面
                region.elevation.high = float(region.elevation.low) + 0.0
        output.attrs["boundary_mode"] = "natural"
        output.attrs["depth_semantics"] = "below_sea_level"
        return output
