# xasset 文档索引

> **不知道看哪份？先看这一页。**
> 更新：2026-12-22

---

## 我想……

| 我想知道…… | 看这里 |
|------------|--------|
| **系统是怎么设计的、为什么这么设计** | [`architecture.md`](architecture.md) |
| **怎么在这个项目里推进任务与分发 subagent**（范式/协作/验收/规范） | [`workflow.md`](workflow.md) |
| **现在做到哪了（L0/L1/L2）、纠正了什么、下一步做什么** | [`task-progress.md`](task-progress.md) |
| **每个 Stage 的输入输出字段是什么** | [`stage-io-contract-spec.md`](stage-io-contract-spec.md) |
| **迭代怎么收敛、"不够好"怎么判定** | [`iteration-convergence.md`](iteration-convergence.md) |
| **硬约束的数值依据是哪条国标** | [`constraint-standard-references.md`](constraint-standard-references.md) |
| **本机能不能跑某个模型** | [`env-capabilities.json`](env-capabilities.json) |
| **公司/家里怎么切换 LLM 配置** | [`llm-environments.md`](llm-environments.md) |
| **understand 整体规划、不合理项纠正与验收标准** | [`stages/`](stages/) |

---

## 文档清单

| 文档 | 讲什么 | 什么时候看 |
|------|--------|-----------|
| **architecture.md** | 理念（A+B 融合、LLM 时代产品形态）、四层大脑、六层 Stage、契约 | 理解设计意图 |
| **workflow.md** | 两级闭环推进范式（主对话 × Subagent）、质量分级（L0/L1/L2）、依赖分层、数据与测试规范 | 推进任务 / 派 Subagent 前 |
| **task-progress.md** | 真实进度快照（6×6 矩阵、成熟度分级）、已纠正的不合理项、下一步顺序 | 想知道进展与下一步 |
| **stage-io-contract-spec.md** | 六层契约的完整字段定义 | 写 Stage / 改契约 |
| **iteration-convergence.md** | 三类"不满意"、软规则、收敛判据 | 设计 Stage 内部逻辑 |
| **constraint-standard-references.md** | 22 条国标依据（带条款号） | 定硬约束数值 |
| **env-capabilities.json** | 硬件 / 依赖 / API 支持情况 | 判断可行性 |
| **llm-environments.md** | 公司/家里/本地的 LLM 配置切换、商业代理（LiteLLM）与排错 | 换机器、配 key、调不通 |
| **debug-visualization.md** | 可视化能力 + 产品形态设计记录 | 做可视化/产品形态 |
| **stages/understand-plan.md** | understand 整体规划、典型输入可行性方案、6 项不合理做法纠正与 T1–T8 任务表 | 规划与推进 understand |
| **stages/understand-vision-route.md** | understand 的视觉路线与几何后处理设计 | 做 understand 几何侧 |
| **stages/understand-acceptance.md** | understand 的 10 维 L2 验收标准与防造假纪律 | 验收 understand |

---

## 调研文档（research/）

| 文档 | 讲什么 |
|------|--------|
| `foundation-models-multimodal/` | 主流大模型/多模态能力边界（写 prompt 前对照） |
| `public-datasets-survey/` | 公开数据集候选、可转性、许可 |
| `scene-recognition-from-raw-input/` | 输入识别技术选型（图片/文字/图纸各用什么模型） |

---

## 常用命令

```bash
# 跑测试（集成测试缺数据时自动 skip）
pytest

# 端到端：一张图 → 轮廓 → 对比图
python scripts/run_understand.py data/test_images/sample_floorplan.jpg

# 探测本地环境能力
python scripts/probe_env.py
```

---

## 文档维护原则

为避免文档膨胀（曾一度达到 17 份、3675 行，接近代码 70%）：

| 原则 | 说明 |
|------|------|
| **按用途分，不按话题分** | 同一用途的内容合并到一份，不因为"讨论过"就新建 |
| **一份文档只回答一类问题** | 想查进度就只翻 task-progress，不掺杂设计 |
| **过时的直接删** | 历史记录留在 git 里，不留在 docs 里 |
| **能压缩就压缩** | 8 个指标不需要 200 行 |

**新文档加进来之前先问：这个内容能不能并进现有文档？**
