# 调试、可视化与产品形态

> 定位：**可视化需求与产品形态的记录**。删掉的代码在这里留下"将来该长什么样"。
> 更新：2026-09

---

## 0. 现状：可视化能力在哪

| 能力 | 位置 | 状态 |
|------|------|------|
| understand 轮廓绘制 | `xasset/viz/contour_plot.py` | ✅ |
| 轮廓叠原图对比 | `xasset/viz/overlay.py` | ✅ |
| 精度指标 IoU | `xasset/viz/metrics.py` | ✅ |
| 端到端验证脚本 | `scripts/run_understand.py` | ✅ |
| **geometry 导出 OBJ** | — | ⬜ **待实现** |
| **layout 布局图** | — | ⬜ **待实现** |
| **产品形态（插件/软件/页面）** | — | ⬜ **待实现** |

---

## 1. 为什么删掉了旧 `debug/` 模块

**原模块**：`xasset/debug/`（dump.py + renderers/house/*），约 520 行。

**删除原因**：

| 问题 | 说明 |
|------|------|
| **代码已失效** | 引用改名的 `MeshBuildOutput`（现为 `GeometryOutput`），整个模块无法导入 |
| **接口过时** | `products/cli/debug_run.py` 用旧的 `run(ctx)`，新接口是 `run(inputs)` |
| **功能被取代** | understand 的出图能力已被 `viz/` 覆盖，且 `viz/overlay.py` 更强（能叠原图对比） |

**教训**：契约重构时漏改了这里，说明这类"外围工具"容易在重构中被遗忘。删掉比留着坏的更安全——坏的代码会误导后来者。

---

## 2. 待重建的能力

### 2.1 geometry：导出 OBJ（3D 模型）

**需求**：把 `GeometryOutput` 的 `SceneMesh` 导出成标准 OBJ 文件，能用 Blender 等工具打开检查。

**原实现思路**（`mesh_obj.py` 已删，此处记录）：

```
SceneMesh
  ├── regions[].floor / ceiling    → 各写一个 group
  └── regions[].walls[].submeshes  → 各写一个 group

OBJ 格式：
  v  x y z         顶点
  vn nx ny nz      法线
  vt u v           UV
  f  v/vt/vn ...   面（注意 OBJ 索引从 1 开始）
  g  <group_name>  分组
```

**实现时要适配的新契约**：
- `GeometryOutput`（不是旧的 `MeshBuildOutput`）
- `SubMesh` 有 `vertices` / `normals` / `uvs` / `faces`

**建议位置**：`xasset/viz/mesh_export.py`

### 2.2 layout：布局平面图

**需求**：把 `LayoutOutput` 画成平面图，看摆放结果。

**原实现思路**（`layout_2d.py` 已删，此处记录）：

```
底图：understand 的区域轮廓
叠加：layout 的 placed_elements（按其 element_type 用不同颜色/形状）
标注：每个元素的位置编号或类型名
```

**实现时要适配的新契约**：
- `LayoutOutput.placed_elements`（不是旧的 `placed_groups`）
- `LayoutOutput.placed_features`（不是旧的 `doors`/`windows`/`curtains`）

**建议位置**：`xasset/viz/layout_plot.py`

### 2.3 通用：多 Stage 产物一次性 dump

**需求**：跑完整个管线后，一次性输出所有 Stage 的可视化结果。

**原实现**：`debug_dump(ctx)` 遍历 `STAGE_RENDERERS` 字典。

**建议的新做法**：不重建通用 dump，而是每个 Stage 有独立的可视化脚本（更简单，也避免"外围工具被遗忘"的老问题）：

```
scripts/
├── run_understand.py     ✅ 已有
├── run_geometry.py       ⬜ 待建
└── run_layout.py         ⬜ 待建
```

---

## 3. 设计原则（避免重蹈覆辙）

| 原则 | 说明 |
|------|------|
| **可视化放在 `viz/`，不放在 Stage 里** | Stage 只管算法，测 Stage 时不需要装 matplotlib |
| **每个 Stage 一个独立验证脚本** | 避免"通用 dump 一坏全坏" |
| **脚本用新契约** | 契约变了就更新脚本，写测试防止再忘 |
| **对比优先** | 能叠原图就叠原图，纯线框图不如对比直观 |

---

## 5. 产品形态（设计记录，待实现）

### 5.1 三种形态

每个 Stage 都是**独立产品单元**，可用三种形态交付：

| 形态 | 宿主 | 例子 |
|------|------|------|
| **插件** | 嵌入宿主应用 | Blender 布局插件、浏览器理解插件 |
| **软件** | 独立进程 | 场景生成 CLI / 桌面应用 |
| **页面** | 浏览器 | 风格化预览页、整体管线控制台 |

**同一份实现可同时封装成三种形态**——两轴（实现方式 × 产品形态）正交。

### 5.2 核心约束：产品只依赖契约

```
✅ 正确：产品 → 输入输出契约（schemas/） → 引擎
❌ 错误：产品 → 直接 import Stage 内部实现
```

**为什么**：
- Stage 内部实现会变（换分割器、换 LLM），产品不该跟着改
- 契约是唯一稳定接口

### 5.3 为什么删掉了旧的 `products/`

**原内容**：`products/cli/`、`products/layout_blender/`、`products/layout_omniverse/`，约 550 行。

**删除原因**（三重问题）：

| 问题 | 具体表现 |
|------|---------|
| **代码失效** | 用旧接口 `stage.run(ctx)`，现为 `run(inputs)` |
| **引用不存在的字段** | `scene_mesh.vertices` / `.faces`（SceneMesh 只有 `regions` / `floor_offset`） |
| **字段已改名** | `placed_groups` → `placed_elements` |
| **架构过时** | 直接拼 Stage、绕过契约，违反 5.2 的约束 |

**教训（与删 `debug/` 相同）**：
> 契约重构时，**外围代码最容易忘**。坏的代码比没有更危险——它会误导后来者。

### 5.4 将来重建时的要求

| 要求 | 说明 |
|------|------|
| **通过契约调用** | 不 import Stage 内部类，只用 `schemas/` |
| **写契约测试** | 契约变了测试失败，而不是运行时崩溃 |
| **先做一种形态** | 别一次做三种；建议先 CLI（最简单），再页面，最后插件 |
| **依赖可选** | `bpy` / omniverse SDK 不应进主依赖，用 optional-dependencies |

### 5.5 建议的重建顺序

| 阶段 | 做什么 | 前置条件 |
|------|--------|---------|
| 1 | CLI 形态（`xasset run --input x.png --out y/`） | 至少 understand 可用 |
| 2 | 页面形态（上传图 → 看轮廓 → 纠正） | 同上 + 可视化 |
| 3 | 插件形态（Blender） | layout/geometry 实现后 |
| 4 | Omniverse 扩展 | 同上 |

> **不要提前做插件**：Blender/Omniverse 依赖重、调试慢，
> 而理解/布局阶段用 CLI + 页面就能验证。

---

## 6. 相关文档

- 可视化能力现状 → `docs/stages/understand-vision-route.md`
- 验收标准（含"可观测"维度）→ `docs/stages/understand-acceptance.md`
- 结果核验原则 → `docs/architecture.md` 7.4 节
- 两轴正交（产品形态轴）→ `docs/architecture.md` 第四节
