# 任务进度与全量推进路线

> 定位：**真实进度快照 + 6×6 缺口全景 + T 型四波次路线（Wave 1–4）**。
> 更新：**2026-12-22**
> 门禁与各级分发规范见 [`docs/workflow.md`](workflow.md)；架构与确定/不确定切分见 [`docs/architecture.md`](architecture.md)。

---

## 0. 核心数字快照

| 指标 | 当前数值 | 说明 |
|------|---------|------|
| 单元测试 | **608 passed, 1 skipped** | 全绿，不依赖真实网络/外部大数据集 |
| 代码规模（`xasset/`） | **13,010 行** | 纯 Python 内核 |
| 场景配置（`data/<scene>/scene.json`） | **6/6 已建** | house / urban / rural / mountain / ocean / desert（室外 5 类先验为经验初值） |
| 真实 LLM 接入 | ✅ **已跑通** | 公司代理 `127.0.0.1:15721`（`ANTHROPIC_AUTH_TOKEN`）看图+复核+分类+纠错实测可用 |
| 外部公开数据集 | **0 个已下载** | 仅自有 99 套室内户型 + 1 张公开测试图 |
| `understand` L2 达标项 | **2/10 达标** | 边界诚实 ✅、确定性 ✅；其余 8 项部分完成或待测（见 `stages/understand-acceptance.md`） |

> **成熟度图例**（[workflow.md §3](workflow.md)）：
> **L0** 占位空壳 · **L1** 仅 `scene_vector` / 合成数据跑通 · **L1+** 有单点真实数据但关键质量未达标 · **L2** 多样本真实输入 + 量化指标达标

---

## 1. 全场景 × 全 Stage 成熟度与核心缺口矩阵（6 × 6）

### 1.1 成熟度总览

| Stage \ 场景 | **house 室内** | **urban 城市** | **rural 乡村** | **mountain 山林** | **ocean 海洋** | **desert 沙漠** |
|---|---|---|---|---|---|---|
| **1. `understand`** | 🟡 **L1+** | 🟡 L1 | 🟡 L1 | 🟡 L1 | 🟡 L1 | 🟡 L1 |
| **2. `geometry`** | 🟡 **L1+** | 🟡 L1 | 🟡 L1 | 🟡 L1（仅平板） | 🟡 L1 | 🟡 L1（仅平板） |
| **3. `layout`** | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 |
| **4. `surface`** | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 |
| **5. `accessory`** | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 |
| **6. `stylize`** | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 | ⬜ L0 |

### 1.2 逐 Stage 需求、场景差异与主要缺口

| Stage | 核心职责（不确定优先 LLM / 确定交算法） | 六类场景关键差异 | 当前主要缺口 |
|---|---|---|---|
| **1. `understand`** | 场景与输入分类 → 区域划分+语义+轮廓语义 → 用户自然语言调整 | house（房间/门窗/层高）；urban（道路/广场/绿地/建筑高）；rural（农田/村舍/起伏）；mountain（海拔跨度/软边界）；ocean（负水深/航道）；desert（沙丘起伏/软边界） | 语义波动（待改 SoM）；无独立真值 IoU；尺度靠猜；彩图/草图/航拍/透视实拍/文字未打通；轮廓开口语义全空；用户调整缺删/合/拆/改尺 |
| **2. `geometry`** | 2D 轮廓+elevation → 3D 网格（结构意图 LLM / 几何拉伸与拓扑算法） | house（整栋共享墙带+多层楼板共享+门窗洞口）；urban/rural（贴地基底+建筑体块/屋顶/水盆）；mountain/ocean/desert（连续起伏高度场/海床/沙丘曲面） | 缺 OBJ/glTF 导出验收；不支持带洞多边形剖分；无门窗开洞布尔减；mountain/desert 仅水平平板，无连续起伏地形网格 |
| **3. `layout`** | 区域主体摆放 + 开口要素落地（选品与意图 LLM / 碰撞与净宽求解） | house（家具组+门窗+12 条软规则）；urban（建筑/行道树/车位/日照消防）；rural（院落/果树/农田）；mountain（林木集群/坡度林线）；ocean（船只/礁石/吃水深）；desert（绿洲棕榈/营地） | 6 场景全 L0；缺轻量资产尺寸目录；缺 2D 布局可视化；house 12 条软规则占位未实现 |
| **4. `surface`** | 表面覆盖与基底材质（选材与和谐度 LLM / 表面枚举与 UV 平铺算法） | house（地板/墙/顶）；urban（沥青/铺装/草坪/幕墙）；rural（耕土/泥路/瓦顶）；mountain（按坡度海拔混合）；ocean（水面着色/海床）；desert（波纹沙/砾石/岩面） | 6 场景全 L0；缺基础材质词表目录与覆盖完整性校验 |
| **5. `accessory`** | 小尺度点缀散布（选品与密度 LLM / 泊松盘·沿边采样·支撑面防穿模） | house（依附桌面/墙面）；urban（沿道路边缘线性分布路灯长椅）；rural（院边聚类）；mountain/desert（自然泊松噪声）；ocean（浅滩/航道成对） | 6 场景全 L0；缺通用散布算法与与 `layout` 避让校验 |
| **6. `stylize`** | 风格化：材质参数/灯光/相机（视觉基调 LLM / 参数映射与无遮挡机位） | house（窗光+室内主灯+1.6m 人眼视角）；urban（日光/夜景+街景/鸟瞰）；mountain/desert（大气雾/低角度强对比光）；ocean（水下衰减与焦散） | 6 场景全 L0；缺风格预设库与自动机位防遮挡算法 |

