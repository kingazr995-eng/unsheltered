# UNSHELTERED · 审计复核与下一阶段路线评估（2026-12-03 · 第二轮）

> 方式：严格只读。未改代码/配置/迁移/文档；未执行迁移；未改数据库记录；未清理探针数据；
> 未发起真实 API 请求；未安装依赖。唯一新增物是本文件。
>
> 证据标记：`[FILE]` 代码位置 / `[DB]` 只读查询 / `[CMD]` 命令 / `[TEST]` 测试 / `[REPRO]` 临时库复现。
> 本轮数字全部重新采集，未沿用上一轮报告。

---

## 1. 复核结论

| 项 | 本轮复核结果 | 与上一轮的关系 |
|---|---|---|
| 数据库规模 | 31 表 / 1 视图 / 87 索引 / 37 触发器 / 20 枚举 / 27 外键 / 116 CHECK，全库 188 行 | 一致（重新实测） |
| 迁移 | 14 个，checksum 与文件 SHA-256 **14/14 一致** | 一致（重新比对） |
| 测试 | 254 个，本轮未全部重跑（见 §10.1 的说明），历史 254 passed | 未复跑，标 HISTORY |
| 探针数据 | 3 条，**根因已定位并可复现**：`conn.transaction()` 最外层成功块会提交，后续 `rollback()` 无效 | **上一轮只描述现象，本轮定位根因** |
| 历史调用 | 2 条，`provider_usage` 0 条；失败那次 usage **永久丢失** | 一致，本轮补上"为何无法补"的代码证据 |
| 幂等 | 实现与并发语义成立；容差合理；列出 6 处未覆盖竞争 | 一致，本轮逐条验证断言 |
| 业务层 | **21 项中 0 项有业务代码**；用户点名的 6 张表里 **5 张不存在** | **本轮新增的关键发现** |
| 路线 | **推荐 B（业务竖切优先）**，理由见 §9 | 本轮给出量化比较 |

**总体判断**：调用基础设施已足以支撑业务开发；继续加固基础设施的边际收益低于
"把第一条业务链路跑通"。但**竖切前必须先解决 5 张表缺失**与**探针数据清理**两件事。

---

## 2. 三条探针数据的来源与事务问题

### 2.1 完整记录（`[DB] SELECT *`）

| 表 | 主键 | 关键字段 | created_at |
|---|---|---|---|
| `selections` | `6cb1bfa9-…` | title=`ok`，question=`为何？`，hypothesis=`h`，counter_hypothesis=`c`，format=`explainer`，duration_target=300，discipline=`[]`，access=`internal` | 13:23:59.221197 |
| `research_reports` | `65db6cfa-…` | selection_id→`6cb1bfa9`，verdict=`v`，approved_by=`审核人`，approved_at=13:23:59 | 13:23:59.221197 |
| `scripts` | `ff76f7c6-…` | report_id→`65db6cfa`，title=`s`，duration_seconds=60，status=`draft` | 13:23:59.221197 |

三者构成一条完整链：选题 → 报告（已"审核"）→ 脚本。时间戳完全相同，
说明是**同一条 SQL 链一次性写入**。

### 2.2 根因（本轮用临时库复现，`[REPRO]`）

复现脚本在独立 pgserver 临时库执行，三种模式：

| 模式 | 代码形状 | 结果 |
|---|---|---|
| **A** | `conn.autocommit=False`；`with conn.transaction(): insert`；之后 `conn.rollback()` | **行存在** → 块成功退出时已 **COMMIT**，rollback 无效 |
| B | 先 `conn.execute("SELECT 1")`（开隐式事务），再 `with conn.transaction(): insert`，最后 `rollback()` | 行不存在 → 块退化为 SAVEPOINT，外层回滚生效 |
| C | `with conn.transaction(): insert; raise` | 行不存在 → 异常使块回滚 |

**结论**：psycopg3 的 `Connection.transaction()` 在**最外层**且正常退出时提交。
探针脚本里 `ok_scenario("正常链路（选题→审核→脚本→调用→结算）")` 执行时连接恰好空闲，
该块成为最外层 → **提交**；脚本结尾的 `conn.rollback()` 此时已无可回滚。

