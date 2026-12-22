# understand 阶段整体规划与方案纠正

> 定位：**understand 阶段的目标、典型输入方案、不合理项纠正与可执行任务划分**。
> 更新：2026-12-22
> 关联：`understand-vision-route.md`、`understand-acceptance.md`、`docs/workflow.md`、`docs/task-progress.md`

---

## 0. 一句话目标

> **各种典型输入 → 正确分类到不同场景 → understand 得到高质量的区域划分与语义 → 根据用户描述可进一步修改这些区域划分和语义。**

整条链由三个环节构成，缺一不可：

```
任意典型输入（线条图纸 / 彩色图纸 / 手绘草图 / 概念设计图 / 俯视航拍 / 透视实拍 / 文字描述 / scene_vector）
      ↓
【① 分类】判出 scene_type（6 场景） + input_kind（输入形态）
      ↓
【② 理解】产出统一契约 SceneRegion 列表（高质量轮廓 + 语义 + elevation + scale_confidence）
      ↓
【③ 调整】根据用户自然语言，修改区域划分（改边界/合并/拆分/增删）与语义（改类型/高度）
```

**原则**：不要假设限制用户的输入。能力不足是系统待补齐的缺口，不是让用户迁就算法的理由；但在能力尚未覆盖前，必须**显式拒绝并说明原因**，绝不静默产垃圾。

---

## 1. 明显不合理 / 不可行 / 预期质量差项的直接纠正（2026-12-21 审视）

以下 6 项在之前的规划或实现中存在明显缺陷，**即日起废止原做法，按纠正后方案执行**：

| # | 原做法 / 原规划 | 为什么不合理 / 不可行 / 质量差 | **纠正后的正确方案** |
|---|----------------|------------------------------|---------------------|
| **C1** | **实拍照片 → 8×8 网格让 LLM 选格子拼多边形** | ① **混淆了透视视角与俯视平面**：手机实拍室内/街景是透视投影（近大远小、遮挡），图像上的 2D 格子**根本不是俯视 2D 平面轮廓（floorplan Polygon）**，直接拉伸出 3D 必然彻底变形；② 8×8 格子锯齿极粗 | **按投影性质分两条路**：<br>· **俯视/鸟瞰实拍（卫星/航拍）**：本身近似正交投影 → 走「VLM 粗定位 + 成熟视觉分割（SAM/Grounded-SAM 适配器）」提取精确多边形<br>· **第一人称透视实拍（室内/街景照片）**：走「VLM 空间拓扑与尺寸推理（或单目布局估计）→ 2D 俯视轮廓重建」，绝不把图像像素区域直接当俯视轮廓 |
| **C2** | **纯 Python 零依赖硬做彩图颜色聚类、手绘草图闭运算、通用室外分割** | 彩色户型图满是家具贴图/木纹/阴影/渐变，简单颜色聚类必然严重过分割且慢；真实拍照草图断线/光照不均，简单闭运算会把小房间和门洞糊死；**把“内核零依赖”教条强加给视觉理解侧是自断双臂** | **依赖分层**：架构内核与几何约束侧保持轻量；**理解侧（分割/预处理/OCR）允许通过 optional-dependencies + Protocol 适配器引入 OpenCV、SAM 等成熟视觉工具** |
| **C3** | **用「自然语言方位词九宫格距离 < 0.35」把 LLM 类型分配给 mask** | LLM 看原图不知 mask 编号，措辞微调就会错位（实测同图波动 **1/7 ~ 3/7**，甚至把 19m² 客厅标成走廊、1.9m² 卫生间标成客厅） | 改用 **Set-of-Mark（视觉编号叠加）**：先将 mask 编号 `R0, R1, ...` 清晰画在原图叠加图上，再把叠加图发给 VLM，让 VLM **按编号直接回答类型**（并直接读取图上文字标注如 "Eat-in Kitchen"） |
| **C4** | **用「同源阈值 `gray>200` 的全图白空间」算 IoU**（`_measure_iou.py`） | 用分割器自己的假设当真值属于**自证循环**；全图含图外空白导致 0.557 无意义，单区域包围盒又混入邻居导致虚低；目测手标也不客观 | 删除 `_measure_iou.py`；统一使用**独立真值**建基线（优先下载免申请的 **CubiCasa5K SVG 矢量标注** 与 **OSM 矢量真值**，辅以工具精标 2~3 张标准样本） |
| **C5** | **仅靠「最大区域 = fallback [8, 25] m² 中值」推断尺度** | 30m² 公寓和 300m² 别墅的最大房间都会被硬算成 ~16.5~19m²，面积误差不可能 ≤ 15%，会连带破坏硬约束与下游 `layout` | **三级尺度来源**：① 用户显式指定总面积/比例尺/单边尺寸 > ② VLM/OCR 读图纸标注或参照物（标准门宽 0.9m、比例尺）> ③ fallback 估算（必须标 `scale_confidence="estimated"`，向硬约束与用户显式提示） |
| **C6** | **`mountain` / `desert` 继承 house 的 `ThresholdRegionSegmenter`** | 这两个场景目前错误沿用了室内黑白户型图阈值分割器，传入 `input_kind="drawing"` 会乱切山林/沙漠图；且 5 个室外场景只跑了合成 `scene_vector` 却容易被误当成已完成 | ① 立刻把 `mountain`/`desert` 默认分割器改为 `StubSegmenter`；② 诚实标为 **L1 骨架跑通**，直到有真实视觉/数据验证才升 L2 |

