# 任务进度总览

> 定位：**真实进度快照**。随时查看"现在做到哪了（L0/L1/L2）、纠正了什么、下一步做什么"。
> 更新：**2026-12-21**
> 范式与协作规范见 [`docs/workflow.md`](workflow.md)；架构见 [`docs/architecture.md`](architecture.md)。

---

## 0. 核心数字快照

| 指标 | 当前数值 | 说明 |
|------|---------|------|
| 单元测试 | **599 passed, 1 skipped** | 全绿，不依赖真实网络/外部大数据集 |
| 代码规模（`xasset/`） | **12,935 行** | 纯 Python 内核 |
| 场景配置（`data/<scene>/scene.json`） | **6/6 已建** | house / urban / rural / mountain / ocean / desert（室外 5 类面积先验为经验初值） |
| 真实 LLM 接入 | ✅ **已跑通** | 公司代理 `127.0.0.1:15721`（`ANTHROPIC_AUTH_TOKEN`）看图+复核+分类+纠错均实测可用 |
| 外部公开数据集 | **0 个已下载** | 仅自有 99 套室内户型 + 1 张公开测试图 |
| `understand` 验收（L2 达标项） | **2/10 达标** | 边界诚实 ✅、确定性 ✅；其余 8 项部分完成或待测（见 `stages/understand-acceptance.md`） |

> **成熟度图例**（定义见 `docs/workflow.md` §3）：
> **L0** 占位空壳 · **L1** 骨架/合成数据/极窄单点跑通 · **L2** 多样本真实输入 + 量化指标达标

---

## 1. 六层 Stage × 六类场景 真实进度矩阵

### 1.1 Stage 总体状态

| 层 | Stage | 成熟度 | 真实能力 | 关键缺口 |
|----|-------|--------|---------|---------|
| 轮廓 | **`understand`** | **🟡 L1→L2** | 场景分类器 ✅；house 线条图（7 区域+大脑+复核+真实 ppm）✅；能力声明硬校验 ✅；用户改类型（3 入口+LLM 解析）✅；6 场景 `scene_vector` ✅ | 语义标注波动大（1/7~3/7，待改 SoM）；无独立真值 IoU；彩图/草图/实拍/文字未打通；尺度靠猜；`mountain`/`desert` 错配了阈值分割器 |
| 轮廓 | **`geometry`** | **🟡 L1** | house：单层单房 ✅、同层多房 ✅、多层多房 ✅、整体墙带算法 `walls.py` ✅、共享墙池 + 上下层楼板共享 ✅；室外 5 场景 `scene_vector` 体块/平面拉伸 ✅ | house 尚未用真实 3D 数据集/OBJ 导出做目视与误差验收；自然场景（mountain/desert）仅水平平板，无起伏地形网格；无门窗开洞 |
| 主体 | **`layout`** | **⬜ L0** | 契约已定；方向已定（LLM 给意图 + 算法算位置）；3 条软规则实现 + 12 条占位 | Stage 为空壳 |
| 主体 | **`surface`** | **⬜ L0** | 契约已定 | Stage 为空壳 |
| 细节 | **`accessory`** | **⬜ L0** | 契约已定 | Stage 为空壳 |
| 细节 | **`stylize`** | **⬜ L0** | 契约已定 | Stage 为空壳 |

### 1.2 `understand` × `geometry` 分场景矩阵

| 场景 | `scene.json` | `understand` | `geometry` | 真实数据验证 | 备注 |
|------|-------------|-------------|-----------|-------------|------|
| **house** | ✅（99 套统计） | 🟡 L1+（线条图+LLM+改类型） | 🟡 L1+（单/多房/多层/共享墙&楼板） | 1 张公开户型图 + 99 套矢量 | 唯一有真实图片验证的场景 |
| **urban** | ✅（初值） | 🟡 L1（仅 `scene_vector`，`StubSegmenter`） | 🟡 L1（贴地/立体体块） | ❌ 无 | 0 视觉输入 |
| **rural** | ✅（初值） | 🟡 L1（仅 `scene_vector`，`StubSegmenter`） | 🟡 L1（贴地/立体/多环体块） | ❌ 无 | 0 视觉输入 |
| **mountain** | ✅（初值） | 🟡 L1（仅 `scene_vector`，**误继阈值分割器待修**） | 🟡 L1（水平海拔面，无坡面） | ❌ 无 | 旧 `data/wild/` 目录冗余待清理 |
| **ocean** | ✅（初值） | 🟡 L1（仅 `scene_vector`，`StubSegmenter`） | 🟡 L1（负水深海底+水面+界壁） | ❌ 无 | 0 视觉输入 |
| **desert** | ✅（初值） | 🟡 L1（仅 `scene_vector`，**误继阈值分割器待修**） | 🟡 L1（水平沙面，无沙丘曲面） | ❌ 无 | 0 视觉输入 |