这正是 13:23:59 三条记录的来源。**当时我在报告里写"未留测试数据"是基于只核对
`model_calls`/`budget_periods` 两张表的推断，不成立。**

### 2.3 为什么当时只查了两张表

那两次验证是**内联 heredoc 脚本**，未入库、未版本化（`[CMD] git log --stat` 无相关文件），
所以无法回溯脚本原文——这本身是可复现性问题：**关键验证脚本没有留在仓库里**。

### 2.4 当前测试隔离是否仍有同类风险

| 机制 | 形状 | 风险评估 |
|---|---|---|
| `tests/conftest.py:66` `conn` fixture | `with connection.transaction(): yield; raise _Rollback()` | **安全**（模式 C） |
| `test_batch11_fixes.py` / `test_gateway_integration.py` / `test_idempotency.py` 的 `db` fixture | `autocommit=True`，写入不回收 | 只写临时库；但**若有人把测试指向持久库，会永久落库** |
| `tests/conftest.py:pg_env` | 每次 `mkdtemp` 新集群，会话结束 `cleanup()` | 安全 |
| 生产代码 | `gateway.py:136/177/268` 用 `with conn.transaction()` | 有意为之（需要提交） |

**残留风险**：`db` 类 fixture 依赖"环境变量一定指向临时库"这一隐式前提。
建议（不在本轮实施）加一个启动断言：连接后 `SELECT current_database()` 必须等于
临时库名，否则直接失败。

### 2.5 可验证的清理方案（待批准，本轮不执行）

```sql
-- ① 备份（先导出 JSON，落到 backups/ 并在报告里记 SHA-256）
SELECT json_build_object(
  'selections', (SELECT json_agg(row_to_json(s)) FROM selections s),
  'research_reports', (SELECT json_agg(row_to_json(r)) FROM research_reports r),
  'scripts', (SELECT json_agg(row_to_json(p)) FROM scripts p)
) AS backup;

-- ② 清理条件：按主键精确删除，不用内容匹配（避免误删）
--    顺序必须是 scripts → research_reports → selections（外键 ON DELETE RESTRICT）
BEGIN;
  DELETE FROM scripts
   WHERE id = 'ff76f7c6-e0cc-4edc-a96e-2fe8ec53fae9'
     AND created_at = '2026-12-03 13:23:59.221197+08';
  DELETE FROM research_reports
   WHERE id = '65db6cfa-c90c-4e72-bbe5-c155c18d28bc'
     AND created_at = '2026-12-03 13:23:59.221197+08';
  DELETE FROM selections
   WHERE id = '6cb1bfa9-c7e9-4fbd-9bd3-1f80cd17081d'
     AND created_at = '2026-12-03 13:23:59.221197+08';
COMMIT;
```

**事务边界**：显式 `BEGIN`/`COMMIT`，`autocommit=False`，**不使用** `conn.transaction()` 包裹
（避免再次落入 2.2 的坑）；三步要么全成、要么全不成。删除条件同时绑定 `id` 与 `created_at`，
防止 id 被复用时误删。

**删除可行性已验证**：这三张表**没有** DELETE 保护触发器
（`[DB]` 只有 `*_touch` 与 `*_guard`，均为 UPDATE），所以删除不会被 `forbid_hard_delete` 拦住；
`scripts.report_id` / `research_reports.selection_id` 是 `ON DELETE RESTRICT`，必须按上述顺序。

**全表检查方法**（清理后执行，结果应为 0）：

```sql
SELECT
 (SELECT count(*) FROM selections) AS selections,
 (SELECT count(*) FROM research_reports) AS reports,
 (SELECT count(*) FROM scripts) AS scripts,
 (SELECT count(*) FROM model_calls WHERE status='in_flight') AS stale_in_flight,
 (SELECT count(*) FROM provider_usage) AS provider_usage;
```

预期：前四项为 0；`provider_usage` 为 0（历史调用早于 013，见 §3）。

---

## 3. 历史两次 API 调用的费用缺口

