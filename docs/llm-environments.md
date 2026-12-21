# LLM 商业形态与多环境配置

> 定位：**产品层面的 LLM 接入决策** + 开发/运行环境的具体配置。
> 更新：2026-09

---

## 0. 两个独立的问题

**必须分清，否则会混在一起想：**

| 问题 | 是什么 | 影响 |
|------|--------|------|
| **谁帮你写代码**（Harness） | 开发工具 | 与产品无关，可自由选 |
| **产品跑起来调谁**（LLM） | 产品能力 | 涉及成本、商业、安全 |

本文档只讲第二个。

---

## 1. 商业形态：三种选择

| 形态 | 用户怎么配 | 我们赚什么 | 我们承担什么 |
|------|-----------|-----------|------------|
| **A. BYOK**（自带 key） | 填自己的 key | 卖软件/订阅 | 无 LLM 成本 |
| **B. 我们代理** | 零配置直接用 | **按次/订阅赚差价** | 成本、限流、合规、可用性 |
| **C. 混合** | 默认我们的，可切自己的 | 两者都可 | 复杂度 |

### 1.1 成本结构（决定可行性）

实测估算（DeepSeek 官方：单图上限 1024 tokens）：

| 阶段 | 调用次数 | tokens |
|------|---------|--------|
| 单次 understand（前置理解 + 复核） | 2 | ~3500 |
| **完整六层管线**（将来） | 10~15 | **2万~4万 / 场景** |

**结论：一个场景约 2~4 万 tokens，成本在"分"的量级。**

> 这让 B（代理）在商业上**完全可行**——我们承担得起，且能按次收费。

### 1.2 决策：默认 B（代理），支持切 A（BYOK）

| 理由 | 说明 |
|------|------|
| **BYOK 门槛高** | 让用户去申请 key、学配置，会流失大量用户 |
| **代理能变现** | 按次收费是真正的商业模式 |
| **企业要 BYOK** | 大客户要求数据不出内网、成本可控 |
| **数据敏感场景** | 部分客户不愿把图发给第三方 |

### 1.3 代理不是"免费转发"，要承担五件事

| 责任 | 具体问题 |
|------|---------|
| **成本失控** | 用户狂刷 → 我们替它付钱 → **必须有配额** |
| **密钥管理** | 我们的 key 泄露 = 全盘皆输 |
| **可用性** | 上游挂了，用户找的是我们 |
| **合规** | 用户图数据经过我们，**要明确告知并授权** |
| **多供应商** | DeepSeek / Anthropic 切换与故障转移 |

> **重要修正**：这五件事**不用自己写**，LiteLLM 已经全做了。
> 见下面第 2 节。

---

## 2. 用 LiteLLM 实现代理（成熟方案）

### 2.1 为什么是 LiteLLM

这是业界成熟方案（MIT 开源、可自托管）。**我们需要的每项能力它都有**：

| 我们需要 | LiteLLM 对应功能 |
|---------|----------------|
| 用户零配置（代理模式） | **Virtual keys**：每用户发一个虚拟 key |
| 成本控制 | **Spend tracking** + **Budgets**（按 key/team/user） |
| 多供应商切换 | 100+ providers |
| 故障转移 | **Load balancing, fallbacks, retries** |
| 数据合规 | **Guardrails**：PII 脱敏、内容过滤 |
| 可观测 | 日志到 Langfuse / Datadog / OpenTelemetry |
| **BYOK** | 用户自己的 key 也能作为 deployment 接入 |

### 2.2 关键：它提供 Anthropic 格式端点

官方文档明确：`/v1/messages` 端点

> Use LiteLLM to call all your LLM APIs in the Anthropic `v1/messages` format.

该端点下支持：Cost Tracking ✅ / Fallbacks ✅ / Loadbalancing ✅ / Guardrails ✅ /
**所有 provider**（openai / anthropic / bedrock / vertex / gemini / azure...）

**所以我们的产品代码完全不用改**——还是调 Anthropic 协议。

### 2.3 整体架构

