# UNSHELTERED · 全项目现状审计（2026-12-03 · Batch 2 开工前）

> 审计方式：只读。未修改源代码、配置、迁移与旧文档；未执行迁移；未改数据库记录；
> 未发起真实 API 请求；未安装依赖。
> 唯一新增物是本文件。
>
> 证据标记：`[FILE]` 文件路径 / `[DB]` 只读 SQL 结果 / `[CMD]` 命令输出 / `[TEST]` 测试结果
> 无法验证的标 **UNKNOWN** 或 **NOT_VERIFIED**，不推断为完成。

---

## 1. 当前项目总体状态

| 项 | 事实 | 证据 |
|---|---|---|
| 分支 / 提交 | `main`，8 次提交，工作区干净 | `[CMD] git log --oneline` |
| 代码规模 | Python 6482 行 / SQL 1452 行 / Markdown 3383 行 | `[CMD] git ls-files -z \| xargs -0 cat \| wc -l` |
| 源模块 | 14 个 Python 模块，2674 行（不含测试） | `[CMD] wc -l src/**/*.py` |
| 迁移 | 14 个（001—014），全部已执行 | `[DB] schema_migrations` 14 行 |
| 数据库 | PostgreSQL 16.2 + pgvector 0.6.2，31 表 + 1 视图 | `[DB]` |
| 测试 | **254**，全过（本轮实跑） | `[TEST] 254 passed in 3.14s` |
| 真实 API 验证 | 仅 2 次手工冒烟（2026-12-03 13:40），无自动化 | `[DB] model_calls` 2 行 |
| 业务工作流 | **零**（只有 schema 与约束） | 见第 9 节 |
| Docker | 未安装；Docker Hub 不可达 | `[CMD] command -v docker → 未安装`；`curl → HTTP 000` |

**一句话结论**：基础设施（数据库 + 模型调用 + 幂等）已成型并测试充分；
**业务流程一行代码都没有**，双核心目前只是表结构。

---

## 2. 当前真实架构

### 2.1 模块与职责（`[CMD] wc -l`）

| 模块 | 行数 | 职责 |
|---|---|---|
| `modelconfig.py` | 474 | 配置加载与校验（供应商/模型/超时/重试参数/预算/计价规则/节假日） |
| `ledger.py` | 373 | 写 `model_calls` / `model_attempts` / `provider_usage`；幂等抢占 |
| `gateway.py` | 340 | 单次调用编排：幂等抢占 → 发请求 → 计费 → 收尾 |
| `providers/deepseek.py` | 267 | DeepSeek 适配器（构造请求 / 解析响应 / 状态码映射） |
| `pricing.py` | 182 | 6 档价格 + 峰谷判定 + Decimal 费用估算 |
| `idempotency.py` | 166 | 键/作用域校验、请求指纹、命中判定 |
| `transport.py` | 152 | HTTP 传输抽象 + 标准库实现 + FakeTransport |
| `errors.py` | 112 | 10 类错误分类 + `ProviderError` |
| `cli.py` | 125 | `migrate/status/config/health` |
| `config.py` | 127 | 应用配置（数据库与运行环境；**不含供应商字段**） |
| `migrations.py` | 120 | 迁移执行器（checksum + 幂等 + 事务） |
| `providers/base.py` | 68 | 统一数据结构（`Usage` / `ChatCompletion` / 协议） |
| `db.py` | 67 | 连接与事务封装 |
| `vocab.py` | 41 | 枚举镜像（供测试比对） |
| `providers/factory.py` | 41 | 组合根：配置 → 适配器 |

### 2.2 依赖关系（`[CMD]` 解析 import）

```
gateway → errors, idempotency, ledger, modelconfig, pricing, providers.base
ledger  → errors, providers.base, pricing          ← 见下方边界问题
pricing → modelconfig, providers.base
providers/deepseek → errors, modelconfig, transport, base
providers/factory  → modelconfig, transport, base, deepseek
cli → config；db → config；migrations → db, config
```

**边界问题（低严重度）**：`ledger.py` 依赖 `pricing.CostEstimate` 这个数据类——
持久化层依赖了计价层。目前只用于写费用字段，影响可接受；但如果计价逻辑变复杂，
会形成环状依赖风险。`gateway` 同时依赖 6 个模块，是事实上的中心，尚无拆分必要。

