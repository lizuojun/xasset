# 多环境配置（公司 / 家里 / 本地）

> 定位：**同一份代码如何在三种 LLM 环境间切换**。
> 更新：2026-09
> 关联：`docs/workflow.md`（环境能力）、`xasset/llm/diagnostics.py`（自检）

---

## 0. 核心结论

**代码不用改，只改环境变量。**

实测验证（2026-09）：

| 环境 | 端点 | 协议 | 代码适配 |
|------|------|------|---------|
| **公司**（本地代理） | `http://127.0.0.1:15721` | Anthropic Messages 标准 | ✅ 已支持 |
| **家里**（官方 API） | `https://api.anthropic.com` | 同上 | ✅ 已支持 |
| **本地 Ollama** | `http://127.0.0.1:11434` | Ollama API | ✅ 已支持 |

**为什么能通用**：公司代理走的是 **Anthropic Messages 标准协议**
（实测 `POST /v1/messages` 返回 422 而非 404，错误格式也是 Anthropic 标准）。
所以同一个 `AnthropicAdapter` 在两处都能用。

---

## 1. 三种环境对照

| 项 | 公司 | 家里 | 本地 Ollama |
|----|------|------|------------|
| 端点 | `127.0.0.1:15721` | `api.anthropic.com` | `127.0.0.1:11434` |
| 鉴权 | 内网账号 + **模型授权** | `x-api-key` | 无需 |
| 看图 | ✅ | ✅ | ❌（3B 模型） |
| 需要 VPN | ✅ | ❌ | ❌ |
| 成本 | 公司承担 | 自己付 | 免费 |

**关键差异**：公司是**按模型名授权**的。实测报过错：

```
403 permission_error: No permission to use model 'test',
    user lizuojun01 not authorized, please contact administrator
```

所以**模型名必须与公司授权的名字一致**，否则连不上。

---

## 2. 家里怎么配

### 2.1 一次性配置（PowerShell）

```powershell
setx ANTHROPIC_API_KEY "sk-ant-你的key"
setx ANTHROPIC_BASE_URL "https://api.anthropic.com"
setx XASSET_LLM_MODEL "claude-sonnet-4-5"
```

**配完必须重开终端**（`setx` 不影响当前会话）。

### 2.2 验证

```powershell
python -c "from xasset.llm import check_llm_ready; check_llm_ready(probe=True)"
```

期望输出：

```
[OK] Anthropic  端点=https://api.anthropic.com  模型=...  key=已配  能力=[vision,json]  可达=True
```

### 2.3 临时切换（不改全局）

```powershell
$env:ANTHROPIC_API_KEY="sk-ant-xxx"
$env:ANTHROPIC_BASE_URL="https://api.anthropic.com"
python scripts/run_understand.py data/test_images/sample_floorplan.jpg
```

---

## 3. 环境变量总表

| 变量 | 作用 | 默认 |
|------|------|------|
| `ANTHROPIC_API_KEY` | 云端鉴权（官方） | 无 |
| `ANTHROPIC_AUTH_TOKEN` | 云端鉴权（代理常用） | 无 |
| `ANTHROPIC_BASE_URL` | 端点地址 | 官方 |
| `XASSET_LLM_MODEL` | 云端模型名 | `claude-sonnet-4-5` |
| `OLLAMA_HOST` | 本地服务地址 | `http://127.0.0.1:11434` |
| `XASSET_OLLAMA_MODEL` | 本地模型名 | `llama3.2:3b` |

**优先级**：构造函数参数 > 环境变量 > 默认值

---

## 4. 常见问题自查

| 症状 | 原因 | 修法 |
|------|------|------|
| `key=未配` | 环境变量没设或没重开终端 | `setx` 后重开 |
| `可达=False` | 端点地址错 / 网络不通 | 检查 `ANTHROPIC_BASE_URL` |
| `403 No permission to use model` | 模型没授权（公司环境） | 换授权的模型名 |
| `401` | key 无效 | 检查 key |
| **静默返回空结果** | 大脑降级了（见下） | 跑自检确认 |
| Ollama `可达=False` | 服务没启动 | `ollama serve` |

### 最容易踩的坑：静默降级

**`understand` 的大脑在 LLM 不可用时会返回空先验，不报错。**

这是刻意设计（大脑不可用不该阻断整个流程），但**很容易误判成"功能没做"**。

**自查方法**：

```python
from xasset.llm import check_llm_ready
check_llm_ready()      # 一眼看出哪个后端可用
```

---

## 5. 迁移检查清单

换机器时按这个顺序：

```
[ ] 1. git clone 项目
[ ] 2. uv sync                        # 装依赖
[ ] 3. uv run pytest                  # 233 个测试应通过（不依赖 LLM）
[ ] 4. 配 LLM 环境变量
[ ] 5. python -c "check_llm_ready()" # 确认后端可用
[ ] 6. python scripts/run_understand.py data/test_images/sample_floorplan.jpg
```

**第 3 步是关键**：233 个测试**全部不依赖真实 LLM**，
所以新机器上即使没配 key，也能验证代码本身没问题。

---

## 6. 设计的可迁移性从哪来

| 做法 | 收益 |
|------|------|
| **用标准 HTTP 协议，不引 SDK** | 公司代理 / 官方 API / 本地服务都能接 |
| **端点走环境变量** | 换环境不改代码 |
| **能力声明**（vision / structured） | 不匹配就明确拒绝，不静默错 |
| **不可用时降级不崩** | 大脑挂了手还能干活 |
| **自检工具** | 配错一眼看出来 |

> **核心**：把"调用某个具体服务"变成"按契约调用任意兼容服务"。
