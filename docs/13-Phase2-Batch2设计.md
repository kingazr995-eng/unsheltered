# Phase 2 · Batch 2 设计（幂等 / 有限重试 / 崩溃巡检 / 并发预算）

> 状态：**设计稿，未实施**。本轮不写 Batch 2 业务代码、不执行迁移。
> 基线：Batch 1 已验收（215 测试通过），迁移 001—012 已在持久库执行。
> 本文所有"当前行为"均指 Batch 1 的真实实现，不是设想。

---

## 0. 先把五个区分钉死

这五个区分如果混了，后面所有设计都会错。

| # | 区分 | 含义 | 在系统里的落点 |
|---|---|---|---|
| 1 | **逻辑调用 vs 物理请求** | 一次业务意图 = 1 行 `model_calls`；一次真实 HTTP = 1 行 `model_attempts` | `request_id`（逻辑）/ `attempt_no`（物理） |
| 2 | **本地幂等 vs 供应商幂等** | 本地：同一幂等键不重复处理；供应商：服务端自己去重 | 只有本地。**供应商端是否有幂等机制：UNKNOWN** |
| 3 | **明确未发送 vs 可能已发送** | 连接建立失败 → 确定未发出；已发出但读不到响应 → 可能已处理 | `TransportError.sent`（Batch 1 已有） |
| 4 | **确定失败 vs outcome_unknown** | 服务端明确拒绝 / 无法判断 | `failed` / `outcome_unknown`（两个不同终态） |
| 5 | **重试 vs 新建逻辑调用** | 重试：同一 `request_id` 下 `attempt_no` 递增；新建：新 `request_id` | 重试**不**产生新的逻辑调用行 |

### 关于 exactly-once 的明确声明

> **本系统不承诺 exactly-once。**
>
> 理由：本地幂等只能保证"同一个幂等键不会被我们重复处理"，
> 无法保证"这次 HTTP 在服务端只执行了一次"。网络中断后的重试、网关超时后的重试，
> 都可能让服务端处理两次而本地只记一次。
>
> 官方文档（chat/completions 页面）**未能确认**存在 `Idempotency-Key` 之类的供应商端机制
> ——静态抓取只拿到 JS 外壳，检索无命中，因此标记 **UNKNOWN**。
> 即便将来确认存在，也需要实测验证才能改变这条声明。

---

## 1. 状态机与数据流

### 1.1 逻辑调用（model_calls）

```
                 ┌──────────────┐
   start_call →  │  in_flight   │
                 └──────┬───────┘
        ┌───────────────┼─────────────────┬──────────────────┐
        │               │                 │                  │
   成功收尾         确定失败          无法确定            预算不足
        │               │                 │                  │
        ▼               ▼                 ▼                  ▼
   ┌─────────┐    ┌──────────┐    ┌────────────────┐  ┌───────────────┐
   │ success │    │  failed  │    │ outcome_unknown│  │ budget_blocked│
   └─────────┘    └──────────┘    └────────────────┘  └───────────────┘
        └───────────────┴─────────────────┴──────────────────┘
                       终态：不可再修改（DB 触发器强制）
```

合法转移（Batch 2 追加）：
- `in_flight → success`：拿到 200 且解析通过；
- `in_flight → failed`：**能证明服务端未处理或明确拒绝**（4xx 拒绝、503、连接未发出且重试耗尽）；
- `in_flight → outcome_unknown`：请求可能已到达服务端（读超时、连接中断、5xx 无法证明、崩溃遗留）；
- `in_flight → budget_blocked`：预留失败，**请求从未发出**。

非法（数据库层面就会拒绝）：终态之间的任何转移、终态回退到 `in_flight`。

### 1.2 物理请求（model_attempts）

```
attempt 1 ──成功──→ status=success
    │
    ├── 可重试错误（未证明已处理）→ attempt 2 …（最多 max_attempts）
    │
    └── 不可重试 / 无法确定 → status=failed | unknown（停止）
```

`attempts` 是**追加型表**：不更新、不删除。`retry_count = attempt_count - 1`。

### 1.3 一次调用的完整数据流（Batch 2）