### 2.3 与"双核心"设计的对照

| 核心 | 设计中的表 | 代码是否使用 |
|---|---|---|
| Personal Knowledge Core | `observations` / `questions` / `hypotheses` / `conclusions` / `conclusion_evidence` / `conclusion_revisions` | **无任何读写代码**（`[CMD] grep` 命中 0） |
| Research & Production Core | `selections` / `research_reports` / `claims` / `scripts` | **无任何读写代码** |
| 共享证据层 | `sources` / `knowledge_units` / `relations` / `disciplines` | 仅 `cli.health` 统计 `knowledge_units` 行数 |

**结论**：双核心在数据库层是完整的，在代码层是不存在的。当前代码只覆盖"模型调用基础设施"。

### 2.4 重复实现 / 废弃代码 / 死变量

| 项 | 事实 | 证据 |
|---|---|---|
| 死代码 | `db.fetch_all()` / `db.fetch_one()` 无调用方 | `[CMD] grep 排除 db.py → 0 次` |
| 死配置 | `unknown_outcome_on` 解析但从未使用（0 次引用） | `[CMD] grep` |
| 死配置 | `retry.*`（max_attempts/base_ms/max_ms/jitter）解析但**无重试执行代码** | `[CMD] grep retry src/ → 只有字段名与注释` |
| 死配置 | `budget.*`、`limits.*`、`qps`、`max_concurrency`、`timeouts.connect_s/total_s` 均只解析不执行 | 同上 |
| 死变量 | `DEEPSEEK_MODEL` 已从 `.env.example` 移除；代码不读它，出现即报错 | `[FILE] .env.example:23`；`[FILE] modelconfig.py` |
| 未用能力 | `jsonschema`、`cryptography` 未安装、未使用 | `[CMD] grep → 0`；`pip list` 无 |

---

## 3. 当前数据库完整结构

### 3.1 对象总览（`[DB]`）

| 对象 | 数量 |
|---|---|
| BASE TABLE | 31 |
| VIEW | 1（`active_knowledge_units`） |
| 索引 | 87 |
| 触发器 | 37（不含内部） |
| 枚举 | 20 |
| 函数 | 54（其中约 37 个来自 pgvector） |
| 外键 | 27 |
| CHECK 约束 | 116 |
| UNIQUE 约束 | 21 |

### 3.2 逐表（按功能分组，行数为实测）

| 组 | 表 | 列 | 行 | 用途 / 关键字段 |
|---|---|---|---|---|
| 系统 | `schema_migrations` | 4 | 14 | 迁移记录（version, checksum） |
| 系统 | `audit_log` | 7 | 0 | 审计（**无代码写入**） |
| 证据 | `sources` | 21 | 0 | 资料身份卡；`page_count`/`duration_seconds` 强制 |
| 证据 | `knowledge_units` | 19 | 0 | 知识卡；`source_id`/`locator` NOT NULL；`review_state` |
| 证据 | `relations` | 8 | 0 | 卡片关系（supports/refutes/…） |
| 证据 | `disciplines` | 5 | **160** | 学科词表（从 Obsidian 生成） |
| 主题 | `topics` | 9 | 0 | 研究主题（question 必须含问号） |
| 个人 | `observations` | 12 | 0 | 观察（seen_at/place/how） |
| 个人 | `questions` | 11 | 0 | 问题 |
| 个人 | `hypotheses` | 11 | 0 | 假设（`counter_statement` NOT NULL） |
| 个人 | `conclusions` | 9 | 0 | 结论 |
| 个人 | `conclusion_evidence` | 6 | 0 | 结论↔证据（带 stance） |
| 个人 | `conclusion_revisions` | 8 | 0 | 结论修订（append-only） |
| 生产 | `selections` | 14 | **1** | 选题（**探针残留**，见 11.1） |
| 生产 | `research_reports` | 13 | **1** | 研究报告（**探针残留**） |
| 生产 | `claims` | 6 | 0 | 断言（fact/inference 必须有证据） |
| 生产 | `scripts` | 11 | **1** | 脚本（**探针残留**） |
| 素材 | `assets` / `rights_records` / `asset_usages` | 7/12/5 | 0 | 版权与授权 |
| 模型 | `model_providers` | 6 | 1 | 供应商登记 |
| 模型 | `model_prices` | 12 | **6** | 6 档价格（带 price_version/source_url） |
| 模型 | `model_calls` | 30 | **2** | 逻辑调用账本 |
| 模型 | `model_attempts` | 11 | **2** | 物理请求 |
| 模型 | `provider_usage` | 20 | **0** | 供应商用量与费用 |
| Prompt | `prompt_keys` / `prompt_versions` | 4/13 | 0 | Prompt Registry（**无代码**） |
| 校验 | `validated_outputs` | 15 | 0 | 校验结果 + 加密原文（**无代码**） |
| 校验 | `raw_response_access_log` | 6 | 0 | 原文访问审计（**无代码**） |
| 预算 | `budget_periods` / `budget_reservations` | 7/11 | 0 | 预算预留（**无代码**） |