### 1.3 横切基础设施缺口

| 横切能力 | 现状 | 缺失影响 |
|---|---|---|
| **1. 统一分类→管线入口** | ✅ W1.1 已完成 | `Pipeline.run_auto()` 自动串联 `classify_scene` → 按场景分发，低置信/失败显式拒绝 |
| **2. 独立评测真值集**（CubiCasa5K SVG / OSM） | ❌ 缺失 | 质量无法客观量化与防退化 |
| **3. 3D 导出与可视化**（OBJ/glTF + layout 2D） | 仅 `understand` 有 2D 叠加图 | `geometry`/`layout` 无法目视验收 |
| **4. 轻量资产 & 材质元数据库**（JSON 外置） | ❌ 缺失 | 阻塞 Wave 2 的 `layout`/`surface`/`accessory` |

---

## 2. 已确认的 T 型四波次推进路线（Wave 1–4）

严格按 [workflow.md](workflow.md) 的 **M1–M4 四道门禁 + L0/L1A/L1B/L1C 各级分发** 执行：**先竖再横、先标杆后外扩，不把 L1 堆成山**。

```
Wave 1（当前）：夯实 understand（house 达 L2 + 补多类典型输入 + 可调整）
      ↓
Wave 2：纵贯 house 全六层标杆（understand → geometry → layout → surface → accessory → stylize，全链路 L2 + 3D 导出）
      ↓
Wave 3：横扩高价值室外场景（urban / rural 达 L2：视觉分割/OSM + 起伏/屋顶 + 复用 Wave 2 通用骨架）
      ↓
Wave 4：自然地貌深化（mountain / ocean / desert 连续地形/海床/沙丘曲面 + 产品形态 CLI/Web 封装）
```

### Wave 1 详细排期（当前执行波次）

| 批次 | 任务 | 推进层级 | 退出门禁（M4 量化标准） | 状态 |
|---|---|---|---|---|
| **W1.1** | 修 C6（`mountain`/`desert` 改 `StubSegmenter`）+ 删冗余 `data/wild/` + 串联 `classify_scene` 到管线入口 | L0 主线直接做 | `mountain`/`desert` 不再用阈值分割器；`data/wild/` 无残留；`run_auto` 分类→分发跑通；全量测试绿 | ✅ 已完成 |
| **W1.2** | **Set-of-Mark（编号叠加图）→ VLM 语义标注**（修 C3）+ **三级尺度来源**（修 C5） | L0 定契约 → **并行派 2 个 L1B Subagent** | 样本图 `region_type` 连续 3 次准确率 ≥ 85%；显式总面积误差 ≤ 5%，无依据标 `scale_confidence="estimated"` | ⏳ 契约就绪，待 M2 确认后派发 |
| **W1.3** | **独立真值基线**（CubiCasa5K 免申请 SVG）+ **用户几何调整**（删/合并/改尺度+硬约束重检） | L1A 先调研真值 → **并行派 2 个 L1B Subagent** | ≥ 3 张真实户型图独立真值 IoU 出数；3 项调整实测生效且 100% 过硬约束 | ⬜ |
| **W1.4** | **纯文字描述 → 拓扑 → 2D 布局生成** + **只读调研：彩图/草图/航拍 OpenCV & SAM 适配** | 并行：1 个 L1B（文字）+ 1 个 **L1A 只读调研**（视觉） | 文字 10 用例 100% 合法、邻接 ≥ 85%、面积误差 ≤ 15%；调研报告给出本机实测耗时/精度与选型 | ⬜ |
| **W1.5** | 按 W1.4 调研结论落地 **彩图/草图/航拍视觉适配** + **透视实拍拓扑重建** | M1/M2 确认后再分发 | 覆盖主要典型输入，不支持形态 100% 显式拒绝 | ⬜ |