### 3.1 完整状态（`[DB]`）

| 项 | 调用 1 | 调用 2 |
|---|---|---|
| request_id | `ea0432fb-…` | `d928ad2b-…` |
| status | `failed` | `success` |
| http_status | **NULL** | 200 |
| params | `{max_tokens: 16}` | `{thinking:{type:disabled}, max_tokens:16}` |
| tokens（hit/miss/out/total） | **0/0/0/0** | 0/12/16/28 |
| cost_estimated | **NULL** | `0.00001140 USD` |
| price_version | — | `2026-12-official-docs` |
| latency_ms | 540 | 864 |
| error_class | `RESPONSE_INVALID`（"响应内容为空"） | — |
| started_at | 13:40:55.085918 | 13:41:39.217306 |
| actor | `smoke-test` | `smoke-test` |
| attempts | 1 行（failed, 无 http_status） | 1 行（success, 200） |

`[DB] provider_usage`：**0 行**。

### 3.2 可核验信息保留情况

| 信息 | 调用 1 | 调用 2 | 说明 |
|---|---|---|---|
| 请求时间 / 耗时 | ✅ | ✅ | `started_at` / `latency_ms` |
| 模型（请求侧） | ✅ `deepseek-flash` | ✅ | |
| 模型（响应回显） | ❌ | ❌ | 当时未记录（013 才加） |
| 参数 | ✅ | ✅ | |
| Token | ❌ **永久丢失** | ✅ | 见 3.3 |
| 响应内容 | ❌ | ❌ | 从来不存原始响应 |
| 供应商费用 | ❌ | ❌（只有估算） | `provider_usage` 无行 |

### 3.3 为什么调用 1 的 token 不可能补出来

`[FILE] src/unsheltered/providers/deepseek.py` 的解析顺序在 Batch 1.1 才改成
"先解析 usage 再判内容"。**冒烟发生在 Batch 1.1 之前**，当时的代码在
`content == ""` 时立即抛错，**从未读取 `payload["usage"]`**。
响应体未持久化。因此：

> **调用 1 的真实 token 与费用：UNKNOWN，任何补录都是编造。**

调用 2 的 token 来自 API 返回值（可信），费用是由价格表**估算**。

### 3.4 数据库是否允许"有调用无 usage"

允许，且**没有任何约束保证 1:1**：

`[DB]` `provider_usage` 只有 `UNIQUE(request_id, attempt_no)` 与
`FOREIGN KEY(request_id) REFERENCES model_calls(request_id)` ——
**没有**"每个 model_calls 必须有对应 provider_usage"的约束。
这是有意的（013 之前的历史行不可能有），但也意味着**缺失不会被发现**。

### 3.5 是否存在补录机制

**不存在**。`[CMD] grep provider_usage src/` 只有写入口，没有对账/补录命令；
`cli.py` 只有 `migrate/status/config/health`。

### 3.6 三层次费用必须分开

| 层次 | 来源 | 当前状态 |
|---|---|---|
| **真实账单** | DeepSeek 控制台 | **UNKNOWN**（本机无账号访问） |
| **API 返回 usage** | 响应 `usage` 字段 | 调用 2 有；调用 1 **无** |
| **系统估算费用** | 价格表 × usage | 调用 2 = `0.00001140`；调用 1 **无** |

### 3.7 对账方案（待批准）

1. 以 `actor='smoke-test'` 与时间窗 13:40—13:42 圈定这 2 条（已精确到 request_id）；
2. 到 DeepSeek 控制台核对当日消耗，与"估算合计"比较，把差异记为
   `bill_vs_estimate_delta`（**外部数据，标 UNKNOWN 直到人工填入**）；
3. 调用 1 的 token 填 **NULL 并在报告中保留 UNKNOWN**，禁止填 0 或估算值；
4. 不要为此新增"补录"字段去改历史行——`model_calls` 终态不可改（触发器会拒），
   如需记录对账结果，应新建独立的对账表（当前无）。

---

## 4. 模型调用系统真实完成度（本轮逐项核验）