---

## 2. 底座与支撑能力状态

| 模块 | 位置 | 状态 | 说明 |
|------|------|------|------|
| **通用技法 + 用户介入** | `pipeline/technique.py` | ✅ 完成 | 先验→执行→校准→复核；4 个介入点按 stage 精确匹配 |
| **契约体系** | `pipeline/schemas/` | ✅ 完成 | 6 层统一契约（含 `level`/`building_id`/`level_base_y`/`SceneMesh.walls` 共享池） |
| **LLM 接入管道** | `xasset/llm/` | ✅ 完成 | 薄翻译层（Anthropic 协议 + Ollama）；端点感知视觉检查 + `[Unsupported Image]` 与思考吃光 token 兜底 + `check_llm_ready()` 自检 |
| **场景分类** | `scene/classify.py` | 🟡 L1 | `classify_scene` / `resolve_scene_type`（用户指定优先）；5/5 实测通过，缺系统样本集验证 |
| **硬约束 & 国标** | `tools/constraint/` | ✅ 框架完成 | 7 条硬约束 + 22 条 GB 条款；99 套自有户型违规率 4.0% |
| **软规则框架** | `tools/quality/` | 🟡 部分 | 3 条实现 + 12 条占位（待 layout 产出）；仅 house 有 `rules.json` |
| **几何算法库** | `tools/geometry/` | ✅ 完成 | 轮廓跟踪/简化/正交化（含拓扑守卫）、ear-cut（已修 CW 索引 bug）、2D→3D 拉伸、整栋墙带并集偏移 `walls.py`（1111 行，37 测试） |
| **可视化与评估** | `xasset/viz/` | ✅ 完成 | 真实 ppm 叠加对比图、扫描线精确多边形 IoU + 几何贪心匹配（替换了旧 AABB 近似） |
| **数据源与外部数据** | `data/sources.json`、`external/` | 🟡 框架完成 | 失败根因已记录；**RPLAN / Structured3D 尚未申请，CubiCasa5K / OSM 尚未下载** |
| **产品形态（CLI/页面/插件）** | `docs/debug-visualization.md` | ⬜ 未启动 | 旧失效 `debug/` 与 `products/` 已清理（~1070 行），待核心管线达 L2 后按契约重建 |

---

## 3. 已识别并直接纠正的不合理 / 不可行 / 预期质量差项（2026-12-21）

详细分析见 [`docs/stages/understand-plan.md`](stages/understand-plan.md) §1：

| # | 原缺陷 / 不合理任务 | 为什么纠正 | 现行决定 |
|---|--------------------|-----------|---------|
| **C1** | 实拍照片用「8×8 网格让 LLM 选格子拼多边形」 | 混淆**透视视角**与**俯视平面图**，2D 照片格子不是俯视轮廓；且 8×8 极粗 | 区分俯视航拍（SAM+VLM）与第一人称透视照片（VLM 拓扑推理/布局估计→2D 俯视轮廓重建） |
| **C2** | 纯 Python 零依赖硬做彩图颜色聚类、草图闭运算、通用室外分割 | 彩图家具/纹理/阴影必然过分割；草图断线闭运算会糊死门洞；把内核零依赖强加给视觉侧是自断双臂 | **依赖分层**：内核轻量，理解侧允许通过 optional-dependencies 接入 OpenCV / SAM 等成熟工具 |
| **C3** | 九宫格自然语言方位词匹配给 mask 标类型 | 同图实测在 1/7~3/7 剧烈波动，频繁把客厅/卫生间错配 | 改用 **Set-of-Mark（编号叠加图 → VLM 按编号直接标类型并读图上文字）** |
| **C4** | 用同源阈值 `gray>200` 的白空间算 IoU（`_measure_iou.py`） | 用分割器自己的假设评估自己（自证循环）+ 图外空白污染 | 删除临时脚本；改用**独立真值**（CubiCasa5K SVG / OSM / 精标样本） |
| **C5** | 仅靠最大区域 = fallback `[8, 25]` m² 中值猜尺度 | 公寓与别墅全被缩成 ~17m²，面积误差不可能达标，连带破坏面积硬约束 | 升级为**三级尺度来源**（用户尺寸 > 图纸标注/参照物 > 带 `estimated` 标记的 fallback） |
| **C6** | `mountain` / `desert` 默认继承 house 的 `ThresholdRegionSegmenter` | 室内黑白户型图阈值器不适用于自然地形图，传 `drawing` 会乱切 | 改为 `StubSegmenter`；诚实标明 5 室外场景为 L1 |