```
① 幂等检查（可选）
   idempotency_key 非空 → SELECT model_calls WHERE idempotency_key = ?
     ├─ 命中 success/failed/unknown → 直接返回历史（不发请求）
     ├─ 命中 in_flight              → 抛 IdempotentInProgress（不发请求）
     └─ 未命中 → 继续

② 预算预留（日 + 月，原子）
   失败 → 写 model_calls(status=budget_blocked) → 返回（无 HTTP）

③ 写 in_flight（提交）+ 预算预留记录关联 request_id

④ 循环 attempt = 1..max_attempts
     ├─ transport.send
     ├─ 200 → 解析 → 成功，跳出
     ├─ 可重试 → 记 attempt(failed, retryable=true, backoff=X) → sleep → 下一轮
     ├─ 不可重试确定失败 → 记 attempt(failed) → 跳出
     └─ 已发出但无响应 → 记 attempt(unknown) → 跳出（**不重试**）

⑤ 收尾（同一事务）
     success → 结算预算（actual=估算）/ 写 tokens+cost
     failed  → 释放预算 / 写 error_class
     unknown → **保留预算预留**（可能已计费）/ 写 error_class=OUTCOME_UNKNOWN
     attempts 全部已写入
```

---

## 2. 幂等机制

### 2.1 键的生成

| 来源 | 规则 |
|---|---|
| 调用方显式提供 | **推荐**。业务语义键，如 `ED-RES-0007:extract:v3:block03` |
| 未提供 | `NULL` → 每次都算**新的逻辑调用**（不做任何去重） |

**刻意不做的**：不根据"输入内容哈希"自动生成幂等键。
原因：那会让"同一个问题问两次"被静默去重，第二次拿不到答案也没有新调用记录 —— 这是最反直觉的失败方式。

### 2.2 作用域（已实现：迁移 014）

**唯一性是 `(作用域, 键)`，不是全局字符串。**

```
idempotency_scope = <actor>#<business_scope>
例：researcher-agent#ED-SEL-0007
```

| 组成 | 来源 | 校验 |
|---|---|---|
| `actor` | Gateway 构造时确定（调用主体） | `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` |
| `business_scope` | 调用方传入（业务边界，如选题 ID） | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$`，缺省 `default` |
| `idempotency_key` | **只由调用方提供** | 长度 8—128，`^[A-Za-z0-9][A-Za-z0-9._:-]*$` |

数据库层同时有 CHECK 兜底（`idempotency_key_format` / `idempotency_scope_format`），
应用层校验失败时**不会走到数据库、也不会发请求**。

**系统绝不做的事**：不自动生成幂等键；不从 Prompt 内容派生幂等键；不用全局字符串代替作用域。

### 2.3 请求指纹与冲突（已实现）

`request_fingerprint = SHA-256(canonical{provider, model, messages, params})`

- 规范化：字典键排序、UTF-8、紧凑分隔符 → 同样内容永远同一指纹；
- 覆盖：换模型、换消息、换参数，指纹全变；
- 同键不同指纹 → **`IdempotencyConflict`**：拒绝执行、不发请求、不覆盖原记录、不新建行。

### 2.3.1 命中语义（已实现）

| 已有状态 | 行为 | 是否发请求 |
|---|---|---|
| `in_flight` | 抛 `IdempotentInProgress`（含已有 call_id） | ❌ |
| `success` | 返回 `replayed=True` + 已有元数据 | ❌ |
| `failed` | 返回 `replayed=True` + 已有失败 | ❌ |
| `outcome_unknown` | 返回 `replayed=True` + 未知 | ❌ 绝不重发 |
| 键不存在 | 抢占成功，正常执行 | ✅ |

重放仍返回 `completion=None`；**AI-3 起原始响应写入本地 AuditStore**，
可通过 `recover_candidates_from_audit` 离线复核/恢复，不需要重放请求。

### 2.4 并发同键

靠数据库唯一约束，不靠应用锁：

```
两个请求同时带 key=K
  A: INSERT ... key=K 成功
  B: INSERT ... key=K → UniqueViolation
  B: SELECT ... key=K → 看到 A 的 in_flight → 抛 IdempotentInProgress