| # | 能力 | 状态 | 代码证据 | 说明 |
|---|---|---|---|---|
| 1 | Provider Config | IMPLEMENTED | `modelconfig.py:load_models_config`、`AppConfig.resolve_active` | 严格校验；弃用变量报错 |
| 2 | Adapter | IMPLEMENTED | `providers/deepseek.py:DeepSeekProvider.chat` | 请求构造/解析/状态码 |
| 3 | Transport | IMPLEMENTED | `transport.py:StdlibTransport` | 标准库；`TransportError.sent` 区分未发出/已发出 |
| 4 | Model Gateway | IMPLEMENTED | `gateway.py:Gateway.call`（L100） | 幂等抢占 → 发送 → 计费 → 收尾 |
| 5 | Error Classification | IMPLEMENTED | `errors.py:classify_http_status`/`is_retryable` | 10 类；402≠429 |
| 6 | Pricing | IMPLEMENTED | `pricing.py:time_band`/`estimate` | 6 档 + Decimal；节假日缺数据按保守 |
| 7 | Usage Ledger | IMPLEMENTED | `ledger.py:start_call/record_attempt/finish_*` | 终态不可改（触发器） |
| 8 | Provider Usage | IMPLEMENTED | `ledger.py:record_provider_usage` | 业务失败也记供应商花费 |
| 9 | Thinking Configuration | **PARTIALLY** | `deepseek.py:_merge_params` 透传；`gateway` 记录 `thinking_effective` | **无 per-prompt 配置源**（Prompt Registry 未做）；记录的是**下发值** |
| 10 | Response Validation | **NOT_STARTED** | 仅 `_parse_success` 结构校验 | 无 JSON Schema、无领域规则 |
| 11 | Model Identity Verification | **PARTIALLY** | `gateway.py:_model_state`/`_warnings` | 三态记录 + 告警；**未失败关闭** |
| 12 | Prompt Registry | **NOT_STARTED** | `prompt_keys`/`prompt_versions` 零代码 | 表在、代码无 |
| 13 | Retry Policy | **NOT_STARTED** | `[CMD] grep sweep/retry → 无执行代码` | 配置已解析，无循环 |
| 14 | Idempotency | IMPLEMENTED | `idempotency.py` + `ledger.claim_call`（L168） | 详见 §5 |
| 15 | Budget Control | **NOT_STARTED** | 函数在库，`[CMD] reserve_budget src/ → 0` | 无调用方 |
| 16 | Crash Inspection | **NOT_STARTED** | `[CMD] grep sweep src/ → 0` | 设计已定（只报告），未实现 |

**合计**：IMPLEMENTED 10 / PARTIALLY 2 / NOT_STARTED 4。
与上一轮分类一致，本轮补充了代码位置与"为什么是 PARTIALLY"的具体依据。

---

## 5. 幂等的实现与并发验证

### 5.1 机制（逐项对照你的检查项）

| 检查项 | 实现 | 证据 |
|---|---|---|
| 唯一作用域 | `(idempotency_scope, idempotency_key)`，`scope = actor#business_scope` | `[DB] idempotency_scoped_unique`；`[FILE] idempotency.py:build_scope` |
| 请求指纹 | `SHA-256(canonical{provider, model, messages, params})` | `[FILE] idempotency.py:request_fingerprint` |
| 同键同请求 | `replayed=True`，返回已有状态，`completion=None` | `[FILE] gateway.py:_replay`（L204）；`test_same_key_same_request_replays` |
| 同键不同请求 | 抛 `IdempotencyConflict`，不发请求、不覆盖 | `test_same_key_different_request_is_rejected`；`test_param_change_also_counts_as_conflict` |
| `in_flight` | 抛 `IdempotentInProgress`，不等待、不重发 | `test_in_flight_key_returns_progress_without_resend` |
| `success`/`failed`/`outcome_unknown` | 一律重放，**不重发** | `test_failed_call_replays_without_rerun`、`test_outcome_unknown_replays_without_resend` |
| 数据库唯一约束 | `UNIQUE (idempotency_scope, idempotency_key)` | `[DB]` |
| 并发执行过程 | `INSERT … ON CONFLICT DO NOTHING RETURNING`；输者阻塞在唯一索引直到赢者提交，然后读到已提交行 | `[FILE] ledger.py:201` |
| 是否最多一次 | 同一幂等键下 **是**（见 5.3） | `[TEST]` 断言 + 机制 |

