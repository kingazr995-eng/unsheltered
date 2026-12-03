# Phase 2 · Batch 1.1 验收（缺陷修复）

> 执行时间：2026-12-03 14:10—14:25 (Asia/Shanghai)
> 范围：Batch 1 冒烟暴露的五个问题，**不含任何 Batch 2 功能**。
> 结果：**通过**。230 个测试全过（原 215 + 新增 15），持久库已应用迁移 013。
>
> 文件编号说明：本文件按你指定的 `docs/14-…` 命名，与已有的
> `docs/14-真实API冒烟测试报告.md` 同号并存（未擅自重命名已有文件）。

---

## 1. 设计变更

### 1.1 核心：把「业务结果」和「供应商结果」拆成两张表

Batch 1 的建模假设是「失败 = 没花钱」，真实冒烟打破了它：
HTTP 200 但内容为空的调用，供应商确实消耗了 token 并计费，但
`model_calls.cost_null_when_not_success` 禁止在失败行上记费用。

**修法：不动 Phase 1 约束，新增并行的 `provider_usage` 表。**

| 表 | 回答的问题 | 状态取值 |
|---|---|---|
| `model_calls` | 这次**业务调用**成不成功？ | `success` / `failed` / `outcome_unknown` |
| `provider_usage` | 供应商那一侧**实际发生了什么**、花了多少？ | `provider_response` / `provider_no_usage` / `http_error` / `no_response` |

两张表通过 `(request_id, attempt_no)` 关联，一次物理请求最多一行。
「业务失败但花了钱」现在是**可查的**，而且不需要放宽任何旧约束。

### 1.2 其余四项

| # | 问题 | 修法 |
|---|---|---|
| 1 | 解析失败丢失 HTTP 状态 | `_parse_success` 抛错时统一带 `http_status` |
| 3 | 截断不告警 | 记录 `finish_reason`；`finish_reason='length'` → `truncated=true` + `log.warning` + `CallResult.warnings` |
| 4 | 响应模型未记录 | 分别记录 `request_model` 与 `response_model`，状态三态：`matched` / `mismatch` / `missing`（缺失不填） |
| 5 | thinking 未记录 | 记录下发时实际生效的 `thinking` 配置到 `thinking_effective`（jsonb） |

---

## 2. 迁移内容（013，前向新增）

`migrations/013_provider_usage.sql`（103 行）：

| 项 | 内容 |
|---|---|
| 新表 | `provider_usage`（20 列） |
| 索引 | `provider_usage_cost_idx`（`created_at DESC WHERE cost_estimated IS NOT NULL`）；`request_id` 由 `UNIQUE(request_id, attempt_no)` 前缀覆盖 |
| 触发器 | `provider_usage_no_update` / `provider_usage_no_delete`（复用 007 的 `forbid_update` / `forbid_hard_delete`） |
| 约束 | 15 个 CHECK，其中 3 个是核心 |

核心约束：

```sql
-- ① 只有拿到可验证 usage 才允许有 token 与费用；否则一律 NULL
CONSTRAINT usage_complete_iff_provider_response CHECK (
    (usage_source = 'provider_response')
    = (input_cache_hit_tokens IS NOT NULL AND ... AND cost_estimated IS NOT NULL))

-- ② 截断状态必须与 finish_reason 自洽
CONSTRAINT truncated_iff_length CHECK (truncated = (finish_reason = 'length'))

-- ③ 模型身份三态必须与字段自洽（不可能出现 "matched 但两个值不同"）
CONSTRAINT model_state_consistent CHECK (
    (response_model_state = 'missing'  AND response_model IS NULL)
 OR (response_model_state = 'matched'  AND response_model = request_model)
 OR (response_model_state = 'mismatch' AND response_model <> request_model))
```

**未修改任何历史迁移文件**（001—012 逐字节未动，见第 6 节验证）。

---

## 3. 数据结构变化（持久库实测）

