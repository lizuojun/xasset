# understand 阶段验证基线

> 定位：**里程碑验证结果的存档**。保留"某一次成功跑通"的完整证据，用于将来对比改进。
> 更新：2026-09

---

## 为什么保留这些文件

`out/` 是每次运行都会覆盖的工作目录，不进版本库。
但**里程碑式的验证结果需要保留**——否则将来无法回答"改进到什么程度了"。

这份基线记录的是 **understand 阶段第一次跑通真实户型图** 的结果。

---

## 基线内容

| 文件 | 说明 |
|------|------|
| `sample_floorplan_compare.png` | 原图 vs 识别轮廓的并排对比图 |
| `sample_floorplan_contours.png` | 纯轮廓线框图 |
| `sample_floorplan_regions.json` | 阶段产物（7 个区域的完整数据） |

---

## 运行条件

| 项 | 值 |
|----|-----|
| 日期 | 2026-09 |
| 输入图片 | `data/test_images/sample_floorplan.jpg`（842×569，Wikipedia） |
| 输入类型 | `drawing`（图纸） |
| 场景 | `house` |
| 分割器 | `ThresholdRegionSegmenter`（阈值 200，最小面积 2000px，排除贴边连通域） |
| 几何后处理 | 简化容差 0.05m，正交化开启（15°） |
| 语义标注 | **空实现**（`StubLabeler`）→ 全部 `unknown` |

**复现命令**：

```bash
python scripts/run_understand.py data/test_images/sample_floorplan.jpg --out out
```

---

## 基线结果

| 指标 | 值 |
|------|-----|
| 分割区域数 | **7** |
| 面积范围 | 0.66 ~ 19.02 m² |
| 轮廓顶点数 | 13 ~ 35 |
| 区域类型 | 全部 `unknown`（标注未接入） |

**目视核对**（对比图右半部分）：

| 图中的房间 | 对应区域 | 面积 |
|-----------|---------|------|
| Eat-in Kitchen（含上部八角凸出） | region_2 | 8.91 m² |
| Formal Living / Formal Dining | region_0 | 19.02 m² |
| Laundry / Storage | region_4 | 4.18 m² |
| 1/2 Bath | region_5 | 1.93 m² |
| Family | region_3 | 7.05 m² |
| Entrance | region_1 | 9.51 m² |
| （小块，可能是 Pantry） | region_6 | 0.66 m² |

> **轮廓准确贴合房间边界**，这一条已通过目视确认，但**尚未量化**（没有真值 IoU）。

---

## 已知局限（写在这里，避免误以为已经做好了）

| 局限 | 原因 |
|------|------|
| 区域类型全是 `unknown` | `StubLabeler` 未接入 |
| 面积不准 | 尺度用"最大区域典型面积"反推，不是真实测量 |
| 只测了 1 张图 | 泛化性未知 |
| 对比图对齐是"铺满"算法 | 不是精确的像素映射 |
| 轮廓略外扩 | 取"白空间"，墙厚未扣除 |

**量化验收标准** → `docs/stages/understand-acceptance.md`

---

## 怎么用这份基线

**将来改进后**，跑同样的命令，对比：

```bash
python scripts/run_understand.py data/test_images/sample_floorplan.jpg --out out_new
```

然后对比：
- 区域数是否变化（应该还是 7，变了说明分割行为改了）
- 轮廓形状是否更贴合（看图）
- `region_type` 是否从 `unknown` 变成真实类型（接入标注后）
- 面积是否更准确（如果引入了参照物法）

**任何一项改善，都应该更新或新增一份基线**，而不是覆盖旧的——
旧的记录了"改进前是什么样"，是判断进步的参照。

---

## 待补充的基线

| 缺什么 | 为什么需要 |
|--------|-----------|
| 硬约束通过率 | 现在就能测，还没测 |
| 端到端耗时 | 现在就能测，还没测 |
| 真值 IoU | 需要人工标注 1 张图 |
| 多张不同风格的图 | 验证泛化性 |