### 5.2 并发测试的断言（原文，`[FILE] tests/test_idempotency.py`）

```python
assert transport.calls == 1, "供应商请求次数必须是 1，实际 %d（outcomes=%r）"   # L270
assert kinds.count("success") == 1, "只能有一个获得执行权"                      # L273
assert kinds[1] in ("in_progress", "success")                                  # L274
assert calls_of(conn_a, "job-0007-concurrent") == 1                            # L275
```

**判断：容差是合理的。** 第二个线程拿到 `in_progress` 还是重放，取决于赢者是否已收尾——
两者都是正确语义。真正的不变量是"请求次数 = 1"和"只有一个成功"，两条都硬断言了。

### 5.3 "最多一次"成立的边界

**成立的**：同一 `(scope, key)` 下，跨进程/跨连接最多一次真实请求。
原因：抢占行在发请求**之前**提交；后续同键请求只能读到 `in_flight` 或终态。

**不成立的**：① 不提供幂等键时无任何保证；② 两个独立数据库之间不共享；
③ 供应商侧是否只执行一次——**UNKNOWN**（无供应商幂等机制证据）。

### 5.4 尚未覆盖的竞争条件（本轮新增）

| # | 场景 | 现状 | 影响 |
|---|---|---|---|
| 1 | 赢者提交 `in_flight` 后、发请求前崩溃 | 该键永久 `in_flight`，后续永远 `in_progress` | 无巡检 → 键被"锁死"，只能人工处理 |
| 2 | 赢者发送后崩溃 | 同上，且供应商可能已计费 | 状态无法升级为 `outcome_unknown`（巡检未实现） |
| 3 | 重放拿不回正文 | `completion=None` | 调用方必须自己存结果 |
| 4 | `provider_usage` 无 1:1 约束 | 可能 0 行或未来多行 | 对账时无法假设一一对应 |
| 5 | 两个进程使用不同 `actor` 但同一业务键 | 作用域不同 → 各自执行 | 语义正确，但使用者易误判为"幂等失效" |
| 6 | 重试（未来）与幂等的交叉 | 未实现 | 重试必须停留在同一 `request_id`，否则幂等失效 |

---

## 6. 双核心业务层完成度

评级：`SCHEMA` 有表 / `CODE` 有业务代码 / `API` 有可执行接口 / `TEST` 有测试 / `FLOW` 跑通流程。

### 6.1 Personal Knowledge Core（10 项）

| 项 | 表 | SCHEMA | CODE | API | TEST | FLOW |
|---|---|---|---|---|---|---|
| INBOX | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| SOURCE REGISTRY | `sources` | ✅ | ❌ | ❌ | 仅约束测试 | ❌ |
| 文档解析 | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| 文档版本管理 | 无（`sources.edition` 仅字符串） | ❌ | ❌ | ❌ | ❌ | ❌ |
| 章节与文本片段 | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| 知识提取 | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| 知识卡片 | `knowledge_units` | ✅ | ❌ | ❌ | 仅约束测试 | ❌ |
| 人工审核 | `review_state` 字段 + 约束 | ✅ | ❌ | ❌ | 仅约束测试 | ❌ |
| 知识关系 | `relations` | ✅ | ❌ | ❌ | 仅约束测试 | ❌ |
| 个人观察/问题/假设/结论 | 6 张表 | ✅ | ❌ | ❌ | 仅约束测试 | ❌ |

### 6.2 Research & Production Core（11 项）