| 项 | 应用前 | 应用后 |
|---|---|---|
| BASE TABLE | 30 | **31** |
| 索引 | 83 | **86** |
| 触发器 | 35 | **37** |
| 迁移 | 12 | **13** |
| `provider_usage` 列数 | — | **20** |
| `provider_usage` CHECK | — | **15** |

---

## 4. 代码变更清单

| 文件 | 变更 | 说明 |
|---|---|---|
| `migrations/013_provider_usage.sql` | **新增** | 见第 2 节 |
| `src/unsheltered/errors.py` | 改 | `ProviderError` 增加 `usage_snapshot`（失败时也带走供应商观察） |
| `src/unsheltered/providers/base.py` | 改 | `ChatCompletion.usage` 变为 `Optional`；新增 `response_model` / `truncated` / `thinking_effective` |
| `src/unsheltered/providers/deepseek.py` | 改 | 先解析 usage 再判内容；解析错误带 `http_status`；记录模型与 thinking；截断标记 |
| `src/unsheltered/ledger.py` | 改 | 新增 `record_provider_usage()` / `fetch_provider_usage()` |
| `src/unsheltered/gateway.py` | 改 | 三条路径（成功/失败/未知）都写 `provider_usage`；告警（日志 + `CallResult.warnings`） |
| `tests/test_batch11_fixes.py` | **新增** | 15 个回归用例 |
| `tests/test_config.py` | 改（1 处） | 见第 7 节测试隔离缺陷 |

---

## 5. 测试结果

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q
230 passed in 2.81s
```

| 项 | 数值 |
|---|---|
| 用例总数 | **230**（原 215 + 新增 15） |
| 通过 / 失败 / 跳过 | 230 / 0 / 0 |

审批要求的十条，逐条对应：

| # | 要求 | 对应用例 | 结果 |
|---|---|---|---|
| 1 | 200 + 空 content + usage 有效 | `test_empty_content_with_valid_usage_records_provider_spend` | ✅ |
| 2 | 200 + RESPONSE_INVALID + 供应商费用有记录 | 同上（断言 `provider_usage.cost = 0.00002280`） | ✅ |
| 3 | 200 + finish_reason=length | `test_truncated_response_is_flagged` | ✅ |
| 4 | HTTP 状态保留 | `test_empty_content_...` 断言 `model_calls.http_status = 200` | ✅ |
| 5 | 响应模型 ID 不一致 | `test_response_model_mismatch_is_flagged` | ✅ |
| 6 | 响应模型 ID 缺失 | `test_missing_response_model_is_marked_unverified` | ✅ |
| 7 | usage 缺失不伪造 | `test_missing_usage_is_not_fabricated`（断言 5 个列为 NULL） | ✅ |
| 8 | 业务失败与供应商成本独立 | `test_business_failure_and_provider_cost_are_independent` | ✅ |
| 9 | Phase 1 约束继续生效 | `test_phase1_constraints_still_hold`（失败行带费用 → 被拒） | ✅ |
| 10 | 历史迁移未被修改 | `test_historical_migrations_are_unchanged`（SHA-256 逐个比对） | ✅ |

额外覆盖：`provider_usage` 追加型（UPDATE 被拒）、`no_response` / `http_error` 分支、
thinking 配置落库、`matched` 时不产生告警。

---

## 6. 历史迁移完整性验证（持久库实测）

```
[DB] SELECT version, checksum FROM schema_migrations  → 13 行
逐个比对文件 SHA-256：
  迁移总数: 13
  历史迁移被修改的: 无 ✅
  001—012 完整性: 全部一致 ✅