```

这是**跨进程有效**的（共享数据库）。但它只保证"只有一个逻辑调用被创建"，
**不保证** A 的 HTTP 在服务端只执行一次（见 §0 的声明）。

### 2.5 本地幂等拿不回正文（必须承认的局限）

Batch 1 当时未持久化原始响应；AI-3 已增加本地 AuditStore（文件权限 600/700），
重放仍只返回元数据，但审计文件保留原始响应，可离线恢复候选。

调用方若需要正文：必须在业务层自己保存解析结果（后续 Batch 或业务表）。
**不能声称"幂等命中会返回相同答案"——这是做不到的。**

### 2.6 供应商端幂等

| 项 | 状态 |
|---|---|
| DeepSeek 是否支持幂等键请求头 | **UNKNOWN**（官方页面静态抓取无命中） |
| 本设计是否依赖它 | **不依赖** |
| 若将来确认支持 | 需单独验证（同一键发两次、看服务端是否只计费一次），验证前不改变 §0 的声明 |

---

## 3. 有限重试

### 3.1 分类表（核心判断：能否证明"服务端未处理"）

| 情形 | 可重试 | 终态 | 依据 |
|---|---|---|---|
| 连接建立失败（`sent=False`） | ✅ | — | 请求确定未发出 |
| 400 / 413 / 422 | ❌ | `failed` | 请求本身有问题，重发不会有不同结果 |
| 401 / 403 | ❌ | `failed` | 认证问题，重试无意义 |
| **402** | ❌ | `failed` | 余额不足；**不是限流**，重试只会更多失败 |
| 429 | ✅（尊重 `Retry-After`） | — | 服务端明确限流、未受理 |
| 503 | ✅ | — | 官方措辞为过载、稍后重试 → 视为未处理 |
| 500 | ❌ | `outcome_unknown` | 可能已处理中出错，**无法证明未计费** |
| 502 / 504 | ❌ | `outcome_unknown` | 网关层，上游可能已执行 |
| 408 | ❌ | `outcome_unknown` | 无法确认是否已开始处理 |
| 读超时 / 发送后连接中断 | ❌ | `outcome_unknown` | 请求可能已到达 |
| 200 但结构非法 | ❌ | `failed`（`RESPONSE_INVALID`） | 服务端已处理并计费；重发=再计费一次 |

> **500 不重试是刻意选择**：可靠性让位于"不重复计费"。
> 可配置项 `retry_on_server_error`（默认 `false`），开启后由使用者承担重复计费风险。

### 3.2 次数与退避

| 项 | 值 | 说明 |
|---|---|---|
| `max_attempts` | 3（含首次），硬上限 5 | 配置项，代码里再夹一次 |
| 退避 | `base 500ms × 2^(n-1)`，full jitter | 上限 8s |
| `Retry-After` | 优先采用；> 30s 则放弃重试 | 放弃时按"未处理"记 `failed` |
| 总时限 | 单次调用不超过 `total_timeout`（180s，配置） | 超时即停止重试 |
| 退避可中断 | sleep 期间可被取消（进程退出） | 中断后 `in_flight` 由巡检处理 |

### 3.3 重试 vs 新建逻辑调用

| 场景 | 处理 |
|---|---|
| 同一次 `request_id`，第 2 次物理请求 | **重试**：`attempt_no=2`，`retry_count=1` |
| 用户重新点"生成" | **新逻辑调用**：新 `request_id`，新 `idempotency_key`（若提供） |
| 幂等键命中 `failed` 后想再来一次 | **新逻辑调用**：旧键不能复用（会一直返回失败） |

---

## 4. outcome_unknown 的处理

### 4.1 产生条件（穷举）

1. 请求已发出，读响应超时；
2. 请求已发出，连接被重置/中断；
3. 收到 500 / 502 / 504 / 408（无法证明未处理）；
4. 进程崩溃、断电、被 kill 后遗留的 `in_flight`；
5. 未预期异常（代码 bug），且发生在发送之后。

### 4.2 语义

- **不是失败**：不能写成 `failed`（会让人以为没花钱）；
- **不是成功**：不能写成 `success`（会让人以为拿到了结果）；
- 费用列必须为 `NULL`（`cost_null_when_not_success` 约束）；
- 必须带 `error_class`（`unknown_needs_reason` 约束）。

### 4.3 后续动作

| 动作 | 是否允许 |
|---|---|
| 自动重发 | ❌ 永不允许 |
| 释放预算预留 | ❌ 不释放（可能已计费） |
| 由人确认后重发 | ✅ 需用**新** `idempotency_key`，并在业务层记录"这是补偿调用" |
| 巡检时改为 success/failed | ❌ 永不 |

---

## 5. 崩溃巡检与恢复

### 5.1 扫描条件

```sql
status = 'in_flight'
AND started_at < now() - (interval '15 minutes')   -- 可配 STALE_MINUTES
```

### 5.2 动作（已定：只报告，不自动修复）

审批决定：**第一版巡检只生成报告，不做任何 UPDATE。**

报告内容：stale 的 `request_id` 列表、`started_at`、`scope`、幂等键、预留状态、
以及"可能需要人工确认"的提示。原因：自动把 `in_flight` 改成 `outcome_unknown`
会掩盖"进程其实还在跑"的情况，且无法区分崩溃与长耗时调用。

以下 SQL 是**将来**自动修复版本的设计，本批不实现、不执行：

```sql
UPDATE model_calls
   SET status = 'outcome_unknown',
       finished_at = now(),
       error_class = 'STALE_IN_FLIGHT',
       error_code = 'stale_in_flight',
       error_message_redacted = '进程中断或未收尾的调用（巡检判定）'
 WHERE request_id = ANY(...)
   AND status = 'in_flight'          -- 幂等保证：第二次影响 0 行