| 项 | 表 | SCHEMA | CODE | API | TEST | FLOW |
|---|---|---|---|---|---|---|
| Research Project | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| Research Question | `questions`/`topics`（语义相近，非同一物） | ⚠️ | ❌ | ❌ | ❌ | ❌ |
| Evidence Pack | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| Claim | `claims` | ✅ | ❌ | ❌ | 仅约束测试 | ❌ |
| Claim Evidence | `conclusion_evidence`（结论↔知识卡，非 Claim↔证据） | ⚠️ | ❌ | ❌ | ❌ | ❌ |
| Research Report | `research_reports` | ✅ | ❌ | ❌ | ❌ | ❌ |
| Script | `scripts` | ✅ | ❌ | ❌ | ❌ | ❌ |
| Storyboard | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| Content Asset | 无（`assets` 是素材，不是成片） | ❌ | ❌ | ❌ | ❌ | ❌ |
| 发布反馈 | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |
| 知识回流 | 无 | ❌ | ❌ | ❌ | ❌ | ❌ |

**结论：21 项中，`CODE`/`API`/`FLOW` 全部为 0；只有 10 项有表结构。**
业务代码唯一痕迹是 `cli.health` 里的两条 `count(*)`（`[FILE] cli.py:91-93`）。

---

## 7. "一本书 → 知识卡片"竖切的可行性

### 7.1 你点名的 6 张表，实际情况

| 你提到的表 | 实际 | 说明 |
|---|---|---|
| `sources` | **存在** | 21 列，含 `file_path`/`page_count`/`read_status`（在元数据？无此列，在 Obsidian 侧） |
| `documents` | **不存在** | 无解析产物表 |
| `chunks` | **不存在** | 无片段表 |
| `knowledge_units` | **存在** | 19 列，含 `locator`（可表达页码），但**无 chunk 外键** |
| `knowledge_evidence` | **不存在** | 关联靠 `claims`（报告↔卡片），不是抽取证据链 |
| `knowledge_relations` | **不存在** | 但 `relations` 表就是它（不要重复创建） |

### 7.2 八个问题的回答

1. **能否支撑？** 只能支撑"资料 + 卡片 + 审核状态"三件事；**解析、章节、片段、候选批次全部缺失**。
2. **可直接用**：`sources`、`knowledge_units`、`disciplines`、`relations`、
   `model_calls/model_attempts/provider_usage`（抽取调用的账本）、`prompt_keys/prompt_versions`（可用于存抽取提示词，但无代码）。
3. **结构缺口**：
   - `documents`：解析状态、页数、文本来源、版本；
   - `chunks`：章节树、片段顺序、字符区间、校验和；
   - `extraction_runs`：一次抽取的批次（模型、prompt 版本、候选数、状态）；
   - `knowledge_units` 缺 `chunk_id`（现只有文本 `locator`，无法程序化回溯到片段）；
   - 审核缺"待审队列"概念（`review_state` 够用，但无批次/分配）。
4. **接口完全不存在**：解析入口、抽取入口、审核提交、检索查询——一个都没有。
5. **现有代码能完成的部分**：模型调用（Gateway + 幂等 + 账本 + 计费）、配置校验、CLI 骨架。
   也就是说——**"调用 AI"这一环是现成的，"资料进来/卡片出去"两环是空的。**
6. **是否需要新迁移**：**需要**。最小集是 `documents` + `chunks` + `extraction_runs`，
   外加 `knowledge_units.chunk_id`（可空）。不建议新建 `knowledge_relations` 或
   `knowledge_evidence`——`relations` 已存在，证据链可用 `locator` + `chunk_id` 表达。
7. **能否先不部署 BGE-M3/BM25/Reranker**：**能**。检索不是这条链路的阻塞项。
8. **能否先用关键词+元数据验证**：**能**，但注意 `to_tsvector('simple')` 对中文无效
   （`[FILE] migrations/009_vectors.sql`），第一版应使用 `ILIKE` + `discipline`/`topics` 过滤，
   不要假装"已有全文检索"。

### 7.3 竖切的最小可行路径（待批准，不实施）

```
sources(书) → documents(解析产物) → chunks(章节/片段)
   → extraction_runs(一次抽取批次, 关联 model_calls.request_id)
   → knowledge_units(候选卡, review_state='ai_extracted', provenance='ai')
   → 人工审核 → review_state='approved'（触发器要求 reviewed_by + reviewed_at）
   → relations(可选)
```