---

## 4. 按新推进范式排定的下一步（先调研/定标准，再分发）

遵循 `docs/workflow.md`：每项先由主对话完成**调研与可行性评估 → 定契约与量化验收标准 → 确认重点**，再决定主线实施或分发 Subagent。

### 近期主攻：**将 `understand` 从 L1 推进到 L2（高质量、可调整）**

| 顺位 | 任务 | 性质 | 分发前主线门禁 |
|------|------|------|--------------|
| **P0-1** | **修 C6**：`mountain`/`desert` 默认分割器改为 `StubSegmenter`（+ 清理冗余 `data/wild/` 确认） | 缺陷修复 | 主线直接修并加回归测试 |
| **P0-2** | **修 C3**：实现 **Set-of-Mark（编号叠加图）→ VLM 语义标注** | 质量核心 | 主线定叠加图格式、JSON schema、验收标准（样本图连续 3 次 ≥ 85%）→ 分发 Subagent |
| **P0-3** | **修 C4**：调研并接入 **CubiCasa5K（免申请 SVG）** 小样本作为独立真值，跑出首个可信 IoU 基线 | 调研 + 数据 | 先只读调研获取方式与 SVG 格式 → 定转换契约 → 分发脚本 |
| **P0-4** | **修 C5**：三级尺度来源（用户尺寸 / VLM 读图纸标注与门宽参照 / `scale_confidence` 标记） | 质量核心 | 主线定 `constraints` 与 `attrs.scale` 契约 → 分发 |
| **P1-1** | **打通文字描述输入**：LLM 推空间拓扑（气泡图）→ 纯 Python 确定性 2D 布局求解器 | 新输入路线 | 主线定拓扑 schema 与验收标准（合法 100%、邻接 ≥ 85%、面积误差 ≤ 15%）→ 分发 |
| **P1-2** | **只读调研**：彩色图纸 & 手绘草图的 OpenCV / SAM 本机（8GB 显存）可行性与实测对比 | **只读调研** | 先出调研报告与预期质量评估，确认后再立项实现 |
| **P1-3** | **扩展用户调整**：在 `set_type` 基础上补「改尺度/层高、删除区域、合并区域」（含硬约束重检） | 能力补齐 | 主线定 `StructuredCorrection` 操作集契约 → 分发 |
| **P2** | **`geometry` 可视化验收（OBJ 导出）** + 启动 **`layout` 阶段规划** | 下游推进 | 等 `understand` 核心质量达标后进入 |

---

## 5. 技术演进备忘（2026-12）

架构只依赖标准 Anthropic Messages 协议 + Protocol 适配器，模型升级不破坏上层：
- **DeepSeek（2026-10/11/12）**：V4.1-Flash-1017 降本提速；公司代理 `deepseek-v4-pro` 映射 `deepseek-flash` 支持看图（思考模式需给足 `max_tokens ≥ 3000`）；DeepSeek 官方端点只有 `deepseek-flash` 支持图（`deepseek-v4-pro` 会把图静默替换为 `[Unsupported Image]`，适配器已拦截）。
- **OpenAI GPT-6.3 Astra & Skydive（2026-12-11 / 12-14）**：GPT-6.3 成本大幅下降且原生音视频理解，但代码/具身基准仍有 ~32% 失败率——**校准与硬约束兜底的价值不变**；Skydive 的流式边看边改交互对未来「产品形态阶段的实时用户介入」有参考价值。
- **多用户商业代理**：已调研确认采用 **LiteLLM Gateway**（自托管 MIT，原生支持 `/v1/messages` + virtual keys + 计费限额 + BYOK），不自造轮子（详见 `docs/llm-environments.md`）。
