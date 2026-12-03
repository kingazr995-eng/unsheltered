# 阶段 A · 工程基线修复验收（2026-12-03）

> 范围：A1 探针清理、A2 测试库保护、A3 历史 usage 标记、A4 模型身份失败关闭。
> **未进入阶段 B**；未设计迁移 015；未开始业务竖切。
> 结论：**通过（待你审核）**。259 测试全过，持久库 187 行，历史迁移 checksum 全部一致。

---

## 1. 修改文件列表

### 新增（3）

| 文件 | 作用 |
|---|---|
| `tests/dbtest.py` | 测试库身份守卫（`assert_test_database` / `open_guarded` / `DatabaseGuardError`） |
| `tests/test_db_guard.py` | 守卫的正负向测试（4 个用例） |
| `backups/probe-cleanup-20261203.json` | 三条探针记录的完整备份（1,179 字节） |

### 修改（10）

| 文件 | 改动 |
|---|---|
| `src/unsheltered/errors.py` | 新增 `ErrorCode.MODEL_IDENTITY_MISMATCH`，加入不可重试集合 |
| `src/unsheltered/gateway.py` | 成功分支前置"身份不一致 → 失败关闭"判定 |
| `docs/13-Phase2-Batch2设计.md` | §6.5 从"未实施"改为"已实施"，并按批准更新 missing 策略 |
| `tests/conftest.py` | 暴露 `pgdata`/`db_name`；`conn` fixture 走守卫；文档字符串更正（10 → 全部迁移） |
| `tests/test_batch11_fixes.py` | mismatch 用例改为失败关闭 + 新增 token 保留用例；missing 用例补 `ok` 断言 |
| `tests/test_gateway_integration.py` | `db` fixture + 自建连接走守卫 |
| `tests/test_idempotency.py` | `db` fixture + 并发连接 + 故障用例走守卫 |
| `tests/test_ledger.py` | 数据库故障用例连接走守卫 |
| `tests/test_migrations_lifecycle.py` | 两处 admin 连接走守卫 |
| `tests/test_phase2_schema.py` | 并发预算用例连接走守卫 |

**未新增迁移**（阶段 A 不改数据库结构）。

---

## 2. A1 · 探针数据清理

### 2.1 备份（执行前）

```
文件      : backups/probe-cleanup-20261203.json
大小      : 1,179 字节
SHA-256   : 485f5d4b785934082ed2f980bf4bc063714e196c78f41bdc08ba288a6876fff0
内容      : 三张表的完整行（row_to_json）+ 导出时间 + 库名
```

### 2.2 执行前核对

| 检查 | 结果 |
|---|---|
| `selections` id=`6cb1bfa9…` 且 created_at 匹配 | 1 行 |
| `research_reports` id=`65db6cfa…`、created_at 匹配、`selection_id` 指向该 selection | 1 行 |
| `scripts` id=`ff76f7c6…`、created_at 匹配、`report_id` 指向该 report | 1 行 |
| 被它们引用的 `claims` / `asset_usages` | 0 行（无级联影响） |
| 清理前全库行数 | 188 |

### 2.3 执行（显式事务，未使用 `conn.transaction()`）

```sql
BEGIN;
DELETE FROM scripts          WHERE id='ff76f7c6-…' AND created_at='2026-12-03 13:23:59.221197+08';  -- 1 行
DELETE FROM research_reports WHERE id='65db6cfa-…' AND created_at=… AND selection_id='6cb1bfa9-…'; -- 1 行
DELETE FROM selections       WHERE id='6cb1bfa9-…' AND created_at=…;                                -- 1 行
-- 事务内校验：三表为 0；其余 28 张表行数与非预期值比对，全部一致
COMMIT;
```

连接用 `autocommit=True` + 手动 `BEGIN/COMMIT`，**刻意不使用** `conn.transaction()`
（复核报告 §2.2 的根因就是它会在最外层提交）。任一行数不符会走 `ROLLBACK` 并退出。

### 2.4 执行后