关键约束已经就位、**不需要改**：
`provenance='ai'` 不能直接 `approved`（`knowledge_units_ai_approval_guard`）、
`approved` 必须有审核人（`review_needs_reviewer`）、卡片必须有 `source_id`+`locator`。

---

## 8. 应用层安全治理缺口

| 控制 | 数据库层 | 应用层代码 | 证据 |
|---|---|---|---|
| API Key 脱敏 | — | **无显式过滤器**；靠不打印约定 | `[CMD] grep redact src/ → 5 处均为账本字段名` |
| 用户权限控制 | `access` 列 | **无** | `[CMD] grep access_level src/ → 0` |
| 数据访问权限 | `access` 列 | **无** | 同上 |
| 资料出境检查 | — | **无** | `[CMD] grep 出境/data_egress src/ → 0` |
| 原始响应加密 | 列 + 函数存在 | **无** | `[CMD] grep validated_outputs src/ → 0` |
| 原始响应保留/清除 | `purge_expired_raw()` | **无调用方** | `[CMD]`；`[DB]` 函数存在 |
| 审计日志写入 | `audit_log` 表 + 1 个触发器 | **无应用写入** | `[CMD] grep audit_log src/ → 1（docstring）` |
| AI 提取 vs 人工审核分离 | **真实生效**（触发器） | 有流程约束但无流程 | `[DB] knowledge_units_ai_approval_guard` |
| 外部 API 调用授权 | — | **无**（无允许清单/开关） | `[CMD] grep allowlist src/ → 0` |
| 原始资料删除保护 | **真实生效** | — | `[DB] sources_no_delete` |

**重申授权范围**：当前仅允许向 DeepSeek 发送 Phase 2 已批准的测试内容。
真实书籍正文、私人日记、家庭成员隐私、未公开研究资料、受限制工作资料**均不得发送**。
应用层**没有任何代码在强制这条**——它目前只存在于文档与我的操作纪律里。

---

## 9. 两条路线的比较

| 维度 | 路线 A（继续基础设施：重试→巡检→预算） | 路线 B（业务竖切优先） |
|---|---|---|
| 技术风险 | **低**：纯增量，幂等已铺好 | **中**：首次触碰 schema 演进（3 张新表），可能返工 |
| 依赖关系 | 互不依赖，可任意排序 | 依赖 §7.2 的 3 张新表；不依赖重试/预算/巡检 |
| 开发成本 | 中（每个功能 1—2 天 + 测试） | 中高（解析 + 抽取 + 审核 3 个新环节） |
| 与项目目标匹配 | **低**：目标是"研究—内容"，基础设施是手段 | **高**：直接产出第一条可用链路 |
| 对后续功能价值 | 边际递减：当前没有业务，重试/预算没有真实场景可调 | 高：把"schema 是否够用"这个最大未知变成已知 |
| 是否存在必须先做的基础设施 | 无。**幂等已完成，重试可随时后置** | 需要先做"探针清理"与"模型身份失败关闭"（小） |

### 推荐：**路线 B**，但顺序调整为

```
① 清理 3 条探针数据（需批准）           ← 数据卫生，先做
② 模型身份失败关闭（小改动，改 3 个测试）   ← 保证竖切拿到的是"正确模型"的结果
③ 迁移 015：documents / chunks / extraction_runs / knowledge_units.chunk_id
④ 竖切实现：登记 → 解析 → 切片 → 抽取 → 候选卡 → 人工审核
⑤ 有限重试（此时已有真实调用场景）
⑥ 冻结的巡检（只报告）
⑦ 预算控制
```

**为什么不是 A**：A 的三项（重试/巡检/预算）都服务于"已有真实流量"的场景。
现在 `model_calls` 只有 2 行，全部来自手工冒烟。在零业务流量上做预算与重试，
只能靠假数据验证，**等到真实抽取跑起来，很可能要重做**。