### 3.3 关键约束是否真实存在（`[DB] pg_constraint` 实查）

`[DB]` 7 个治理触发器全部存在：

```
budget_reservation_transition_trg   knowledge_units_ai_approval_guard
knowledge_units_no_delete           model_calls_finalize_trg
prompt_versions_immutable_trg       provider_usage_no_update
sources_no_delete
```

`[DB]` 预算函数存在：`purge_expired_raw` / `reserve_budget` / `settle_budget` / `release_budget`。
`[DB]` 原始响应列存在：`raw_ciphertext` / `raw_expires_at` / `raw_key_id` / `raw_nonce` / `raw_purged_at`。

### 3.4 孤立记录与异常状态（逐条实查，14 项）

| 检查 | 结果 |
|---|---|
| attempt 无对应 call | 0 |
| provider_usage 无对应 call | 0 |
| 知识卡无来源 | 0 |
| fact/inference 断言无证据 | 0 |
| approved 但无审核人 | 0 |
| AI 产出被 approved | 0 |
| 成功但无费用 / 非成功却有费用 | 0 / 0 |
| provider_response 无费用 / 反向 | 0 / 0 |
| 截断标记不自洽 / 模型状态不自洽 | 0 / 0 |
| 滞留 in_flight（>15 分钟） | 0 |
| 幂等字段不齐 | 0 |

**唯一的异常是 3 条探针残留业务数据**（见 11.1），不是外键或约束问题。

---

## 4. 迁移完整性

| 检查 | 结果 |
|---|---|
| 文件数 | 14（001—014），编号连续无缺口 | `[CMD] ls migrations/` |
| 记录 vs 文件 SHA-256 | **14/14 完全一致** | `[DB] schema_migrations` 逐条比对 |
| 执行顺序 | 按文件名排序，依赖满足（007 函数 ← 013/014 触发器复用） | `[FILE] migrations.py:_discover` |
| 幂等 | `schema_migrations` + checksum；重复执行返回 0 个 | `[FILE] migrations.py:apply_all` |
| 未执行迁移 | 无 | `[DB]` 14 行 = 14 文件 |
| 结构漂移 | 未发现（所有 CHECK/触发器检查通过） | 3.3 / 3.4 |
| 历史迁移被修改 | **未发现** | 同上 SHA-256 |

**注意**：`013`、`014` 是在 Batch 1.1 / Batch 2-A 中新增的前向迁移；
001—012 自 Phase 1 以来未改动。

---

## 5. 模型调用系统完成度

