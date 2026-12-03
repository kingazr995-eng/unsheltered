# 08 · Phase 2 设计文档（待人工确认）

> 状态：**设计稿，未实施**。本文件写完后**没有改动任何代码**。
> 依据：Phase 1 现有实现（`git db6fac2`，51 测试通过）+ DeepSeek 官方文档（错误码、定价、Token 说明，2026-12 核对）。

---

## 0. 一页摘要

Phase 2 交付一个**可追踪、可换供应商、不花钱也能量错**的模型调用基础设施。六个模块：

```
调用方 ──▶ ModelGateway ──▶ (Prompt Registry)  ──▶ 渲染后 messages
                │                    │
                │                    └─ prompt_key + version + sha256
                ├──▶ BudgetGuard ──▶ Ledger(预算查询)
                ├──▶ RateLimiter + RetryingTransport ──▶ Provider(DeepSeek)
                ├──▶ ResponseValidator ──▶ validated_outputs（只到"待审"，永不 approved）
                └──▶ Usage Ledger ──▶ model_calls + model_attempts（只追加）
```

**与 Phase 1 的关系**：新增一个迁移（011）与一批新模块；**不改** 001—010、不改现有 51 个测试。
唯一触碰 Phase 1 的地方是 `config.py` 加字段（追加式，不改既有行为）和 `.env.example`
里的过期默认值 `deepseek-chat` → `deepseek-flash`（第 8 节第 5 条）。

---

## 1. 模块职责

### 1.1 Model Gateway

**职责**：唯一允许发起 LLM 请求的入口。业务代码不允许直接 HTTP。

做：解析 prompt → 渲染 → 预算检查 → 幂等检查 → 限流 → 重试 → 记录 → 校验 → 返回结构化结果。
不做：不拼业务提示词（那是 Prompt Registry 的事），不解释语义，不写知识库。

**供应商可换的关键**：调用方只见 `ChatRequest` / `ChatResult`，不见 HTTP 与字段名。
加第二个供应商 = 新增一个 `ChatProvider` 实现 + 一条 `model_providers` 记录，不动调用方。

### 1.2 Provider Config

**职责**：把「模型名 / 地址 / 参数 / 超时 / 预算」全部外置到 `config/models.yaml`。

硬规则：
- 配置文件里**只有密钥的环境变量名**（`api_key_env: DEEPSEEK_API_KEY`），没有密钥本体
- 启动时校验：未知模型、缺失环境变量、非正数限制 → 直接 `ConfigError`，不带病启动
- 业务代码里**不允许出现模型名**（第 3 条要求）。模型名只出现在配置与数据库记录里

### 1.3 Retry / Timeout / Rate Limit

**重试分类（依据官方错误码）**：

| HTTP | 分类 | 重试 | 处理 |
|---|---|---|---|
| 400 Invalid Format | `InvalidRequest` | ❌ | 多半是 prompt 渲染 bug，重试无意义，直接报 |
| 401 Auth | `AuthError` | ❌ | 立即告警 |
| **402 Insufficient Balance** | `CreditsExhausted` | ❌ | **熔断**：本次进程内停止所有后续调用 |
| 413 Too Large | `PayloadTooLarge` | ❌ | 需要切块，重试只会再失败 |
| 422 Invalid Params | `InvalidRequest` | ❌ | 同 400 |
| 408 / 429 / 500 / 503 / 504 | `Transient` | ✅ | 指数退避 + 全抖动；429 有 `Retry-After` 则优先用 |
| 连接错误 / 读超时 | `Transient` | ✅ | 同上 |
| 200 但内容空/JSON 不合法 | `InvalidOutput` | ⚠️ 最多 1 次 | 记为独立尝试，不覆盖首次结果 |

**上限**：`max_attempts: 3`（可配，硬上限 5）。总耗时 = `total_timeout`，到点即放弃。
**退避**：`base 500ms × 2^(n-1)`，上限 8s，全抖动（避免同一时刻重试撞车）。

**限流**：令牌桶（QPS）+ 并发上限（信号量）。单进程内有效；跨进程/多机要换 Redis，**Phase 2 不做**，文档写明。

### 1.4 Usage Ledger

**两张表，粒度不同**：