```

同时：
- `audit_log` 写一条 `sweep_stale_in_flight`（含 request_id 列表、阈值、执行者）；
- 关联的预算预留**不释放**，转入"待人工判定"队列（见 §6.4）。

### 5.3 绝不做的事

- 不把 `in_flight` 改成 `success`；
- 不把 `in_flight` 改成 `failed`；
- 不碰任何终态行（DB 触发器也会拒绝）；
- 不删除任何记录。

### 5.4 巡检形式

第一版：**手动 CLI，只读**——`python -m unsheltered sweep --report-only [--minutes 15]`，
输出报告，不改数据库。定时化与自动修复都留到后续批次。

**实现状态：NOT_IMPLEMENTED**（本批只做幂等）。

---

## 6. 并发安全预算

### 6.1 预留 → 结算 / 释放

| 时机 | 动作 | 已有函数 |
|---|---|---|
| 发请求前 | 日 + 月**原子**预留 | `reserve_budget(scope, day, month_start, cap_day, cap_month, amount, request_id)` |
| 成功 | 结算 `actual = 估算费用` | `settle_budget(reservation_id, actual)` |
| 确定失败（未发送 / 被拒绝） | 释放 | `release_budget(reservation_id)` |
| outcome_unknown | **既不结算也不释放** | —（保留到人工判定） |
| 预算不足 | 不发请求，写 `budget_blocked` | — |

### 6.2 预留金额怎么估

`amount = 一个偏保守的上限`：按 `max_tokens`（或模型默认）+ 输入预估，乘以**峰时**价格。
宁可高估（多占预算），不可低估（超支）。预估与实际之间的差额在结算时归还。

### 6.3 并发竞争

已有实现依赖单条 UPDATE 的原子性：

```sql
UPDATE budget_periods
   SET reserved_usd = reserved_usd + :amount
 WHERE scope = :scope AND period_kind = 'day' AND period_start = :day
   AND reserved_usd + spent_usd + :amount <= cap_usd