---

## 2. 典型输入全景方案（可行性 + 预期质量 + 成熟度）

| 输入形态 | 投影性质 | 分类识别 | 区域划分 + 语义的正确路线 | 依赖要求 | 可行性与预期质量 | 当前状态 |
|---------|---------|---------|------------------------|---------|-----------------|---------|
| **scene_vector** | 俯视矢量 | 直接识别 | 规范化直译 + 场景 elevation 语义 | 无（纯 Python） | ✅ 精确（100%） | ✅ L1（6 场景可用） |
| **黑白线条图纸** | 俯视正交 | LLM / 用户 | 阈值+连通域（或 OpenCV 形态学增强去家具线）→ 轮廓后处理 → **SoM 编号叠加图交 VLM 标类型** → 复核 | 核心纯 Python（可选 OpenCV） | ✅ 高（目标 IoU ≥ 0.85，语义 ≥ 90%） | 🟡 L1→L2 冲刺中 |
| **彩色平面图 / 规划图** | 俯视正交 | LLM / 用户 | OpenCV 预处理（去文字/家具噪声、墙线/色块增强）或通用分割模型（SAM）→ 轮廓提取 → SoM 交 VLM 标类型 | **需 OpenCV / 视觉模型适配器** | ✅ 中高（目标 IoU ≥ 0.80，语义 ≥ 85%） | ⬜ 待调研与实现 |
| **手绘平面草图** | 俯视近似正交 | LLM / 用户 | OpenCV 自适应二值化 + 断线桥接 + 骨架/轮廓提取 → 强正交化/规整 → SoM 交 VLM 标类型 | **需 OpenCV** | 🟡 中（依赖草图清晰度；允许用户调整兜底） | ⬜ 待调研与实现 |
| **概念设计图（鸟瞰/平面）** | 俯视或斜轴测 | LLM / 用户 | 俯视按彩色规划图路线；斜视/透视按透视实拍路线（先由 VLM 判视角） | 视觉模型 + VLM | 🟡 中（以布局结构正确为主，细节交用户调） | ⬜ 待调研 |
| **俯视航拍 / 卫星图** | 俯视正交 | LLM / 用户 | **Grounded-SAM / SAM + VLM 语义标注**（先确认本地 8GB 显存或云端推理可行性） | **需视觉分割模型 / 云端推理** | ✅ 中高（自然边界允许多边形近似） | ⬜ 待调研选型 |
| **第一人称透视实拍图** | **透视投影** | LLM / 用户 | VLM 提取空间拓扑、相对尺度、开口与主要构件关系 → **拓扑转 2D 俯视轮廓算法**（进阶：接入单目室内布局估计模型） | VLM + 拓扑求解器 | 🟡 中（输出语义正确、比例合理的**可编辑俯视初稿**，不冒充精确测绘） | ⬜ 待设计 |
| **纯文字描述** | 无图像 | LLM 分类 | **LLM 输出空间拓扑图（气泡图：房间列表、面积目标、邻接关系、朝向）→ 确定性矩形/多边形布局求解器**（如切片树 / 约束布局）生成合法 `SceneRegion` | VLM/LLM + 纯 Python 求解器 | ✅ 中高（结构合法、邻接正确、面积误差 ≤ 10%） | ⬜ 方案明确，可立项 |