- `model_calls`：**一次逻辑调用一行**。含 request_id、幂等键、模型、prompt 版本与哈希、
  输入/输出 token、缓存命中 token、估算费用、状态、重试次数、总耗时、错误码。
- `model_attempts`：**一次物理请求一行**。含 attempt_no、HTTP 状态、单次耗时、是否可重试、退避毫秒。

为什么要分开：只看 `model_calls` 无法回答"它重试了三次，每次是谁的错"。

**状态机**：`in_flight → success | failed | invalid_output | budget_blocked`。
`in_flight → 终态` 允许一次更新；**终态之后禁止任何更新**（触发器）。

### 1.5 Prompt Registry

**表**：`prompt_keys`（key、角色、说明）+ `prompt_versions`（版本、正文、sha256、变量 schema、默认参数、状态、变更记录）。

规则：
- 正文与 sha256 **不可变**（触发器禁改）；要改 → 新增 version
- `status`：`draft → active → retired`，同一 key 同时只有一个 `active`
- 渲染是严格替换：变量缺失 → 报错，不静默留空（避免"提示词缺一段还是照跑"）
- 每次调用把 `prompt_version_id + sha256` 写进 `model_calls`，输出可回溯到**具体字节**

### 1.6 Response Validator

**四级校验，全过才算通过**：

| 级 | 检查 | 失败含义 |
|---|---|---|
| L1 传输 | 非空、`finish_reason != length`（截断告警） | 模型没答完 |
| L2 结构 | JSON Schema（jsonschema） | 格式不符，不能解析 |
| L3 领域 | 按 validator 定：kind ∈ 六类、statement ≤ 500、locator 合正则、source_id 必须在本次请求提供的清单内、条目数上限 | 结果不可用 |
| L4 政策 | 数据库兜底：`provenance='ai'` 的记录**不可能**是 `approved` | 越权写入 |

失败 → `validated_outputs.status='rejected'` + `model_calls.status='invalid_output'`。
通过 → `status='quarantine'`，**等人工审核**；Phase 2 绝不自动写 `knowledge_units`。

---

## 2. 数据流

```
① 调用方：gateway.complete(ChatRequest(request_id, idempotency_key, prompt_key,
                                          prompt_version, variables, actor))
② 幂等：按 idempotency_key 查 model_calls → 命中则直接返回上次结果（不发请求）
③ 解析 prompt：key+version → body + sha256 + 变量 schema
④ 渲染：变量严格替换；缺变量 → PromptRenderError（不重试）
⑤ 预算：SUM(今日/本月 cost_estimated) + 本次预估 → 超限 → status=budget_blocked（不发请求）
⑥ 限流：等待令牌
⑦ 写入 in_flight 行（model_calls）——先落库再发请求，崩溃也能看到
⑧ 调用 Provider（超时 + 重试）；每次物理请求写 model_attempts
⑨ 汇总：tokens 用官方返回（权威），cost 由价格表估算
⑩ 校验：ResponseValidator → validated_outputs
⑪ 收尾：model_calls 置终态（此后不可改）
⑫ 返回 ChatResult（含 request_id、文本、结构化 JSON、usage、cost、retry_count、validation）
```

**关键取舍**：⑦ 先落库再请求。代价是崩溃时会留下 `in_flight` 孤儿行，
收益是"所有异常可追踪"（第 10 条要求）成立。清理靠 `WHERE status='in_flight' AND started_at < now()-interval '1 hour'` 的人工巡检，不自动删。

---

## 3. API 接口（Python 层，Phase 2 不做 REST）

```python
# 唯一对外入口
gateway = ModelGateway(config, conn_factory)
result: ChatResult = gateway.complete(
    ChatRequest(
        request_id=uuid4(),                 # 调用方生成，用于追踪
        idempotency_key="ED-RES-0007:extract:v3",  # 可选；重复调用不重复计费
        prompt_key="researcher.extract",
        prompt_version=3,                   # 或 "latest"（仅 dev，见 §8-8）
        variables={"question": "...", "sources": "..."},
        actor="researcher-agent",
    )
)

result.text          # 原始文本
result.data          # 校验通过后的结构化数据（dict），未通过为 None
result.validation    # ValidationResult(ok, violations, validator_version)
result.usage         # input_tokens / cached / output_tokens（官方返回值）
result.cost          # Decimal 估算费用 + cost_basis='price_sheet'
result.retry_count   # 重试次数
```