```

两个连接同时预留时，行锁串行化；后到者在 READ COMMITTED 下重新求值条件，
不满足则 `ROW_COUNT = 0` → 抛 `budget_exceeded`。
**已在 Phase 2 前置工程用双连接并发测试验证过（结果 `['ok','rejected']`）。**
Batch 2 需要补的是：**在真实 Gateway 调用路径上的并发测试**（预算与幂等交叉）。

### 6.4 unknown 调用的预算归属（已定：预留，不计 spent）

审批决定：**outcome_unknown 只占用预留（保持 `held`），不计入实际花费 `spent_usd`。**

| 项 | 规则 |
|---|---|
| 预留状态 | 保持 `held`，不释放、不结算 |
| `spent_usd` | **不增加**（没有可确认的实际花费） |
| `reserved_usd` | 保持占用（这笔钱可能已经花掉，不能再借给别人） |
| 释放条件 | 只能由人确认后显式释放（本批不做自动释放） |
| 记录 | `audit_log` 记一条"unknown 占用预留，待人工判定" |

为什么不按上限结算：结算会把"估计"写进实际花费，与"费用只能是估算"的口径冲突；
而释放会让预算低估已花费。**占用但不结算**是唯一既不撒谎也不超支的做法。

**实现状态：NOT_IMPLEMENTED**（本批只做幂等，预算在后续批次）。

---

## 6.5 模型身份不一致时的失败关闭策略（**已实施，Batch 1.1 / A4**）

审批要求：模型身份不一致时要**失败关闭（fail-closed）**，不是仅告警。

| 情形 | 当前实现（Batch 1.1） | 已定策略（待实施） |
|---|---|---|
| `response_model` 与请求模型**不一致** | 业务成功 + 告警（旧） | **判失败**：`MODEL_IDENTITY_MISMATCH`，内容不交付；供应商 usage 与费用仍记录（已实施） |
| `response_model` **缺失** | 业务成功 + 告警 | **允许交付**，但保留 `state=missing` 与 `response_model_missing:unverified` 警告（已实施；审批决定：不因缺失拒付，但必须标记未验证） |
| 一致 | 成功 | 不变 |

理由：内容可用不等于"这条结果来自我要求的模型"。若中间层换了模型，
下游所有引用该结果的知识卡都会带着错误的身份标签，事后无法追溯。

**实现状态：IMPLEMENTED**（`gateway.py` 成功分支前置判定；`errors.py` 新增 `MODEL_IDENTITY_MISMATCH`）。
测试：`test_response_model_mismatch_fails_closed`、`test_mismatch_usage_is_still_recorded_with_tokens`、
`test_missing_response_model_is_marked_unverified`（已按新契约改写）。

**风险说明（missing 允许交付）**：响应未回显模型时无法证明身份，但拒绝交付会因供应商行为变化
而大面积失败。当前策略是"交付但标记未验证"，下游若需要强身份保证，应显式检查
`provider_usage.response_model_state`。

---

## 7. 数据库迁移需求（**本轮不执行**）

### 7.1 已实施：迁移 013（provider_usage）与 014（幂等作用域）

> 原设计只计划了一个索引迁移；实际实施后为两个迁移：
> - `013_provider_usage.sql`：Batch 1.1 的供应商用量与费用（见 docs/14）
> - `014_idempotency_scope.sql`：幂等作用域 + 请求指纹 + 复合唯一约束

### 7.1.1 原计划：索引（已包含在 013 中）

```sql
-- 巡检扫描用：status='in_flight' 的行按 started_at 找老的
CREATE INDEX model_calls_stale_idx
    ON model_calls (started_at)
    WHERE status = 'in_flight';