| # | 能力 | 状态 | 代码路径 / 关键函数 | 测试依据 |
|---|---|---|---|---|
| 1 | Provider Config | **IMPLEMENTED** | `modelconfig.py:load_models_config` / `AppConfig.resolve_active` | `test_model_config.py` 28 |
| 2 | Adapter | **IMPLEMENTED** | `providers/deepseek.py:DeepSeekProvider.chat` | `test_provider_deepseek.py` 24 |
| 3 | Transport | **IMPLEMENTED** | `transport.py:StdlibTransport` / `FakeTransport` | 同上 |
| 4 | Model Gateway | **IMPLEMENTED** | `gateway.py:Gateway.call` | `test_gateway_integration.py` 19 |
| 5 | Error Classification | **IMPLEMENTED** | `errors.py:classify_http_status` / `is_retryable` | `test_errors.py` 24 |
| 6 | Pricing | **IMPLEMENTED** | `pricing.py:time_band` / `estimate` | `test_pricing.py` 16 |
| 7 | Usage Ledger | **IMPLEMENTED** | `ledger.py:start_call/record_attempt/finish_*` | `test_ledger.py` 16 |
| 8 | Provider Usage | **IMPLEMENTED** | `ledger.py:record_provider_usage` | `test_batch11_fixes.py` 15 |
| 9 | Thinking Configuration | **PARTIALLY_IMPLEMENTED** | 记录下发值 `thinking_effective`；**无 per-prompt 配置源**（Prompt Registry 未做） | 同上 1 个用例 |
| 10 | Response Validation | **NOT_STARTED** | 仅结构解析（`_parse_success`），无 JSON Schema/领域校验 | — |
| 11 | Model Identity Verification | **PARTIALLY_IMPLEMENTED** | 记录 `request_model`/`response_model`/`state`；**不一致只告警，未失败关闭** | `test_response_model_*` 3 例 |
| 12 | Prompt Registry | **NOT_STARTED** | 表存在，**零代码** | — |
| 13 | Retry Policy | **NOT_STARTED** | 配置已解析，**无执行代码** | — |
| 14 | Idempotency | **IMPLEMENTED** | `idempotency.py` + `ledger.claim_call` | `test_idempotency.py` 23 |
| 15 | Budget Control | **NOT_STARTED** | 函数在库中，**零代码调用** | — |
| 16 | Crash Inspection | **NOT_STARTED** | 设计与命令均未实现（`[CMD] grep sweep → 0`） | — |

**统计**：IMPLEMENTED 10 / PARTIALLY 2 / NOT_STARTED 4 / DESIGN_ONLY 0。

---

## 6. 成本账本与费用计算机制

### 6.1 三张表的关系

```
model_calls (逻辑调用)  ──1:N──▶  model_attempts (物理请求)
        │
        └────────1:1(每 attempt)──▶  provider_usage (供应商侧用量与费用)
```

`request_id` 关联三者；`(request_id, attempt_no)` 唯一。

### 6.2 关键问题逐条核实

| 问题 | 结论 | 证据 |
|---|---|---|
| 业务状态与供应商用量如何关联 | 通过 `request_id`；`provider_usage` 独立于业务成败 | `[FILE] ledger.py:record_provider_usage` |
| 失败调用能否保留供应商费用 | **能**（`provider_usage.cost_estimated` 允许在 failed 时非空） | `[DB]` 约束 `usage_complete_iff_provider_response`；`tests/test_batch11_fixes.py::test_business_failure_and_provider_cost_are_independent` |
| usage 缺失时是否伪造 | **不伪造**：`['provider_no_usage','http_error','no_response']` 时 token/费用全 NULL（约束强制） | `[DB]` 同上；`test_missing_usage_is_not_fabricated` |
| 估算 vs 真实账单是否区分 | **区分**：`cost_basis` 只允许 `'price_sheet'`；无 `actual_cost` 字段；`price_version` 记录 | `[DB] model_calls_cost_basis_check` |
| `finish_reason` 存储路径 | `provider_usage.finish_reason` 写入；`ChatCompletion.finish_reason` 读取 | `[FILE] gateway.py:record_provider_usage` |
| `truncated` | 列 + 约束 `truncated = (finish_reason='length')` + 日志告警 | `[DB]` + `test_truncated_response_is_flagged` |
| `request_model` / `response_model` | 两列 + 三态 `response_model_state`（约束自洽） | `[DB] model_state_consistent` |
| `thinking_effective` | jsonb 列；写入下发值 | `test_thinking_config_is_recorded` |

### 6.3 数据层的实际缺口

`[DB]` 持久库的 2 条 `model_calls`（13:40 的两次真实冒烟）**没有对应的 `provider_usage` 行**——
它们发生在迁移 013 之前。结果是：那次失败调用（消耗了真实 token）在库里**看不到花费**。
代码已修，但**历史数据未补**（本轮只读，不补）。

---

## 7. 测试结果与验证等级

### 7.1 本轮实跑

```
[TEST] .venv/bin/python -m pytest -p no:cacheprovider -q
       254 passed in 3.14s
[TEST] 无数据库依赖子集（可直接跑）：
       96 passed in 0.61s
```

