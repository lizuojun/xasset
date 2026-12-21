# xasset/pipeline/stages/understand/urban/scene_understand.py
"""understand 层 Stage —— 城市/室外（urban）场景：用地轮廓 + 建筑高度语义。

契约见 `xasset/pipeline/schemas/understand.py`。**与 house 共用同一套契约**：
urban 只是 region_type 的取值与 elevation 语义不同，字段完全一样
（见 docs/stage-io-contract-spec.md 0.1 节）。

## urban 与 house 的差异（量过的）

| | house | urban |
|---|-------|-------|
| region_type | living_room / bedroom …（data/house/scene.json） | road / plaza / green_space / parking / building_footprint / courtyard / water_feature / playground（data/urban/scene.json） |
| elevation | 层高：low=0 → high=2.8 | **建筑高度**：building_footprint 高（缺省 15m）；road/plaza 等贴地区域 high 缺省 = 0（只有地面） |
| 轮廓 | 房间（被墙封闭） | 道路 / 地块（**可能不封闭**：路是开放带、广场是地块） |

`region_type` 是开放字符串（契约 0.2 节），所以 urban 的 region_type 直接
取 scene.json 的词表值——本 Stage **不硬编码任何区域名**。

## 两条路线

1. **结构化路线（scene_vector）**——本次 MVP 的验证路线。scene_vector 复
   用 house 的形状（``{"rooms": [...]}``），每个 room 就是一块用地/建筑
   （形状跨场景统一，见 `tools/geometry/normalize.py`）：

   | scene_vector 字段 | 落到 SceneRegion |
   |---|---|
   | ``type`` | ``region_type``（缺省用 ``PipelineInput.region_type``） |
   | ``floor`` | ``boundary``（Polygon），面积由多边形算出 |
   | ``height`` | ``elevation.high``（建筑高度；贴地区域可不写，见下） |
   | ``low`` | ``elevation.low``（缺省 0） |
   | ``building_id`` | ``building_id``（缺省 ``"building_0"``） |
   | ``level`` | ``level``（缺省 0） |

2. **图片路线**——当前能力边界如实声明：
   - house 的阈值分割器假设「墙是深色线条、房间被墙封闭」，urban 图（道路
     网 / 地块、彩色规划图、实景照片）不满足该假设，**不能直接复用**；
   - 本 Stage 复用 house 的「先验 → 执行 → 校准 → 复核」技法骨架，但默认
     手换成 `StubSegmenter`（不产出区域，空产物）——**不会**用阈值分割器
     瞎切 urban 图；
   - 换成真实分割器（SAM 类）只需实现 `RegionSegmenter` 协议并注入。

## elevation 语义（与 house 的落点差异）

`elevation` 是中性字段（契约 0.2 节）：house 填层高，urban 填**建筑高度**。

`height` 的语义与 house 一致（**low 以上的高度**：``high = low + height``）；
urban 的差异落在**缺省时**的兜底：

- 贴地区域（`data/urban/scene.json` 的 ``ground_region_types``：road / plaza /
  green_space / parking / courtyard / water_feature / playground）：
  ``height`` 缺省 → ``elevation.high = low``（= 0，只有地面、不拉高度）——
  这是 urban「地面类区域 elevation 通常为 0」的语义；
- 立体区域（building_footprint）：``height`` 缺省 → ``high`` 保持 None，
  由 geometry 用场景配置的 ``default_room_height``（15m）兜底。

**贴地与否是场景知识**（`xasset.scene.config.SceneConfig.is_ground_region_type`），
来自 scene.json，不写死在本文件里。

## 与 house 的关系

继承 `SceneUnderstandStage`，复用同一套 scene_vector 解析、规范化、硬约束
校验门、图片路线技法骨架与 UnderstandOutput 契约。只覆盖：

- ``scene_types`` / ``name`` → 按 scene_type 由 registry 分发；
- 默认分割器 → `StubSegmenter`（阈值分割器不适用于 urban 图）；
- ``_from_scene_vector`` → 贴地区域的 high 缺省语义（见上）。

**不改 house 的行为**：基类对 house 的解析与分割器默认值保持原样。
"""
from __future__ import annotations

from xasset.pipeline.schemas import UnderstandOutput
from xasset.pipeline.stages.understand.interfaces import StubSegmenter
from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage


class UrbanUnderstandStage(SceneUnderstandStage):
    """城市/室外场景的 understand：用地轮廓 + 建筑高度语义。

    继承 house 的 `SceneUnderstandStage`（技法骨架 / scene_vector 解析 /
    硬约束校验门不变），只覆盖：
    - ``scene_types`` → ``["urban"]``（registry 按 scene_type 分发）；
    - 默认分割器 → `StubSegmenter`（urban 图不适用 house 的阈值分割器）；
    - ``_from_scene_vector`` → 贴地区域 ``high`` 缺省的 0 语义。
    """

    name = "scene_understand_urban"
    scene_types = ["urban"]

    def __init__(self, *, segmenter=None, **kwargs) -> None:
        # 手的默认值：urban 不用 house 的阈值分割器（只对线条户型图有效）。
        # 显式注入的 segmenter 照常使用（图片路线可换 SAM 类分割器）。
        if segmenter is None:
            kwargs.pop("use_threshold_segmenter", None)
            segmenter = StubSegmenter()
        super().__init__(segmenter=segmenter, **kwargs)

    # ── 路线 0：结构化输入 ──────────────────────────────────

    def _from_scene_vector(self, inp) -> UnderstandOutput:
        """从 scene_vector 解析（委托基类，再补 urban 的 elevation 语义）。

        基类已给出 ``elevation = ElevationRange(low, high)``：
        - ``height`` 给了 → ``high = low + height``（与 house 同一换算）；
        - 都没给 → ``high = None``（由 geometry 用 ``default_room_height`` 兜底）。

        这里补 urban 的差异：**贴地区域**（scene.json 的
        ``ground_region_types``）在 ``height`` 也没给时，``high`` 落到 ``low``
        ——「地面类区域 elevation 通常为 0」，只有地面、不拉高度。
        house 的 room 不会有这个语义（house 的 scene.json 没配
        ``ground_region_types`` → `is_ground_region_type` 恒 False）。
        """
        output: UnderstandOutput = super()._from_scene_vector(inp)
        scene_config = self._resolve_scene_config(inp.scene_type)

        for region in output.regions:
            if region.elevation.high is not None:
                continue  # 显式给了高度（或 height 给了）→ 以它为准
            if scene_config.is_ground_region_type(region.region_type):
                # 贴地：没有高度，地面高度 = low
                region.elevation.high = float(region.elevation.low)
        return output


__all__ = ["UrbanUnderstandStage"]
