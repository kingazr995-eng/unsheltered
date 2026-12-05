# Phase 2 · Batch 2-A 验收（幂等）

> 执行时间：2026-12-03 14:30—14:50 (Asia/Shanghai)
> 范围：**只做幂等**。未做自动重试、预算预留/扣减、崩溃巡检、Prompt Registry、自动恢复。
> 结果：**通过**。254 个测试全过（原 231 + 新增 23），迁移 014 已应用到持久库。

---

## 1. 更新后的 docs/13

四处按审批修订，均标注了实现状态：

| 位置 | 修订 |
|---|---|
| §2.2 / §2.3 / §2.3.1 | 作用域改为 `<actor>#<business_scope>`、请求指纹、命中语义表；标「已实现」 |
| §5.2 / §5.4 | 巡检改为**只生成报告、不自动修复**；标「未实施」 |
| §6.4 | `outcome_unknown` 改为**占用预留、不计入 spent**；标「未实施」 |
| §6.5（新增） | 模型身份不一致的**失败关闭**策略（mismatch 与 missing 都判失败）；标「未实施」 |
| §7 | 迁移状态更新为 013（已实施）+ 014（已实施） |

---

## 2. 迁移文件

### 新增：`migrations/014_idempotency_scope.sql`

| 变更 | 内容 |
|---|---|
| 新增列 | `idempotency_scope text`、`request_fingerprint char(64)` |
| 删除约束 | `model_calls_idempotency_key_key`（全局唯一） |
| 新增约束 | `idempotency_scoped_unique UNIQUE (idempotency_scope, idempotency_key)` |
| 新增约束 | `idempotency_fields_together`（键/作用域/指纹同时存在或同时为空） |
| 新增约束 | 三个格式 CHECK（键、作用域、指纹） |
| 函数替换 | `model_calls_finalize_only()` 增加对 scope/指纹的身份保护 |
| 新增索引 | `model_calls_scope_idx`（按作用域统计） |

**未修改任何历史迁移文件**（001—013 逐字节未动，见第 8 节）。

### 契约变更（需知悉）

`test_phase2_schema.py` 有两个用例固化的是「全局唯一键」旧契约，被新约束正确拦下，已按新契约改写：

- `test_in_flight_row_can_be_created_before_request`：去掉无关的幂等键参数；
- `test_idempotency_key_is_unique` → `test_idempotency_key_is_unique_within_scope`：
  改为「同作用域拒绝、不同作用域允许」；
- 新增 `test_idempotency_fields_must_be_together`。

---

## 3. 幂等键作用域与请求指纹设计

### 3.1 作用域

```
idempotency_scope = <actor>#<business_scope>
例：researcher-agent#ED-SEL-0007
```

| 组成 | 来源 | 校验规则 |
|---|---|---|
| `actor` | Gateway 构造参数（调用主体） | `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` |
| `business_scope` | 调用方传入（业务边界） | `^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$`，缺省 `default` |
| `idempotency_key` | **仅调用方提供** | 长度 8—128，`^[A-Za-z0-9][A-Za-z0-9._:-]*$` |

**唯一性 = `(scope, key)`**，不是全局字符串。两个不同选题、两个不同主体用同一个键，互不影响。

系统**不做**：不自动生成键、不从 Prompt 内容派生键、不用单一全局字符串代替作用域。

应用层校验（`idempotency.py`）与数据库 CHECK 双层拦截；应用层失败时既不入库也不发请求。

### 3.2 请求指纹

```
request_fingerprint = SHA-256(canonical{provider, model, messages, params})
canonical = 键排序 + UTF-8 + 紧凑分隔符（",", ":"）
```

- 参数顺序不同 → 同指纹；
- 换模型 / 换消息 / 换参数 → 不同指纹；
- 同键不同指纹 → `IdempotencyConflict`：**拒绝执行、不发请求、不覆盖原记录、不新建行**。

---

## 4. 并发控制实现方式

**完全不依赖进程内锁。** 抢占靠一条 SQL：

```sql
INSERT INTO model_calls (...) VALUES (...)
ON CONFLICT (idempotency_scope, idempotency_key) DO NOTHING
RETURNING request_id
```

- 返回一行 → 抢到执行权，继续发请求；
- 返回 0 行 → 已有记录，按命中语义处理。

并发正确性来自数据库：第二个写入者会**阻塞在唯一索引上**，直到第一个事务提交或回滚；
提交后它拿到 0 行并读到已提交记录；回滚则它自己插入成功。
跨进程、跨机器都成立（共享数据库即可）。

### 4.1 持久化边界（本轮最重要的一条设计）

数据库事务与外部 HTTP 不是一个原子事务，因此顺序被固定为：

```
① 用幂等键抢占并提交 in_flight 行     ← 数据库事务（autocommit，立即提交）
② 提交成功后，才发送供应商请求
③ 请求回来后，在另一个事务里写 attempt + provider_usage + 终态
```

| 崩溃点 | 结果 | 同键再次提交 |
|---|---|---|
| ① 之前 | 无记录、请求未发 | 正常新建并执行 |
| ① 之后、② 之前 | 留下 `in_flight`，请求未发 | `IdempotentInProgress`，不重发 |
| ② 期间 | 留下 `in_flight`，供应商可能已处理 | `IdempotentInProgress`，**不重发** |
| ③ 失败 | `in_flight` 残留 | 同上，等人工/巡检报告 |
| ① 数据库失败 | 请求**绝不发出** | 无记录，可重试 |

**"请求已发但没有记录"这种状态在本设计下不可能出现**，因为记录先于请求提交。