### Wave 2–4 里程碑摘要
- **Wave 2（house 全链路 L2 标杆）**：① `geometry` 补 OBJ/glTF 导出 + 带洞剖分 + 门窗开洞；② 建轻量资产/材质 JSON 元数据库；③ 实现 `layout`（LLM 意图 + 碰撞/净宽求解 + 12 条软规则 + 2D 布局图）；④ 实现场景无关的通用 `surface` / `accessory` / `stylize` 骨架并在 house 端到端产出完整可渲染 3D 场景。
- **Wave 3（urban / rural 横扩到 L2）**：复用 Wave 1 视觉分割适配器与 OSM 真值；补连续地块起伏与建筑屋顶/路口；配置化接入 Wave 2 通用 `layout`/`surface`/`accessory`/`stylize` + 补室外专属约束（日照间距、消防通道、沿边路灯散布）。
- **Wave 4（mountain / ocean / desert 深化 + 产品形态）**：补通用高度场/TIN 连续地形与曲面生成模块；复用通用表面混合与泊松散布；按契约封装 CLI / Web 交互页（含实时自然语言调整闭环）。

---

## 3. 已识别并直接纠正的 6 项不合理 / 不可行项（2026-12-21）

| # | 原缺陷 / 不合理任务 | 纠正后方案 | 落实批次 |
|---|---|---|---|
| **C1** | 实拍照片用 8×8 网格让 LLM 选格子拼多边形（混淆透视与俯视） | 区分俯视航拍（SAM+VLM）与第一人称透视照片（VLM 拓扑推理/布局估计→俯视重建） | W1.4 / W1.5 |
| **C2** | 纯 Python 零依赖硬做彩图颜色聚类/草图闭运算/通用室外分割 | **依赖分层**：内核轻量，理解侧允许通过 optional-dependencies 接入 OpenCV / SAM 等 | W1.4 / W1.5 |
| **C3** | 九宫格自然语言方位词匹配给 mask 标类型（波动 1/7~3/7） | 改用 **Set-of-Mark（编号叠加图 → VLM 直接按号标注并读图上文字）** | **W1.2** |
| **C4** | 同源阈值 `gray>200` 白空间自证 IoU（已删 `_measure_iou.py`） | 改用**独立真值**（CubiCasa5K SVG / OSM / 工具精标样本） | **W1.3** |
| **C5** | 仅靠最大区域 = fallback `[8, 25]` m² 中值猜尺度 | **三级尺度来源**（用户尺寸 > 图纸标注/门宽参照 > 带 `estimated` 标记的 fallback） | **W1.2** |
| **C6** | `mountain`/`desert` 误继 house `ThresholdRegionSegmenter`；冗余 `data/wild/` | 改为 `StubSegmenter`；删 `data/wild/`；5 室外场景如实标 L1 | ✅ **W1.1 已完成** |

---

## 4. 底座与技术演进备忘

- **已有底座**：通用技法与 4 介入点（`technique.py`）、6 层统一契约（`schemas/`）、多环境 LLM 管道（`llm/`，含端点感知视觉检查与思考吃光 token 兜底）、场景分类器（`scene/classify.py`）、7 条硬约束 + 22 条 GB 国标（99 套自有户型违规率 4.0%）、几何库（轮廓/拓扑守卫/ear-cut/拉伸/`walls.py` 1111 行）、扫描线精确 IoU 与真实 ppm 叠加图（`viz/`）。
- **模型演进（2026-12）**：公司代理 `deepseek-v4-pro` 映射 `deepseek-flash` 看图实测可用（`max_tokens ≥ 3000`）；DeepSeek 官方仅 `deepseek-flash` 支持图；GPT-6.3 Astra（2026-12-11）降本但仍有 ~32% 失败率，校验与约束价值不变；Skydive（2026-12-14）流式边看边改可供 Wave 4 实时交互参考；多用户商业代理确认采用自托管 **LiteLLM Gateway**（详见 `docs/llm-environments.md`）。