**Registry**：`render(prompt_key, version, variables) -> Rendered(body, sha256, params)`
**Validator**：`validate(validator_key, payload, context) -> ValidationResult`
**Embedding（本次不做，仅定接口边界）**：`EmbeddingService.embed(texts) -> list[list[float]]`，
与 Gateway **无共同父类、无共享代码、无共享表**（第 3 节要求 1）。

---

## 4. 数据库变更（迁移 011，只增不改）

| 表 | 作用 | 关键约束 |
|---|---|---|
| `model_providers` | 供应商登记 | `name` 唯一；`base_url` 必填；`enabled` |
| `model_prices` | 价格表 **6 档**（见下） | `UNIQUE(provider, model, tier, period, effective_from)`；金额 `numeric(14,8)`，禁止 float |
| `prompt_keys` | prompt 分组 | `key` 唯一 |
| `prompt_versions` | 版本正文 | `UNIQUE(key, version)`；**正文与 sha256 不可改**（触发器）；同 key 仅一个 active（部分唯一索引） |
| `model_calls` | 调用账本 | `request_id` PK；`idempotency_key` 唯一（可空）；**终态后不可改**（触发器） |
| `model_attempts` | 物理尝试 | `UNIQUE(request_id, attempt_no)`；只追加 |
| `validated_outputs` | 校验结果 | `request_id` 唯一；`status IN (quarantine,rejected,accepted)`；`raw_text` 默认 `access='restricted'` |

**价格表为什么是 6 档**（官方定价事实，不是我加的复杂度）：

```
deepseek-flash：
  输入（缓存命中）  峰 $0.006 / 谷 $0.003   每 1M tokens
  输入（缓存未命中）峰 $0.300 / 谷 $0.150
  输出             峰 $1.200 / 谷 $0.600
峰时 = UTC 01:00–04:00 与 06:00–10:00，周一至周五，不含中国法定节假日
```

所以 `tier` ∈ (input_cache_hit, input_cache_miss, output)，`period` ∈ (peak, off_peak)。
**节假日表**必须进配置（`config/holidays.yaml`），否则节假日全部按峰时计价，成本高估一倍。

**新增触发器**（复用 Phase 1 的 `forbid_hard_delete` / `forbid_update`）：

1. `model_calls_finalize_only`：只允许 `in_flight → 终态`；终态后 UPDATE 报错
2. `prompt_versions_immutable`：`body` / `body_sha256` 不可改
3. `ai_output_never_approved`：向 `knowledge_units` 插入 `provenance='ai'` 且 `review_state='approved'` → 拒绝（第 7 条要求的数据库兜底）

**估算 vs 实际**：官方只返回 token，不返回金额 → token 是**实际值**（`cost_basis='token_actual'`），
金额是**估算值**（`cost_basis='price_sheet'`）。两件事分列存储，不混在一个字段里。

---

## 5. 配置方案

`config/models.yaml`（新增，无密钥）：

```yaml
providers:
  deepseek:
    protocol: openai_chat
    base_url: https://api.deepseek.com
    api_key_env: DEEPSEEK_API_KEY          # 只有变量名
    timeouts: {connect_s: 5, read_s: 120, total_s: 180}
    retry:    {max_attempts: 3, base_ms: 500, max_ms: 8000, jitter: full}
    limits:   {max_concurrency: 4, qps: 2}
    models:
      deepseek-flash:
        context_limit: 1000000
        max_output: 384000
        supports_json: true
        default_params: {temperature: 0.3, max_tokens: 8192, thinking: false}

budget:
  scope: default
  daily_usd: 2.00
  monthly_usd: 30.00
  on_exceed: block          # block | warn

pricing:
  currency: USD
  peak_hours_utc: [[1, 4], [6, 10]]
  peak_weekdays: [1, 2, 3, 4, 5]        # 1=周一
  holidays_file: config/holidays.yaml
```

`.env` 追加：`DEEPSEEK_MODEL=deepseek-flash`（Phase 2 起以配置为准，环境变量可覆盖）。
**校验时机**：`load_settings()` 之后、Gateway 构造时一次性校验，失败即退出。

---

## 6. 错误处理

统一的异常树（都在 `errors.py`）：