---

## 3. 环节 ③：用户可调整能力规划

当前已完成 **改类型（`set_type`）**（`corrections.py`，46 单测 + 真实 LLM 验收通过）。
完整的「区域划分与语义可调整」还需分步补齐：

| 调整操作 | 典型用户描述 | 当前状态 | 实现方式 |
|---------|------------|---------|---------|
| **改语义类型** | “region_2 是厨房”“最大那块其实是客厅” | ✅ **已实现并验收** | `corrections.py`：显式 id 本地归一，自然语言由 LLM 对号 |
| **改高度/海拔/场景参数** | “层高改成 3.2m”“总面积 110 平” | ⬜ 待做 | LLM 解析操作 → 更新 `elevation` 或触发尺度重算 |
| **合并区域** | “客厅和餐厅打通合并”“把 R1 和 R3 合成一块” | ⬜ 待做 | LLM 解析目标对 → 调用 `tools/geometry/` 多边形并集 |
| **拆分区域** | “把大客厅从中间分成客厅和书房” | ⬜ 待做 | LLM 解析切分方向/比例 → 多边形直线切割算法 |
| **删/增/微调边界** | “删掉 R6 那块误检”“R2 左边往外扩 0.5m” | ⬜ 待做 | 确定性几何编辑算子 + 硬约束重检 |

**硬纪律**：任何用户调整后，**必须重过硬约束校验门**（不允许改出非法自交多边形）。

---

## 4. 调研依据汇总（2026-12）

1. **VLM 空间定位（HiLoc NeurIPS 2026 / GETok CVPR 2026 / Auxiliary Reasoning arXiv 2509）**：
   - 直接让 VLM 输出文本坐标精度极差（相邻坐标 token 空间不连续，GUI grounding 仅 5.5%）；
   - 给图像叠加显式视觉锚点（网格 / 编号标记 Set-of-Mark）可大幅提升定位与指代准确率。
   - **落地推论**：不让 VLM 吐多边形坐标，而是 **用算法出候选 mask → 编号叠加（SoM）→ 让 VLM 按编号标语义与复核**。
2. **文字生成布局（FloorplanCoT / Prompt-to-Plan / ChatHouseLayout / CARD / TextPLAN）**：
   - 成熟路线一致采用 **「LLM 推房间拓扑/气泡图（类型、面积、邻接）+ 专门几何求解/生成落地多边形」**；
   - **落地推论**：与我们 Artist 范式完全契合，纯 Python 确定性拓扑→布局求解器完全可做且质量可控。

---

## 5. Wave 1 任务排期（对齐 `task-progress.md` 与 M1–M4 门禁）

| 批次 | 任务 | 层级 | 分发前主线门禁（M1/M2） | 退出门禁（M4 量化标准） |
|---|---|---|---|---|
| **W1.1** | 修 C6（`mountain`/`desert` 改 `StubSegmenter`）+ 删 `data/wild/` + 串联 `classify_scene` 入口 | **L0 主线** | 涉及共享入口与小缺陷，主线直接完成 | `mountain`/`desert` 均用 `StubSegmenter`；无 `data/wild/` 残留；分类→分发端到端跑通 |
| **W1.2A** | **Set-of-Mark（SoM）编号叠加图 + VLM 语义标注**（修 C3） | **L1B 执行** | 契约、隔离文件与标准见 §5.1 | `sample_floorplan.jpg` 连续 3 次 `region_type` 准确率均 ≥ 85%（≥ 6/7 对，0 严重错标）；离线单测全绿 |
| **W1.2B** | **三级尺度来源 + `scale_confidence` 标记**（修 C5） | **L1B 执行** | 契约、隔离文件与标准见 §5.2（与 W1.2A 文件零重叠，可并行） | 显式总面积/比例尺误差 ≤ 1%；参照物（门宽）误差 ≤ 10%；无依据必标 `scale_confidence="estimated"` |
| **W1.3A** | **独立真值基线**（CubiCasa5K 免申请 SVG 样本） | **L1A→L1B** | 先只读调研下载方式与 SVG 结构 → 定转换契约 | ≥ 3 张真实户型图独立真值 IoU 实测出数 |
| **W1.3B** | **用户几何调整扩展**（删/合并/改尺度 + 硬约束重检） | **L1B 执行** | 主线定 `StructuredCorrection` 操作集契约 | 3 项调整实测生效且调整后 100% 过硬约束 |
| **W1.4A** | **纯文字描述 → 拓扑 → 2D 布局生成** | **L1B 执行** | 主线定气泡图/拓扑 schema 与约束 | 10 用例 100% 合法、邻接 ≥ 85%、面积误差 ≤ 15% |
| **W1.4B** | **只读调研：彩图/草图/航拍 OpenCV & SAM 适配** | **L1A 只读** | 严禁写正式业务代码，只出《可行性与实测报告》 | 给出本机（8GB 显存）实测耗时、精度与选型建议 |
| **W1.5** | 落地彩图/草图/航拍视觉适配 + 透视实拍拓扑重建 | **L1B 执行** | 依据 W1.4B 调研结论过 M1/M2 后分发 | 覆盖主要典型输入，不支持形态 100% 显式拒绝 |