| 检查 | 结果 |
|---|---|
| `selections` / `research_reports` / `scripts` | **0 / 0 / 0** |
| 其余表行数 | 无变化（事务内逐表比对通过） |
| 全库行数 | 188 → **185** |
| 数据库指纹 | `dc4372d8…` → **`c7edd522…`**（仅这三行的移除） |
| 备份文件 | 保留在 `backups/` |

---

## 3. A2 · 测试数据库保护

### 3.1 机制

`tests/dbtest.py`：

- `assert_test_database(conn, expected_pgdata)`：
  1. `SHOW data_directory` 必须是本会话临时集群（realpath 比对，兼容 macOS `/var`→`/private/var`）；
  2. `current_database()` 不得是持久库名（`FORBIDDEN_DB_NAMES = {"unsheltered"}`）；
  3. 不通过 → 关闭连接 + 抛 `DatabaseGuardError`。
- `open_guarded(settings, expected_pgdata, autocommit)`：**先在建连时的 autocommit 模式下完成校验，再切回调用方要求的模式**。

### 3.2 覆盖范围（已逐处替换）

| 位置 | 之前 | 现在 |
|---|---|---|
| `conftest.py` `conn` fixture | `psycopg.connect` | `open_guarded` |
| 3 个测试文件的 `db` fixture（autocommit=True） | 直连 | `open_guarded` |
| `test_gateway_integration` 的 observer 连接 | 直连 | `open_guarded` |
| `test_idempotency` 并发两连接 | 直连 | `open_guarded` |
| `test_ledger` 故障用例 | 直连 | `open_guarded` |
| `test_phase2_schema` 并发预算 | 直连 | `open_guarded` |
| `test_migrations_lifecycle` 两处 admin | 直连 | `open_guarded` |

`[CMD] grep psycopg.connect tests/ | grep -v open_guarded` → **空**，无绕过点。

### 3.3 守卫自身引入的缺陷（本轮抓出并修复）

第一次实现时，`open_guarded` 在 `autocommit=False` 下执行了两条校验 SELECT，
**开启了隐式事务**，导致调用方随后的 `conn.transaction()` 退化为 SAVEPOINT ——
`test_concurrent_reserve_only_one_wins` 立刻失败（`['ok','ok']`，两条预留都成功）。

这正是复核报告 §2.2 记录的同一个坑。修法：守卫在 `autocommit=True` 下校验，
完成后再切回 `False`（此时无打开事务，切换安全）。

### 3.4 负向测试（`tests/test_db_guard.py`，4 个）

| 用例 | 断言 |
|---|---|
| `test_guard_accepts_the_session_temp_cluster` | 正常放行，且库名/数据目录匹配 |
| `test_guard_rejects_foreign_data_directory` | 期望路径不符 → `DatabaseGuardError`（"非临时集群"） |
| `test_guard_rejects_persistent_database_name` | 在临时集群内建同名库 `unsheltered`，连接后守卫拒绝（"持久开发库名"）；测试结束删库 |
| `test_guard_is_applied_to_autocommit_fixture` | autocommit 连接同样被拦 |

---

## 4. A3 · 历史 usage 缺口

**约束**：`model_calls` 终态不可改（触发器强制），且不得补造 usage。因此采用**审计留痕**：

`[DB]` `audit_log` 新增 2 行（表此前为空）：

| action | entity_id | 内容 |
|---|---|---|
| `usage_unknown_marked` | `ea0432fb…`（失败调用） | `determination=UNKNOWN`、`token_usage=null`、`cost_estimated=null`、`backfill_performed=false`、原因（Batch 1 解析顺序导致 usage 从未读取、响应未持久化） |
| `usage_verified_retained` | `d928ad2b…`（成功调用） | `token_source=provider_response`、`cost_basis=price_sheet`、`cost_is_estimate=true` |

**没有修改任何 `model_calls` 行，没有插入 `provider_usage` 行，没有按输出长度推算。**

---

## 5. A4 · 模型身份失败关闭