```
UnshelteredError
├── ConfigError              （启动期，已有）
├── ProviderError            （有 http_status）
│   ├── AuthError            401
│   ├── CreditsExhausted     402   ← 触发熔断
│   ├── InvalidRequest       400/422
│   ├── PayloadTooLarge      413
│   └── TransientError       408/429/5xx/网络/超时  ← 唯一可重试
├── PromptError              （未知 key/版本、缺变量、渲染失败）
├── BudgetExceeded           （未发请求即拒绝）
├── OutputInvalid            （校验未通过）
└── IdempotencyConflict      （同 key 不同参数）
```

三条硬规矩：
1. **异常必须落到 `model_calls.status`**，不允许"吞掉异常返回空字符串"
2. 异常消息经过 `redact()`，**密钥、Authorization 头、完整 prompt 正文**一律脱敏
3. `CreditsExhausted` 触发进程级熔断：后续调用直接失败并写明原因，不再打网络（402 还会再扣不了钱，但会污染日志与告警）

---

## 7. 安全边界

| 边界 | 做法 |
|---|---|
| 密钥 | 只从环境变量；`config.safe_summary()` 只报"是否设置"；日志过滤器拦截 `sk-[A-Za-z0-9]{10,}` |
| 出站 | 只允许 `providers.*.base_url` 里的主机；重定向禁止（`follow_redirects=False`） |
| 日志 | request_id 必带；prompt 正文与响应全文**不进日志**，只进库（`access='restricted'`） |
| 数据出境 | 送进模型的文本会离开本机 —— **`private`/`restricted` 笔记禁止进入 messages**（与 `00_SYSTEM/06-版权与隐私.md` 一致），Gateway 侧做前置断言 |
| 权限 | 无 `DELETE`、无 `TRUNCATE`；账本表终态不可改 |
| 未验证状态 | Docker 相关一律标"未验证"，不得因 Phase 2 交付而改写 |

**需要你确认的一条**：把研究资料片段发给 DeepSeek 属于数据出境。
我的建议：Phase 2 只接**你自己写的 prompt 与公开资料**，真实书籍正文在 Phase 3 引入前先做脱敏规则。

---

## 8. 待你确认的 8 个决策

| # | 决策 | 我的建议 | 不确认的后果 |
|---|---|---|---|
| 1 | 新增依赖 `httpx` + `jsonschema` | 同意。成熟、可注入 transport（测试不用真网络） | 用 stdlib 自写，代码量翻倍、可测性差 |
| 2 | 价格表按 6 档 + 节假日文件 | 同意 | 成本估算系统性偏差（工作日峰谷算错→误差 2 倍） |
| 3 | `model_calls` 允许 `in_flight→终态` 一次更新 | 同意（否则崩溃无记录） | 账本要么不可信、要么崩溃丢记录 |
| 4 | 预算超限默认**阻断** | 阻断 | 只提醒等于没有上限 |
| 5 | `.env.example` 的 `DEEPSEEK_MODEL` 改为 `deepseek-flash` | 必须改 | Phase 1 里写的是 `deepseek-chat`，官方现名不同，不改则全部 400 |
| 6 | thinking 模式默认关（抽取任务）/ 开（分析任务） | 按 prompt 配置，不全局默认 | 默认开：延迟↑ 输出 token↑，抽取稳定性↓ |
| 7 | 是否入库保存模型原始响应（`validated_outputs.raw_text`，`restricted`） | 存 | 没有原文就无法复现校验失败，也无法事后追责 |
| 8 | 是否允许 `prompt_version="latest"` | 仅 `APP_ENV=dev` 允许，生产强制指定版本 | 生产用 latest 会让历史调用不可复现 |

---

## 9. 测试计划（真实运行，不靠静态检查）

**原则**：全程不联网、不花钱、不需要他的 API Key。
用 `ThreadingHTTPServer` 起一个**真实的本地假供应商**，让 httpx 走真实 socket、真实超时、真实重试。
数据库照旧用 pgserver（Phase 1 已验证的路径）。