### 5.1 W1.2A 契约与隔离边界（Set-of-Mark 语义标注 — M2 就绪）
- **核心思路（不确定/确定切分）**：
  - *确定部分*：将分割出的每个 `RegionMask` 按 `region_0..N` 用醒目编号与半透明色块渲染到原图副本（纯 Pillow，零重依赖），保存临时 PNG 或 bytes；
  - *不确定部分*：将该编号叠加图发给 VLM，要求按编号直接返回 `{ "labels": { "region_0": { "region_type": "...", "raw_text": "...", "confidence": 0.9 } } }`（同时鼓励 VLM 读取图上原有文字标签如 `"Eat-in Kitchen"` / `"1/2 Bath"` 映射到词表）。
- **新增独立模块（文件零重叠）**：
  - `xasset/pipeline/stages/understand/som_labeler.py`（提供 `render_som_image(image_path, masks) -> Path/bytes` 与 `SomRegionLabeler.label(image, masks, *, scene_type) -> dict[str, str]`）
  - `tests/pipeline/test_som_labeler.py`（离线单测：渲染图尺寸/颜色/编号、JSON 解析、词表映射、未知词拒绝、LLM 不可用降级）
- **禁止触碰**：`scene_understand.py`（由 L0 主线在 M4 验收通过后接入替换 `_assign_types`）、`schemas/`、`registry.py`、`walls.py`、`scale_resolver.py`。
- **量化验收（M4）**：在 `sample_floorplan.jpg` 上用真实 LLM 连续跑 3 次，7 个房间（Living/Dining、Entrance、Kitchen、Family、Laundry、Bath、Pantry）类型匹配准确率每次 ≥ 85%（或对词表外如 Pantry/Laundry 保留精确 `raw_text` 且不误标成卧室/客厅）。

### 5.2 W1.2B 契约与隔离边界（三级尺度来源 — M2 就绪）
- **核心思路（确定部分与不确定部分分离）**：
  - **Level 1（`source="user"`, `confidence="exact"`）**：优先读取 `constraints` 中的显式尺寸：`total_area_m2`（总面积反推 `ppm = sqrt(sum(mask_px) / total_area_m2)`）、`pixels_per_meter`（直接给定）、或 `known_span_m`（指定某边/全图宽度）。
  - **Level 2（`source="reference"`, `confidence="high"`）**：若提供参照物（如标准门宽 `door_width_px` 对应 0.9m，或 VLM/OCR 提取的标注尺寸列表），用 `infer_scale_from_reference` 计算。
  - **Level 3（`source="fallback"`, `confidence="estimated"`）**：兜底沿用 `scene_config.largest_region_area()` 反推，但**强制标记 `confidence="estimated"`**，供硬约束与下游识别。
- **新增独立模块（文件零重叠）**：
  - `xasset/pipeline/stages/understand/scale_resolver.py`（提供 `ResolvedScale(scale: ScaleInfo, source: str, confidence: str, detail: str)` 与 `resolve_scene_scale(masks, scene_config, *, constraints=None, references=None) -> ResolvedScale | None`）
  - `tests/pipeline/test_scale_resolver.py`（覆盖三级优先级、非法/负值输入防护、精度误差验证 ≤ 1%、单/多区域一致性）
- **禁止触碰**：`scene_understand.py`（由 L0 主线在 M4 验收通过后接入）、`schemas/`、`registry.py`、`walls.py`、`som_labeler.py`。