### 5.1 实现

`src/unsheltered/gateway.py` 成功分支前置：

```python
if completion.response_model is not None and completion.response_model != completion.model:
    identity_error = ProviderError(
        ErrorCode.MODEL_IDENTITY_MISMATCH, ...,
        http_status=completion.http_status,
        usage_snapshot={usage, finish_reason, request_model, response_model, truncated, thinking})
    return self._finalise_error(request_id, identity_error, started)
```

结果：

| 情形 | 业务状态 | 内容是否交付 | provider_usage | model_calls.cost |
|---|---|---|---|---|
| `matched` | success | ✅ | 记录 | 有（估算） |
| `mismatch` | **failed** | **❌ 不交付** | **记录 tokens + 费用** | NULL（约束） |
| `missing` | success | ✅（带警告） | 记录 | 有（估算） |

### 5.2 测试（正向 + 负向）

| 用例 | 断言 |
|---|---|
| `test_response_model_mismatch_fails_closed` | `status=failed`、`completion=None`、`error=MODEL_IDENTITY_MISMATCH`、`http_status=200`、`provider_usage.cost>0`、`model_calls.cost=NULL` |
| `test_mismatch_usage_is_still_recorded_with_tokens` | tokens 0/12/16、费用 `0.00002280`（峰时） |
| `test_missing_response_model_is_marked_unverified` | **允许交付**（`ok=True`）、`state=missing`、有警告 |
| `test_matched_response_model_has_no_warning` | 无警告 |

**"mismatch 内容无法进入后续业务处理"的证明**：`CallResult.completion is None`
且 `status == "failed"` —— 调用方拿不到任何生成内容。

`docs/13 §6.5` 已同步改为"已实施"，并写明 `missing` 允许交付的风险
（下游若需强身份保证，应检查 `provider_usage.response_model_state`）。

---

## 6. 测试结果（本轮实跑）

```
[TEST] .venv/bin/python -m pytest -p no:cacheprovider -q
       259 passed in 3.40s
```

| 项 | 数值 |
|---|---|
| 用例总数 | **259**（阶段 A 之前 254） |
| 通过 / 失败 / 跳过 | 259 / 0 / 0 |
| 新增用例 | 5（守卫 4 + 失败关闭 2 − 合并 1） |

分布变化：`test_db_guard.py` +4；`test_batch11_fixes.py` 15 → 16。

---

## 7. 持久开发库状态

| 时点 | 迁移 | 行数 | 指纹 |
|---|---|---|---|
| 阶段 A 开始前 | 14 | 188 | `dc4372d854c37f6e0097f1c7dbed3271` |
| A1 清理后 | 14 | 185 | `c7edd52254a32c55bfaab2f1703119bf` |
| A3 写入审计行后（最终） | 14 | **187** | **`45bf552707f0bac6e249faa92ab41450`** |
| 跑完 259 测试后 | 14 | 187 | 不变（测试用临时库） |

**数据库结构无变化**：31 表 / 87 索引 / 37 触发器 / 20 枚举（与阶段 A 前一致，本轮无 DDL）。

---

## 8. 历史迁移完整性

```
[DB] schema_migrations 14 条
逐条比对文件 SHA-256：不一致 = 无 ✅
001—014 全部一致，未被修改。
```

---

## 9. 已知风险

| # | 风险 | 说明 |
|---|---|---|
| 1 | `missing` 允许交付 | 响应未回显模型时无法证明身份；下游若需强保证，必须显式检查 `response_model_state` |
| 2 | 守卫依赖 `SHOW data_directory` 权限 | 非超级用户可能读不到；测试环境是超级用户，生产不使用该守卫 |
| 3 | 守卫的"持久库名"是硬编码集合 | 若将来改库名，需同步 `FORBIDDEN_DB_NAMES` |
| 4 | `audit_log` 仍无通用写入方 | 本轮只为 A3 手工写入 2 行；应用层审计仍未实现 |
| 5 | 探针数据可删除但无删除审计 | 三张表没有 DELETE 触发器，删除动作本身未进 `audit_log`（本轮报告即为记录） |
| 6 | `provider_usage` 与 `model_calls` 仍非强制 1:1 | 历史调用无行；新调用由代码写，但数据库不强制 |
| 7 | 失败调用（mismatch）的真实花费 | 记在 `provider_usage`，但 `model_calls` 侧看不到；对账需联表 |