```

- 纯索引、可回滚（`DROP INDEX`）、不改任何约束；
- 不加列、不改枚举、不动 Phase 1 的结构。

### 7.2 明确不需要迁移的部分

| 需求 | 现状 |
|---|---|
| 幂等去重 | `model_calls.idempotency_key` 已有 UNIQUE |
| 重试计数 | `retry_count` / `attempt_count` 已存在 |
| 预留冻结 | `budget_reservations` 已有 `held/consumed/released` 状态机 |
| unknown 判定 | `outcome_unknown` 已是合法枚举值 |
| 巡检审计 | `audit_log` 已存在 |

**结论：Batch 2 只需一个索引迁移。** 如果实施中发现还需要加列，必须先报告，不得自行改约束。

---

## 8. 失败场景测试矩阵（设计，未实施）

| # | 场景 | 期望 | 验证方式 |
|---|---|---|---|
| 1 | 同键第二次调用，首次已 success | 不发 HTTP，返回 `replayed=True` | FakeTransport 调用计数 = 1 |
| 2 | 同键并发（两个连接） | 只有一个创建逻辑调用；另一个 `IdempotentInProgress` | 双连接 + 唯一约束 |
| 3 | 同键命中 `failed` | 返回历史失败，不重发 | 调用计数不变 |
| 4 | 同键命中 `outcome_unknown` | 返回未知，不重发 | 调用计数不变 |
| 5 | 空幂等键两次调用 | 两次都是新逻辑调用（2 个 request_id） | 计数 = 2 |
| 6 | 连接失败（sent=False）后重试成功 | 1 行 model_calls，2 行 attempts，`retry_count=1` | 账本断言 |
| 7 | 429 + `Retry-After: 1` | 重试 1 次成功；退避 ≈1s | 假时钟/记录 backoff_ms |
| 8 | 429 三次全失败 | `failed`，`retry_count=2`，3 行 attempts | 账本断言 |
| 9 | 401 | 不重试，`failed`，attempts=1 | 计数 |
| 10 | 402 | 不重试，`failed`，错误类 `INSUFFICIENT_BALANCE` | 计数 + 分类 |
| 11 | 503 两次后成功 | 成功，attempts=3 | 计数 |
| 12 | 500 | 不重试，`outcome_unknown` | 终态断言 |
| 13 | 504 | 不重试，`outcome_unknown` | 同上 |
| 14 | 读超时（sent=True） | 不重试，`outcome_unknown` | 调用计数 = 1 |
| 15 | 重试耗尽 | `failed`，最后 attempt 的 `error_class` 为准 | 账本 |
| 16 | 预算不足 | 不发 HTTP，`budget_blocked`，无 attempts 行 | 计数 = 0 |
| 17 | 并发预算竞争（cap 只够一个） | 一个成功、一个 `budget_blocked` | 双连接并发 |
| 18 | 成功结算 | `spent_usd` 增加实际估算、`reserved_usd` 归零 | 预算表断言 |
| 19 | 失败释放 | `reserved_usd` 归零、`spent_usd` 不变 | 预算表断言 |
| 20 | unknown 不释放 | 预留保持 `held` | 预算表断言 |
| 21 | 巡检扫到 15 分钟前的 in_flight | 变为 `outcome_unknown`，`error_class=STALE_IN_FLIGHT` | 直接 UPDATE started_at 造数据 |
| 22 | 巡检第二次执行 | 影响 0 行（幂等） | 返回值 |
| 23 | 巡检不碰 success/failed | 终态行完全不变 | 前后快照比对 |
| 24 | 巡检写审计 | `audit_log` 有 `sweep_stale_in_flight` | 查询 |
| 25 | 崩溃可见性（进程被杀） | 已提交的 in_flight 仍在，巡检可发现 | 子进程 + kill -9 |

---

## 9. 对 Batch 1 代码的改动面（实施时）

Batch 1 已验收，改动必须最小且可审计：

| 文件 | 改动 | 风险 |
|---|---|---|
| `gateway.py` | `call()` 内部改为：幂等检查 → 预算预留 → attempt 循环 → 收尾；新增参数（`idempotency_key` 已有、`reserve: bool`） | 中：核心路径重写，但 Batch 1 的 19 个集成测试可继续作为回归 |
| 新增 `retry.py` | 退避与分类执行 | 低：纯函数 |
| 新增 `idempotency.py` | 键解析、命中判定 | 低 |
| 新增 `sweeper.py` | 巡检 | 低 |
| `cli.py` | 加 `sweep` 子命令 | 低 |

**不改**：`errors.py` 的分类表（Batch 1 已正确）、`ledger.py` 的写入语义（只加 `bump_retry` 方法）、
`transport.py`、数据库 001—012。

---

## 10. 验收标准（Batch 2 完成时）

1. 第 8 节 25 个场景全部有测试且通过；
2. 原有 215 个测试一个不坏；
3. 幂等命中**不产生**任何 HTTP 请求（计数断言）；
4. `outcome_unknown` 从不被自动重试（代码层断言 + 计数断言）；
5. 巡检两次执行，第二次影响 0 行；
6. 并发预算竞争测试：两连接，恰好一个成功；
7. 持久库指纹在测试前后一致；
8. 明确记录"不承诺 exactly-once"。

---

## 11. 需要你确认的四个决策

| # | 决策 | 我的建议 | 不确认的后果 |
|---|---|---|---|
| 1 | 500 是否重试 | **不重试**（记为 `outcome_unknown`） | 若重试，可能重复计费 |
| 2 | 幂等键未提供时是否自动生成 | **不生成**（每次都是新调用） | 自动生成会让"问两遍"被静默去重 |
| 3 | unknown 调用的预留如何处置 | **按预留上限结算**（记录为上限估计） | 否则预算会低估已花费 |
| 4 | 巡检是否定时执行 | **Batch 2 只做手动 CLI** | 定时化会让失败更难排查 |

---

## 12. 本轮明确未做的事

- 未写任何 Batch 2 代码（`retry.py` / `idempotency.py` / `sweeper.py` 均不存在）；
- 未执行迁移 013；
- 未安装 `cryptography`；
- 未把节假日空数据当完整数据使用（仍按 `conservative_peak` 高估）；
- 未把费用估算写成账单；
- 真实 API 冒烟测试：**未执行**（本机无 Key，见验收报告）。