**为什么 ② 必须前置**：竖切产出的知识卡会被长期引用。如果模型身份不一致只告警，
可能把"别的模型生成的内容"当成 `deepseek-flash` 的结果入库，污染无法回溯。

---

## 10. 推荐的下一阶段任务及验收条件

> 本轮不实施；以下是供批准的任务书。

| # | 任务 | 验收条件 |
|---|---|---|
| T1 | 清理 3 条探针数据 | 备份 JSON 落盘且记 SHA-256；三条记录按 id+created_at 精确删除；删除后 §2.5 全表检查全 0；迁移 checksum 不受影响 |
| T2 | 模型身份失败关闭 | `mismatch`/`missing` 均判 `failed`，`error_class` 分别为 `MODEL_IDENTITY_MISMATCH`/`MODEL_IDENTITY_UNVERIFIED`；不向上层交付内容；供应商 usage 与费用仍记录；新增测试 ≥6；Batch 1.1 的 3 个旧用例按新契约改写 |
| T3 | 迁移 015（竖切结构） | `documents`/`chunks`/`extraction_runs` 建表 + `knowledge_units.chunk_id` 可空外键；迁移 checksum 记录；不修改 001—014；新增约束测试 |
| T4 | 竖切链路（无检索） | 用一本真实书跑通：登记 → 解析 → 切片 → 抽取（真实或 Fake）→ 候选卡（`review_state='ai_extracted'`）→ 人工审核改为 `approved`；全程留 `request_id` 与页码；不接受"只有 mock"的验收 |
| T5 | 有限重试 | 只对 `CONNECTION_ERROR`/429/503；`outcome_unknown` 绝不重试；重试不新建 `request_id`；并发/幂等交叉用例通过 |
| T6 | 巡检（只报告） | 输出 stale `in_flight` 清单，不改数据库；两次执行结果一致 |

### 10.1 关于本轮未复跑全部测试的说明

本轮只做了**只读验证**（DB 查询、checksum、代码阅读、临时库复现），
**未运行 254 个测试**（其中 158 个会启动临时库，属于"运行测试"而非"只读"）。
因此 §1 的"254 passed"标记为 **HISTORY（上一轮实跑结果）**，本轮未复现。

---

## 11. 未验证事项与剩余风险

| # | 项 | 状态 |
|---|---|---|
| 1 | 254 测试本轮复跑 | **HISTORY**（未复跑） |
| 2 | 真实 API 行为（401/402/429/5xx） | **NOT_VERIFIED**（无 Key，仅 Mock + 2 次成功/空响应） |
| 3 | 调用 1 的真实 token / 账单 | **UNKNOWN**（永久丢失，不得补造） |
| 4 | DeepSeek 控制台真实消耗 | **UNKNOWN**（无账号访问） |
| 5 | 供应商端幂等 | **UNKNOWN** |
| 6 | Docker / compose / 生产镜像 | **NOT_VERIFIED**（本机无 Docker，Hub 不可达） |
| 7 | BGE-M3 / BM25 / Reranker | **NOT_STARTED** |
| 8 | 原始响应加密 | **NOT_STARTED**（`cryptography` 未批准） |
| 9 | 应用层权限/脱敏/出境检查 | **NOT_IMPLEMENTED** |
| 10 | 探针数据清理 | **未执行**（等你批准） |
| 11 | 6 处幂等竞争条件（§5.4） | 已知，未处理（其中 2 项依赖巡检，1 项依赖预算） |
| 12 | `db` 类 fixture 若指向持久库会落库 | 已知风险，建议加"当前库名"断言 |

---

## 附：本轮执行边界

| 约束 | 遵守 |
|---|---|
| 不改代码/配置/迁移/文档 | ✅（唯一新增：本文件） |
| 不执行迁移 | ✅ |
| 不清理/修改数据库 | ✅（仅 SELECT；临时库用于复现，用完销毁） |
| 不改 `.env` / Key | ✅ |
| 不发真实 API 请求 | ✅ |
| 不安装依赖 | ✅ |
| 不开始 Batch 2 开发 | ✅ |
| 不把设计当实现 / Mock 当真实验证 | ✅（§4、§10.1 明确标注） |