---

## 5. 测试总数与完整结果

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q
254 passed in 3.36s
```

| 项 | 数值 |
|---|---|
| 用例总数 | **254**（原 231 + 新增 23） |
| 通过 / 失败 / 跳过 | 254 / 0 / 0 |

新增文件 `tests/test_idempotency.py`（23 个）。

审批要求的九项逐条对应：

| # | 测试 | 用例 | 结果 |
|---|---|---|---|
| 1 | 首次提交新键 | `test_new_key_creates_call_and_executes` | ✅ |
| 2 | 相同键、相同请求 | `test_same_key_same_request_replays` | ✅ |
| 3 | 相同键、不同请求 | `test_same_key_different_request_is_rejected` + `test_param_change_also_counts_as_conflict` | ✅ |
| 4 | 已成功调用再次提交 | 同 #2 | ✅ |
| 5 | 已失败调用再次提交 | `test_failed_call_replays_without_rerun` | ✅ |
| 6 | 未知状态再次提交 | `test_outcome_unknown_replays_without_resend` | ✅ |
| 7 | 两进程并发同键 | `test_concurrent_same_key_sends_only_one_request` | ✅ |
| 8 | 不同作用域同键 | `test_same_key_in_different_scope_is_independent` + `test_different_actor_with_same_key_is_isolated` | ✅ |
| 9 | 未提供幂等键 | `test_without_key_every_call_is_new` | ✅ |
| 10 | 数据库提交失败 | `test_database_failure_prevents_sending` | ✅ |

额外覆盖：`in_flight` 命中、6 种非法键、3 种非法作用域、作用域拼接规则、
指纹稳定性与敏感性、坏键在发请求前被拒。

---

## 6. 供应商请求次数的实际验证

测试用 `CountingTransport` 直接数 `send()` 被调用几次，而不是只看返回值：

| 场景 | 供应商请求次数（实测断言值） |
|---|---|
| 新键首次提交 | **1** |
| 同键同请求第二次 | **1**（未增加） |
| 同键不同请求 | **1**（冲突，未发） |
| 同键命中 failed / outcome_unknown | **1**（未重发） |
| 不同作用域同键 | **2**（各自执行） |
| 未提供键两次 | **2** |
| 并发同键（两连接） | **1**（实测） |
| 数据库写入失败 | **0** |

并发用例的断言原文：

```python
assert transport.calls == 1, "供应商请求次数必须是 1，实际 %d（outcomes=%r）"
assert kinds.count("success") == 1, "只能有一个获得执行权"
assert kinds[1] in ("in_progress", "success")
assert calls_of(conn_a, "job-0007-concurrent") == 1
```

---

## 7. 持久开发库迁移前后指纹

| 时点 | 迁移 | 表 | 索引 | 行数合计 | 指纹 |
|---|---|---|---|---|---|
| 应用 014 前 | 13 | 31 | 86 | 187 | `32e3d2953ed0ddccbcb394e4f418d261` |
| 应用 014 后 | **14** | 31 | **87** | 188 | `dc4372d854c37f6e0097f1c7dbed3271` |
| 跑完 254 测试后 | 14 | 31 | 87 | 188 | `dc4372d854c37f6e0097f1c7dbed3271`（不变） |

行数 +1 是 `schema_migrations` 自身新增一行；业务数据未变，测试仍只用临时库。

---

## 8. 历史迁移完整性校验

```
[DB] schema_migrations 共 14 行
逐条比对文件 SHA-256：与文件不一致 = 无 ✅
001—014 全部一致: True
```

---

## 9. 已知风险与未验证事项

| # | 项 | 状态 |
|---|---|---|
| 1 | 重放仍 `completion=None`；AI-3 本地 AuditStore 保留原始响应供离线恢复 | 已被 AuditStore/恢复路径覆盖，但不是网络重放 |
| 2 | `budget_blocked` / `invalid_output` 等其它终态的命中语义 | 代码按"返回已有结果"处理，但没有专门用例（本批不会产生这两种状态） |
| 3 | 并发用例的第二个线程可能拿到 `idempotent_in_progress` 或重放，取决于时序 | 测试接受两种结果，只硬性断言"请求次数 = 1" |
| 4 | 幂等键语义跨**数据库**不成立（只在本库唯一） | 已知；多库部署需上层路由 |
| 5 | 模型身份失败关闭（docs/13 §6.5） | **未实施**，当前仍只告警 |
| 6 | `outcome_unknown` 的预算占用 | **未实施**（预算在后续批次） |
| 7 | 崩溃巡检 | **未实施**（只报告版本也未写） |
| 8 | 真实 API 上验证幂等 | 未做（本轮未发起真实请求） |
| 9 | Docker 部署 | 仍 NOT_VERIFIED |

---

## 10. 本轮明确未做的事

- 未写重试、预算、巡检、Prompt Registry、自动恢复的任何代码；
- 未发起真实 API 调用；
- 未改动 001—013；
- 未放宽任何 Phase 1 约束；
- 未安装新依赖（`cryptography` 仍未批准）。

---

## 11. 下一批（有限重试）的入口条件

幂等已就位，重试可以安全地架在它之上：

1. 重试只增加 `attempt_no`，**不新建逻辑调用**，因此天然被幂等保护；
2. 但要注意：`outcome_unknown` **不得重试**（幂等语义要求），重试只对
   `CONNECTION_ERROR`（确定未发出）与 `429/503`（服务端明确未受理）生效；
3. 500/502/504/408 仍按已批准决定：不重试、判 `outcome_unknown`。