---

## 10. 未验证项目

| 项 | 状态 |
|---|---|
| 真实 API 在 mismatch 场景下的行为 | **NOT_VERIFIED**（仅 FakeTransport） |
| 守卫在非超级用户下的表现 | **NOT_VERIFIED** |
| Docker / 生产镜像 | **NOT_VERIFIED** |
| 历史调用的真实账单 | **UNKNOWN**（需控制台人工核对） |
| 阶段 B / 迁移 015 | **未开始** |

---

## 11. 下一阶段（B）的前置条件

1. 本报告经你审核通过；
2. 确认 `missing` 允许交付这一策略（已在 docs/13 记录风险）；
3. 确认阶段 B 只写设计、不执行迁移；
4. 阶段 B 需要你确认"编号 015 是否真的是下一个"——当前已执行到 014，
   按文件名排序下一个确实是 015，但设计时仍会核对 `schema_migrations` 的实际最大编号再定名。

---

## 补充 · 行数与指纹的时间点核对（应审计要求）

### 数字构成（`[DB]` 实测）

| 时点 | 行数 | 构成 |
|---|---|---|
| A1 清理前 | 188 | disciplines 160 + schema_migrations 14 + model_prices 6 + model_attempts 2 + model_calls 2 + model_providers 1 **+ selections 1 + research_reports 1 + scripts 1** |
| A1 清理后 | 185 | 同上，去掉最后三项 |
| A3 写入后（最终） | **187** | 185 **+ audit_log 2** |

`[DB]` 当前 Top 行数：`disciplines 160 / schema_migrations 14 / model_prices 6 / audit_log 2 /
model_attempts 2 / model_calls 2 / model_providers 1`，合计 **187**。
确认：**185 → 187 的两行就是 A3 的 audit_log 记录**，没有其他表变动。

### 两条 audit_log 记录（主键 / 时间 / 关联调用）

| id | at（本地时间） | actor | action | entity_id（对应调用） | determination |
|---|---|---|---|---|---|
| **1** | 2026-12-03 14:23:56.844352+08 | `audit-2026-12-03` | `usage_unknown_marked` | `ea0432fb-67c8-43e9-8fc6-15d5c9e8a6b0` | `UNKNOWN` |
| **2** | 2026-12-03 14:23:56.846147+08 | `audit-2026-12-03` | `usage_verified_retained` | `d928ad2b-22e9-4a69-bdbe-5c2a54cae617` | （null，属正常"保留"记录） |

两条时间相差 1.8 毫秒，是同一个脚本连续写入。

### 两个指纹对应的时间点

| 指纹 | 对应时点 | 数据库状态 |
|---|---|---|
| `c7edd52254a32c55bfaab2f1703119bf` | **A1 清理刚完成**，A3 之前 | 14 迁移 / 185 行 / audit_log 0 行 |
| `45bf552707f0bac6e249faa92ab41450` | **A3 写入后**，并已复核"跑完 259 测试仍不变" | 14 迁移 / 187 行 / audit_log 2 行 |

两个指纹的差异**只来自 audit_log 的两行**（其余表行数与结构未变；数据库结构在阶段 A 无任何 DDL）。

### 测试结果的时间与范围标注（按你的要求）

- `259 passed in 3.40s` 的执行时间：**2026-12-03 约 14:30（Asia/Shanghai）**
- 范围：仓库内全部 259 个用例（含 158 个走临时库的数据库用例），**不含任何真实 API 调用**
- 该数字**仅代表阶段 A 结束时的状态**，不与后续批次的测试结果混用