| 分类 | 数量 | 判定依据 |
|---|---|---|
| 纯静态/契约（无 DB） | **96** | `test_config` 5、`test_model_config` 28、`test_schema_static` 7、`test_deploy_config` 8、`test_provider_deepseek`（FakeTransport）24、`test_errors` 24 |
| 需要数据库（临时库） | **158** | `test_db_constraints` 24、`test_phase2_schema` 38、`test_taxonomy_sync` 4、`test_migrations_lifecycle` 3、`test_pricing` 16、`test_ledger` 16、`test_batch11_fixes` 15、`test_idempotency` 23、`test_gateway_integration` 19 |
| 真实 API 自动化 | **0** | 无此类测试文件 |
| Docker/部署 | **0** | 无 Docker 可用 |

**持久库未被污染**（前后指纹一致）：

```
测试前  188 行  dc4372d854c37f6e0097f1c7dbed3271
测试后  188 行  dc4372d854c37f6e0097f1c7dbed3271
```

### 7.2 失败/跳过/不稳定

| 项 | 情况 |
|---|---|
| 失败 | 0 |
| 跳过 | 0（`pytest.skip` 仅出现在 Obsidian 词表缺失时，当前未触发） |
| 不稳定 | 1 处**有意为之**：并发幂等用例允许第二个线程得到 `in_progress` 或重放，只硬性断言"请求次数 = 1"。不是 flaky，是容差 |

### 7.3 Mock 与真实环境的边界

| 行为 | 验证等级 |
|---|---|
| 请求构造 / 响应解析 / 状态码映射 | **Mock 验证**（FakeTransport） |
| Adapter→Transport 完整链路 | Mock 验证（真实 HTTPS 未测） |
| 认证与真实响应结构 | **真实环境 2 次**（13:40 冒烟，docs/14） |
| 401/402/429/5xx 真实行为 | **NOT_VERIFIED**（仅 Mock） |
| 幂等 / 账本 / 预算函数 | 临时库验证 |
| Docker 部署 | **NOT_VERIFIED** |

---

## 8. 安全和数据治理

| 项 | 事实 | 证据 |
|---|---|---|
| API 请求日志脱敏 | **无显式脱敏过滤器**；靠"不打印密钥"约定 + `error_message_redacted` 字段 | `[CMD] grep redact src/` 仅命中账本字段名 |
| 原始响应存储 | 表结构与 `purge_expired_raw` 函数存在，**无代码写入/清除** | `[DB]` 函数存在；`[CMD] grep validated_outputs src/ → 0` |
| 原文访问审计 | `raw_response_access_log` 存在但**无代码写入** | 同上 |
| 审计日志 | `audit_log` 存在但**无代码写入**（只有 db.py 的 docstring 提到） | `[CMD] grep audit_log src/` |
| 用户数据权限 | `access_level` 枚举 + 各表 `access` 列；**无代码强制** | `[DB]` 列存在；`[CMD] grep access_level src/ → 0` |
| 资料出境限制 | 无代码层检查；只有文档约定（docs/13 §0 数据出境说明） | `[FILE] docs/13` |
| 原始资料删除保护 | **真实生效**（触发器 `sources_no_delete`） | `[DB]` 触发器存在 + `test_db_constraints` 用例 |
| 审核权限 / AI 自审防护 | **真实生效**（`knowledge_units_ai_approval_guard`） | `[DB]` + 用例 |
| 个人观察与 AI 知识边界 | 靠**独立表**隔离（observations vs knowledge_units），真实生效 | `[DB]` 结构 |
| 密钥管理 | 只从环境变量；`.env` 不存在且被 gitignore；报告未泄漏 | `[CMD] git check-ignore .env → .gitignore:10` |

**结论**：数据库层的治理是硬的；应用层的治理（脱敏、审计、权限、出境）**几乎全是空的**。

---

## 9. 业务功能完成度

评级：`NOT_STARTED` 无代码 / `SCHEMA_ONLY` 只有表 / `IMPLEMENTED` 有可运行代码。