```
┌─────────────────────────────────────────────────┐
│ 我们的产品（xasset）                              │
│   调用 Anthropic /v1/messages  ← 代码一行不改      │
└───────────────────┬─────────────────────────────┘
                    ↓
┌─────────────────────────────────────────────────┐
│ LiteLLM Gateway（自托管）                         │
│   · 每用户一个 virtual key                        │
│   · 按 key/team/user 记花费 + 设预算               │
│   · 多 provider 故障转移                          │
│   · PII 脱敏 / 内容过滤                           │
└───────────────────┬─────────────────────────────┘
                    ↓
        DeepSeek / Anthropic / 本地 Ollama
```

### 2.4 落地成本很低

```bash
# 部署（Docker 一条命令）
docker run -p 4000:4000 litellm/litellm-proxy

# 产品配置（就这三行）
export ANTHROPIC_BASE_URL="http://我们的网关:4000"
export ANTHROPIC_API_KEY="sk-发给用户的虚拟key"
export XASSET_LLM_MODEL="deepseek-flash"
```

**这就实现了「默认代理 + 可切 BYOK + 计费 + 配额」，不用自己写账户体系。**

### 2.5 三种形态在 LiteLLM 下的实现

| 形态 | 配置方式 |
|------|---------|
| **我们代理**（默认） | 用户拿我们的 virtual key，`BASE_URL` → 我们的网关 |
| **BYOK** | 用户把 `BASE_URL` 改成官方 + 自己的 key |
| **本地** | `BASE_URL` → Ollama |

**产品代码全不区分**——都是环境变量。

### 2.6 什么时候才需要它

| 阶段 | 要不要 LiteLLM |
|------|---------------|
| 现在（CLI / 开发） | ❌ 不需要，环境变量足够 |
| 单用户自用 | ❌ 不需要 |
| **多用户 / 要收费** | ✅ **必须** |

> 提前知道有这条路就行——**不要自己造轮子写账户和计费**。

---

## 3. 开发/运行环境配置

### 3.1 四个环境对照

| 环境 | 端点 | 模型 | 鉴权 |
|------|------|------|------|
| **公司**（当前） | `http://127.0.0.1:15721` | `deepseek-v4-pro` → 映射 `deepseek-flash` | **`ANTHROPIC_AUTH_TOKEN`**（Machine 级） |
| **家里 · DeepSeek** | `https://api.deepseek.com/anthropic` | **`deepseek-flash`** | `x-api-key` |
| **家里 · Anthropic** | `https://api.anthropic.com` | `claude-sonnet-4-5` | `x-api-key` |
| **本地** | `http://127.0.0.1:11434` | `llama3.2:3b` | 无需 |
| OpenAI（GPT-6.3 Astra） | `https://api.openai.com/v1` | `gpt-6.3-astra` | `x-api-key` / OpenAI key |

> **OpenAI 也能接**：我们的 `AnthropicAdapter` 走 Anthropic 协议，
> 而 OpenAI 提供兼容入口；但目前未实测，**换用前先跑 `check_llm_ready()`**。
> GPT-6.3 Astra 的成本约为 Claude 的 1/11，是**值得尝试的备选**。

**公司环境实测可用（2026-12-07）**：真实户型图跑通，7 区域、3 个类型标对、7.3 秒。

> **易踩的坑**：新开的 shell 可能没继承 Machine 级环境变量，
> 导致 `check_llm_ready()` 报"未配"。手动注入即可：
> ```powershell
> $env:ANTHROPIC_AUTH_TOKEN = [Environment]::GetEnvironmentVariable('ANTHROPIC_AUTH_TOKEN','Machine')
> $env:ANTHROPIC_BASE_URL   = [Environment]::GetEnvironmentVariable('ANTHROPIC_BASE_URL','Machine')
> ```

### 3.2 为什么代码不用改

实测核实（2026-09）：

| 环境 | 协议 | 依据 |
|------|------|------|
| 公司代理 | Anthropic Messages | `POST /v1/messages` 返回 **422**（端点存在，非 404） |
| DeepSeek | Anthropic 兼容 | 官方文档：`x-api-key` **Fully Supported**，`image` block 格式一致 |

**同一份 `AnthropicAdapter` 两边通用。**

### 3.3 配置命令

**macOS（家里）**：

```bash
# 写进 ~/.zshrc
export ANTHROPIC_BASE_URL="https://api.deepseek.com/anthropic"
export ANTHROPIC_API_KEY="sk-你的key"
export XASSET_LLM_MODEL="deepseek-flash"
source ~/.zshrc
```

**Windows（公司）**：