| 文件 | 用例数（估） | 测什么 |
|---|---|---|
| `test_pricing.py` | 12 | 峰谷边界（UTC 00:59/01:00/03:59/04:00）、周末、节假日、缓存命中拆分、Decimal 精度、零 token |
| `test_retry_policy.py` | 10 | 500→重试成功、401 不重试、402 熔断、429 尊重 `Retry-After`、上限 3 次、退避上限 |
| `test_timeout.py` | 3 | 读超时→Transient→重试；总超时截断 |
| `test_gateway_ledger.py` | 8 | 一逻辑调用一行、attempts = retry+1、终态不可改、in_flight 可见 |
| `test_idempotency.py` | 4 | 同 key 只发一次（断言假服务器计数=1）、不同参数同 key → 冲突 |
| `test_budget.py` | 4 | 超日限 → 不发请求、status=budget_blocked；月限同理 |
| `test_prompt_registry.py` | 8 | 未知 key/版本报错、缺变量报错、sha256 稳定、正文不可改、同 key 唯一 active |
| `test_validator.py` | 10 | Schema 失败、领域规则失败、通过后状态为 quarantine、绝不写 approved |
| `test_security.py` | 4 | 日志无密钥、错误消息脱敏、重定向被拒、private 笔记进 messages 被拒 |
| `test_embedding_decoupled.py` | 2 | 导入图断言：`gateway` 不 import `embedding`；两者无共享表 |

**验收执行**：每个模块完成后跑 `pytest -q`，
把**真实输出**贴回 `docs/09-Phase2测试报告.md`；失败的写原因，不许改写结果。

**可选真机验证**（需要你提供 Key，且只跑 1 次、限制 max_tokens=32）：
`UNSHELTERED_LIVE=1 pytest tests/test_live_smoke.py -m live`
——验证的是"真实 401/402/200 的分支"，不是替代上面的测试。

---

## 10. 验收标准

| # | 项 | 标准 | 状态（实施后填） |
|---|---|---|---|
| 1 | 依赖关系 | 业务代码零硬编码模型名（全文搜索 `deepseek-` 只在配置/测试/迁移里出现） | 待做 |
| 2 | 配置校验 | 未知模型/缺 Key/负数限制 → 启动即失败 | 待做 |
| 3 | 重试上限 | 最多次数可配，硬上限 5，超限报错 | 待做 |
| 4 | 错误分类 | 10 类 HTTP + 网络 + 超时 + 内容非法，各有明确是否重试 | 待做 |
| 5 | 账本完整 | 一次调用 = 1 行 model_calls + N 行 attempts；含 request_id/模型/prompt 版本/tokens/耗时/状态/重试数 | 待做 |
| 6 | 幂等 | 同 key 重复调用 → 无第二个 HTTP 请求 | 待做 |
| 7 | 终态不可改 | 触发器拦住 UPDATE | 待做 |
| 8 | 费用区分 | token=实际（官方返回），金额=估算（价格表 + 版本号） | 待做 |
| 9 | 校验阻断 | 校验不过 → 不入库、返回 OutputInvalid | 待做 |
| 10 | 永不自动审核 | `provenance='ai'` + `approved` 被数据库拒绝 | 待做 |
| 11 | 密钥安全 | 日志/异常/DB 均无明文 Key（有测试） | 待做 |
| 12 | 解耦 | Gateway 与 Embedding 无导入关系、无共享表 | 待做 |
| 13 | 不破坏 Phase 1 | 原 51 测试仍全过；001—010 迁移未改 | 待做 |
| 14 | Docker | 继续标"未验证"，不因 Phase 2 而改写 | 保持 |

---

## 11. 实施顺序（确认后执行）

| 步 | 内容 | 完成判据 |
|---|---|---|
| 1 | 迁移 011 + 触发器 + `test_migrations_lifecycle` 扩展 | 集成迁移全过，原 51 测试不受影响 |
| 2 | `pricing.py` + `test_pricing.py` | 峰谷/缓存/精度用例全过 |
| 3 | `config`（models.yaml 解析与校验）+ 测试 | 缺项启动失败 |
| 4 | `prompt_registry` + 迁移中的表 + 测试 | 渲染严格、正文不可改 |
| 5 | `retry/ratelimit/transport` + 假供应商 + 测试 | 10 类错误分支覆盖 |
| 6 | `ledger` + `gateway` 串联 + 测试 | 账本完整、幂等成立 |
| 7 | `validators` + 测试 | 四级校验、拒写 approved |
| 8 | 端到端：假供应商 + 真库，跑一次完整链路 | 报告实测输出 |

每步之间跑全量测试并贴输出，**不合并步骤**。