| 能力 | 状态 | 说明 |
|---|---|---|
| INBOX | **NOT_STARTED** | 无表、无代码 |
| SOURCE REGISTRY | **SCHEMA_ONLY** | `sources` 表 + 约束；无录入代码 |
| 文档解析 | **NOT_STARTED** | `[CMD] grep docling/mineru → 0` |
| 知识提取 | **NOT_STARTED** | 无抽取代码 |
| 人工审核 | **NOT_STARTED** | 约束存在（`review_needs_reviewer`），**无流程/界面** |
| Personal Knowledge Core | **SCHEMA_ONLY** | 6 张表；无代码 |
| Research & Production Core | **SCHEMA_ONLY** | 4 张表；无代码（3 条探针残留是唯一数据） |
| Embedding | **NOT_STARTED** | `embedding` 列与 HNSW 索引存在；无代码、无模型 |
| BM25 / 关键词检索 | **NOT_STARTED** | 一个 `to_tsvector('simple')` 索引；中文未分词、无检索代码 |
| 混合检索 | **NOT_STARTED** | — |
| Evidence Pack | **NOT_STARTED** | `claims`/`conclusion_evidence` 是结构支撑，无生成代码 |
| Research Workflow | **NOT_STARTED** | 三角色工作流无代码 |
| 内容生产 | **NOT_STARTED** | 无脚本/分镜生成（Obsidian 侧只有模板） |
| 传播反馈 | **NOT_STARTED** | 无发布/采集代码 |
| 知识回流 | **NOT_STARTED** | 无审核回写路径 |

**业务侧总计：0 个 IMPLEMENTED。**

---

## 10. 设计文档与代码之间的差异

| 项 | 差异 | 证据 |
|---|---|---|
| 文档编号重复 | `09-` 两个（Phase2 实施记录 / 全项目审计）；`14-` 两个（Batch1.1 验收 / 冒烟报告） | `[CMD] ls docs/ \| cut -d- -f1 \| uniq -d` |
| 缺编号 11 | `docs/11-*` 不存在（跳号） | `[CMD]` |
| docs/08 验收表过期 | 13 项仍全标"待做"，但其中配置/账本/幂等已实现 | `[FILE] docs/08:325-337` |
| docs/13 §6.5 | 模型身份失败关闭标"未实施"，与代码行为（仅告警）一致；但读者易误认为已生效 | `[FILE] docs/13:360` |
| docs/01 写"10 个迁移" | 实际 14 个 | `[CMD] grep "10 个迁移" docs/` |
| docs/03/06 写"10 个迁移" | 同上，属 Phase 1 快照，未标注"当时" | 同上 |
| docs/10 写"116 passed" | 当前 254 | `[CMD] grep "116 passed" docs/` |
| docs/05 的 20/23 | Docker 三项仍标未验证（正确，未过期） | `[FILE] docs/05:37-39` |
| 设计 vs 实现（重试/预算/巡检） | docs/13 已标"未实施"，代码确实没有 | 第 5 节 |

**性质**：多数是"历史快照未标注时间"，属可接受的文档债务；
但**编号重复 + 缺号**会让后续引用（如"见 docs/14"）产生歧义。

---

## 11. 已发现的问题及严重程度

### 11.1 【中】持久库存在 3 条探针残留业务数据

`[DB]` `selections`/`research_reports`/`scripts` 各 1 行，`created_at = 2026-12-03 13:23:59`，
内容为 `('ok','为何？')`、`('v','审核人')`、`('s','draft')` —— 是当时"约束真实性验证"用的假数据。

**根因**：那次验证在事务里跑完 `conn.rollback()`，但我事后只核对了
`model_calls=0` 和 `budget_periods=0`，**没有核对这三张表**，于是在报告里写了
"未留测试数据"。**那次声明是不完整的。** 本轮审计才发现。

**影响**：不影响约束正确性，但会让后续开发误以为存在真实选题/报告/脚本。

### 11.2 【中】历史两次真实调用缺少 `provider_usage`

`[DB]` `model_calls` 2 行、`provider_usage` 0 行。这两次调用早于迁移 013。
结果是：**那次失败调用（消耗真实 token）的花费在库里不可见**。
代码已修（Batch 1.1），历史数据未补。

### 11.3 【中】`audit_log` 没有任何写入方

表存在、触发器会往里写"审核状态变更"，但**代码从不写**。
"AI 做了什么、人做了什么可追溯"目前只在数据库触发器层面部分成立（且只在
`knowledge_units` 审核状态变化时），应用层无审计。

### 11.4 【中】模型身份不一致只告警，不失败关闭

`[FILE] gateway.py:_warnings`。docs/13 §6.5 已定"失败关闭"，**未实施**。
若中间层替换模型，业务侧会拿着带错标签的结果继续跑。

### 11.5 【中】应用层治理基本为空