```

方法：把 `schema_migrations.checksum`（执行时记录的哈希）与文件当前 SHA-256 逐条比较。
**任何对历史迁移的修改都会在这里失败**（执行器本身也会在下次启动时拒绝）。

---

## 7. 测试中发现的测试隔离缺陷（已修）

新测试文件 `test_batch11_fixes.py` 按字母序排在 `test_config.py` 之前，
它使用的数据库 fixture 会把 `POSTGRES_SOCKET_DIR` 留在环境变量里。
于是 `test_config` 的「TCP 模式缺变量」用例走到了 socket 分支（socket 模式不要求 HOST/PASSWORD），
断言失败。

**修法**：让该用例显式 `delenv("POSTGRES_SOCKET_DIR")`，声明自己测的是 TCP 模式。
不是改产品代码，是修测试对环境的隐式依赖（这类缺陷只在换执行顺序时暴露）。

---

## 8. 持久数据库指纹

| 时点 | 迁移 | 表行数合计 | 指纹 |
|---|---|---|---|
| 应用 013 之前 | 12 | 186 | `558e748c82468a74a9d71f152ba191ab` |
| 应用 013 之后 | 13 | **187** | `32e3d2953ed0ddccbcb394e4f418d261` |
| 跑完全部 230 测试之后 | 13 | 187 | `32e3d2953ed0ddccbcb394e4f418d261` |

- 表行数 +1 是 `schema_migrations` 自身新增一行；业务数据未变。
- 测试前后指纹一致 → **测试仍然只用临时库，未污染持久库**。

---

## 9. 未解决的风险

| # | 风险 | 状态 |
|---|---|---|
| 1 | `provider_usage.cost_estimated` 是**估算**，不是账单；失败调用的真实扣费未与之对账 | 已知，不承诺 |
| 2 | 响应模型不一致时只**告警**（不判失败）；若有恶意中间层替换模型，业务侧仍会拿到内容 | 已知，需你决定是否升级为失败 |
| 3 | `thinking_effective` 记录的是**我们下发的值**，不是供应商确认生效的值（响应无回显） | 已知 |
| 4 | 真实 API 上「响应 model 字段缺失」的情形未触发过；当前分支只在假数据上验证 | NOT_VERIFIED |
| 5 | 4xx 响应若带 usage（少见），当前按 `http_error` 记录、不解析 usage | 已知取舍 |
| 6 | 仍未实现重试/幂等/预算/加密（Batch 2 范围） | 按计划 |
| 7 | `docs/14` 有两个同号文件（冒烟报告 + 本验收） | 待你决定是否重编号 |
| 8 | Docker 部署仍未验证 | NOT_VERIFIED |

---

## 10. 本轮未做的事

- 未写任何 Batch 2 代码（无 `retry.py` / `idempotency.py` / `sweeper.py`）；
- 未放宽 `cost_null_when_not_success` 或任何 Phase 1 约束；
- 未修改 001—012 任何字节；
- 未安装 `cryptography`；
- 未发起新的真实 API 调用（上次冒烟的 2 次仍是全部真实调用）。

---

## 11. Batch 2 启动条件（已按你的七项决定更新）

| # | 你的决定 | 对设计文档的影响 |
|---|---|---|
| 1 | 500 不自动重试 | 与 docs/13 §3.1 一致，无需改 |
| 2 | `call_id` / `attempt_id` 系统生成 | 需要补：现有 `request_id` 由 Gateway 生成，`attempt_id` 是 `model_attempts.id`（bigserial）→ 设计需明确「两个 ID 都返回给调用方」 |
| 3 | 幂等键由上层提供 | 与 docs/13 §2.1 一致（不自动生成） |
| 4 | unknown 用预算上限预留、不计实际费用 | **与 docs/13 §6.4 方案 A 不同**：改为「占用预留但 `spent` 不计入」，需要改设计稿第 6 节 |
| 5 | 巡检只报告不自动修复 | **与 docs/13 §5 不同**：巡检改为只输出报告，不 UPDATE |
| 6 | 预算必须并发安全 | 与已有 `reserve_budget` 一致，需补 Gateway 路径上的并发测试 |
| 7 | 不宣称 exactly-once | 与 docs/13 §0 一致 |

> 第 4、5 条与设计稿有实质差异，我按你的决定执行，并在开始 Batch 2 时先更新 docs/13 再写代码。