```powershell
# 这些通常已由 IT 配在 Machine 级，一般不用重设
setx ANTHROPIC_BASE_URL "http://127.0.0.1:15721"
setx ANTHROPIC_AUTH_TOKEN "<内网 token>"
setx XASSET_LLM_MODEL "deepseek-v4-pro"
```

> **注意**：公司代理的 `deepseek-v4-pro` 和 DeepSeek 官方的**不是同一个模型**。
> 代理会把请求映射到 `deepseek-flash`（支持看图），实测可用。

### 3.4 验证

```bash
python -c "from xasset.llm import check_llm_ready; check_llm_ready(probe=True)"
```

---

## 4. 三个必须知道的坑（都已处理）

### 坑 1：模型名在不同端点行为不同

DeepSeek 会把 `claude-*` 映射到自己的模型：

| 端点 | 你传的 | 实际用的 | 能看图 |
|------|--------|---------|--------|
| DeepSeek | `claude-opus-4` | `deepseek-v4-pro` | ❌ **静默丢图** |
| DeepSeek | `claude-sonnet-4-5` | `deepseek-flash` | ✅ |
| Anthropic | `claude-opus-4` | `claude-opus-4` | ✅ |

**代码已处理**：`model_supports_vision(model, base_url)` **必须同时看端点和模型名**。

### 坑 2：`deepseek-v4-pro` 不支持图片，且**不报错**

官方原文：`deepseek-v4-pro does not process images and replaces them with the text [Unsupported Image]`

**代码已处理**：适配器检测响应中的 `[Unsupported Image]`，直接报错而不是拿占位文本去猜。

### 坑 3：静默降级（最容易误判）

`understand` 的大脑在 LLM 不可用时返回空先验**且不报错**（有意设计，避免阻断流程）。

**很容易误判成"功能没做"**。

**自查**：`check_llm_ready()`

---

## 5. 环境变量总表

| 变量 | 作用 | 默认 |
|------|------|------|
| `ANTHROPIC_API_KEY` | 云端鉴权 | 无 |
| `ANTHROPIC_AUTH_TOKEN` | 同上（代理常用） | 无 |
| `ANTHROPIC_BASE_URL` | 端点地址 | 官方 |
| `XASSET_LLM_MODEL` | 云端模型名 | `claude-sonnet-4-5` |
| `OLLAMA_HOST` | 本地地址 | `127.0.0.1:11434` |
| `XASSET_OLLAMA_MODEL` | 本地模型 | `llama3.2:3b` |

**优先级**：构造参数 > 环境变量 > 默认值

---

## 6. 迁移检查清单

```
[ ] 1. git clone
[ ] 2. uv sync
[ ] 3. uv run pytest                 # 238 个测试，不依赖 LLM
[ ] 4. 配 LLM 环境变量
[ ] 5. python -c "check_llm_ready()" # 确认后端可用
[ ] 6. python scripts/run_understand.py data/test_images/sample_floorplan.jpg
```

**第 3 步是关键**：全部测试都不依赖真实 LLM，
所以新机器即使没配 key 也能验证代码本身没问题。

---

## 7. 待办（等做多用户产品时）

| 项 | 方案 | 触发条件 |
|----|------|---------|
| 代理网关 | **LiteLLM 自托管**（不要自己写） | 要做多用户 / 收费 |
| 用户级配置 | LiteLLM virtual key | 同上 |
| 计费与配额 | LiteLLM spend tracking + budgets | 同上 |
| 数据合规声明 | 自己写（代理模式下必须） | 同上 |
| 成本监控告警 | LiteLLM 日志 → Langfuse/Datadog | 有真实用户后 |

> **关键认知**：这五项里**只有"数据合规声明"要自己写**，
> 其余用 LiteLLM 现成能力。
>
> 架构上产品代码不用改——仍是"配 `BASE_URL` + `API_KEY`"。

---

## 8. 设计上必须守住的边界

无论哪种形态（代理 / BYOK / 本地），这三条不变：

| 边界 | 说明 |
|------|------|
| **接口只认 `LLMRequest` / `LLMResponse`** | 上层 Stage 不关心背后是谁 |
| **能力声明先检查** | 不支持看图就明确拒绝，不静默错 |
| **失败要显式** | 降级到空先验时要能查到（用自检） |

这三条是**产品代码能跨环境不变**的根本原因。