脱敏过滤器、权限强制（`access`）、数据出境检查、原始响应加密与清除，全部无代码。
数据库层有结构，应用层没有执行者。

### 11.6 【低】死配置与死代码

`unknown_outcome_on`、`retry.*`、`budget.*`、`limits.*`、`connect_s/total_s` 解析但无执行；
`db.fetch_all/fetch_one` 无调用方。会让人误判"已经有重试/预算"。

### 11.7 【低】6 张表零代码

`prompt_keys`、`prompt_versions`、`validated_outputs`、`raw_response_access_log`、
`budget_periods`、`budget_reservations` —— 结构完整、无任何读写。
`model_providers` 有 1 行种子数据但代码不读。

### 11.8 【低】文档编号重复与缺号

见第 10 节。

### 11.9 【中】Docker 部署全链路未验证

`[CMD] docker 未安装；Docker Hub HTTP 000`。`docker-compose.yml` / `Dockerfile` 从未执行。

---

## 12. 当前阻塞项

| # | 阻塞 | 影响 | 解除方式 |
|---|---|---|---|
| 1 | 本机无 API Key | 真实 API 验证全部 `NOT_VERIFIED` | 写入 `.env`（600 权限，gitignore 已覆盖） |
| 2 | 无 Docker + Hub 不可达 | 无法验证部署与 pgvector 生产镜像 | 在可达机器上执行 docs/06 第 6 节 |
| 3 | `cryptography` 未批准 | 原始响应加密/30 天清除无法实现 | 明确批准后加依赖 |
| 4 | 模型身份失败关闭未实施 | 结果身份不可信 | 按 docs/13 §6.5 实施（会改 3 个测试） |
| 5 | 业务层零代码 | 双核心无法运转 | 见第 13 节 |

---

## 13. 下一阶段建议及依赖关系

### 13.1 建议顺序（含依赖）

| 阶段 | 内容 | 依赖 | 为什么这个顺序 |
|---|---|---|---|
| **A** | 清理 11.1 的 3 条探针数据 + 补 11.2 的历史花费（可选） | 需你批准"删除/插入" | 脏数据会污染后续验证结果 |
| **B** | 模型身份失败关闭（docs/13 §6.5） | A 不依赖；需改 3 个测试 | 小改动、直接提升结果可信度 |
| **C** | 有限重试 | 幂等已就绪（Batch 2-A） | 重试只增 attempt，天然被幂等保护；但 `outcome_unknown` 绝不重试 |
| **D** | 崩溃巡检（只报告） | C 不依赖 | 巡检先只读，避免自动修复掩盖问题 |
| **E** | 预算预留/扣减 | 需要先定 unknown 的占用语义（docs/13 §6.4 已定） | 预算必须在重试与巡检之后，否则并发语义难收口 |
| **F** | 业务第一条竖切：**SOURCE REGISTRY → 知识卡 → 人工审核** | 不需要模型调用也能做 | 业务层为零是最大空洞；建议先从"录入一本书 + 抽卡 + 审核"开始 |

### 13.2 我的判断

技术底座已经足够（254 测试、14 迁移、14 模块），**继续加基础设施的边际收益正在下降**。
当前最大的风险不是"重试还没做"，而是**双核心一行业务代码都没有**——
所有验证都在"调用基础设施"这一个点上，没有任何一条真实的"资料 → 知识 → 视频"路径被跑通。

建议在 B/C 之后**插入 F**，用一条真实资料跑通最小业务竖切，再回来补 D/E。

### 13.3 本轮未做的验证（明确清单）

- 未发起真实 API 请求（无 Key）
- 未运行 Docker（不可用）
- 未验证 401/402/429/5xx 的真实行为
- 未验证加密与原始响应清除
- 未验证权限/出境检查（代码不存在，无从验证）
- 未修改任何文件（除本报告）

---

## 附：本轮执行边界

| 约束 | 遵守 |
|---|---|
| 不改源代码/配置/迁移/旧文档 | ✅（唯一新增：本报告） |
| 不执行迁移 | ✅（数据库测试调用的是临时集群） |
| 不改数据库记录 | ✅（只读 SELECT；持久库指纹前后一致） |
| 不发起真实 API 请求 | ✅ |
| 不安装依赖 | ✅ |
| 不自动修复 | ✅ |
| 不复制旧报告数字 | ✅（254/31/14/188 等均为本轮实测） |
