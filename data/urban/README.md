# data/urban/

城市/室外（小区、公园）场景。

`scene.json` 是 urban 场景知识的唯一权威来源（region_type 词表、面积先验、
`ground_region_types` 贴地类型名单、`default_room_height` 兜底高度）。

`docs/architecture.md` 里 urban 场景的 `geometry`（建筑/道路网格）和 `layout`
（建筑排列）两层目前已由 understand + geometry 的最小实现覆盖（见
`xasset/pipeline/stages/understand/urban/` 与
`xasset/pipeline/stages/geometry/urban/`）：
- understand 走 scene_vector 路线（结构化输入，contract 与 house 同一套）；
  图片路线如实声明不支持（没有 urban 分割器，默认 `StubSegmenter`）；
- geometry 把贴地区域拉成地面（无墙无顶）、建筑基底拉成体块（底/顶/竖直面）。

等有 urban 场景的真实/合成样本数据（建筑轮廓、道路网络、建筑排布方案等）时，
按 `data/house/` 的目录结构模式（`raw/` + `mapping/` + `converted/` +
`convert.py`）在这里补充。
