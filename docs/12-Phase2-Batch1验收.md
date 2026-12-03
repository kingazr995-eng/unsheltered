# Phase 2 · Batch 1 验收（Model Gateway 基础调用层）

> 执行时间：2026-12-03 13:35—13:55 (Asia/Shanghai)
> 基线：116 测试通过、迁移 001—012 已在持久库执行、持久库 `127.0.0.1:55432/unsheltered`
> 本轮**未做**：自动重试、预算预留、Prompt Registry、原始响应加密存储

状态分级定义：
- **IMPLEMENTED** 代码存在且可运行
- **UNIT_TESTED** 有单元测试并通过
- **INTEGRATION_TESTED** 在真实数据库 + Fake Transport 的完整链路上通过
- **ENVIRONMENT_VERIFIED** 在目标环境（真实 API / Docker）验证过
- **NOT_VERIFIED** 未验证

---

## 0. 先报告的三处真实冲突（开发前检查发现）

| # | 冲突 | 证据 | 处理 |
|---|---|---|---|
| 1 | 任务写 `succeeded`，数据库枚举是 `success` | `[DB] pg_enum(call_status)` | 按任务第 7 条"以迁移为准"，用 `success` |
| 2 | 成功必须带费用，但本轮不含费用模块 | `[DB] cost_only_on_success CHECK (status <> 'success' OR cost_estimated IS NOT NULL)` | 不绕过约束 → 补最小费用估算（pricing.py），见第 4 节 |
| 3 | 已批准的 `httpx` 未安装 | `[CMD] pip list` 无 httpx；`requirements.lock` 仅 3 个包 | 改用标准库 `http.client`（零新增依赖，锁文件不变）；Transport 可注入，替换成本为 1 个类 |

---

## 1. 变更清单

### 新增源码（6 个文件，约 900 行）

| 文件 | 行数 | 作用 |
|---|---|---|
| `src/unsheltered/errors.py` | 139 | 统一错误分类 + `ProviderError` |
| `src/unsheltered/transport.py` | 168 | `HTTPRequest/HTTPResponse`、`StdlibTransport`、`FakeTransport`、`TransportError(sent=…)` |
| `src/unsheltered/providers/base.py` | 62 | `Usage`、`ChatCompletion`、`ChatProvider` 协议（业务只依赖这里） |
| `src/unsheltered/providers/deepseek.py` | 208 | DeepSeek 适配器：构造请求 / 解析响应 / 状态码映射 |
| `src/unsheltered/providers/factory.py` | 44 | 组合根：配置 → 适配器（业务不 import 具体厂商） |
| `src/unsheltered/pricing.py` | 196 | 6 档价格 + 峰谷判定 + 费用估算（Decimal） |
| `src/unsheltered/ledger.py` | 236 | model_calls / model_attempts 写入与读取 |
| `src/unsheltered/gateway.py` | 160 | 单次调用编排 + 状态收尾 |

### 新增测试（5 个文件，99 个用例）

| 文件 | 用例 | 对应检查点 |
|---|---|---|
| `tests/test_provider_deepseek.py` | 24 | A |
| `tests/test_errors.py` | 24 | B |
| `tests/test_pricing.py` | 16 | C |
| `tests/test_ledger.py` | 16 | C |
| `tests/test_gateway_integration.py` | 19 | D |

### 修改（1 处，需报备）

`tests/test_model_config.py::test_no_model_name_in_business_code`：边界精确化为
「`providers/` 下允许厂商名（适配器就该以厂商命名），但模型 ID 与端点域名在任何地方都不许硬编码」。
原断言会把合法的适配器文件名判为违规。

---

## 2. 检查点 A：Adapter + Transport

**代码**：`transport.py`、`providers/{base,deepseek,factory}.py`

**测试命令与真实结果**

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_provider_deepseek.py
........................                                                 [100%]
24 passed in 0.25s
```

覆盖：请求构造（URL/方法/认证头/模型来自配置/默认参数合并/覆盖优先级）、
`max_tokens` 超模型上限**本地拒绝且不发送**、空 messages 拒绝、缺 Key 报错、
文本与 finish_reason 解析、Token 三分类解析、缺 `usage`/空内容/非 JSON/缺 choices 均判 `RESPONSE_INVALID`、
7 个 HTTP 状态码分类、厂商错误消息提取但**不回显请求内容**、连接失败 vs 读超时、
异常中不含 Key 与 Bearer。

关键实现：`TransportError.sent` 区分「连接失败（请求确定未发出）」与
「已发出但没拿到响应（可能已计费）」——这是 OUTCOME_UNKNOWN 判定的唯一依据。

---

## 3. 检查点 B：错误分类

**代码**：`errors.py`

**测试结果**

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_errors.py
........................                                                 [100%]
24 passed in 0.12s
```

| 要求 | 实现 | 测试 |
|---|---|---|
| 402 不是限流 | `INSUFFICIENT_BALANCE` 独立枚举 | 显式断言 `is not RATE_LIMITED` |
| 401/402 不重试 | `NOT_RETRYABLE_ALWAYS` | `is_retryable` 为 False |
| 429 仅分类不执行 | 分类为可重试，但**无重试代码** | 断言 `len(transport.requests) == 1` |
| 5xx 同理 | 同上 | 500/503/504 各断言只发 1 次 |
| 结果未知不得伪装 | `OUTCOME_UNKNOWN`，retryable=False | 超时后状态为 outcome_unknown |
| 不允许无限重试掩盖 | 本批无重试循环 | — |

---

## 4. 检查点 C：Ledger + 状态管理（含必要的费用估算）

### 4.1 为什么包含 pricing.py（范围说明）

数据库约束要求「成功必须有费用、非成功必须无费用」。
不实现费用估算，`success` 状态**根本写不进去**；若强行写 0，等于伪造账单。
因此补了最小实现：从已入库的 6 档价格表读取，按 UTC 峰时窗口与节假日配置判定时段，
用 `Decimal` 计算并量化到 8 位小数（`numeric(14,8)`）。**费用只标记为估算，不叫账单。**

### 4.2 测试结果

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_pricing.py
................                                                         [100%]
16 passed in 1.27s

$ .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_ledger.py
................                                                         [100%]
16 passed in 1.27s
```

峰谷判定覆盖：半开区间边界（01:00 是峰、04:00 不是）、周末、法定节假日按谷时、
调休上班日按工作日、节假日数据缺失时两种策略行为不同（`conservative_peak` 忽略星期、
`assume_working_day` 用星期规则）。

状态管理覆盖：
- `in_flight → success/failed/outcome_unknown` 各一次；
- 二次收尾 → `LedgerError`（"影响 0 行"）；
- 对不存在记录收尾 → `LedgerError`；
- 终态后 UPDATE 由数据库触发器拒绝；
- `attempt` 非法状态、重复 number → 拒绝；
- 连接断开 → `LedgerError`（不是静默成功）。

---

## 5. 检查点 D：完整集成测试

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_gateway_integration.py
...................                                                      [100%]
19 passed in 1.60s
```

链路：`Gateway.call → Ledger.start_call（提交）→ Provider.chat → HTTPRequest →
FakeTransport → 状态码/异常 → 解析 → pricing.estimate → Ledger.finish_*`。

覆盖：成功路径（账本字段逐项核对、费用 0.00000694 = 7×0.006+3×0.3+5×1.2 每百万）、
谷时价（0.15）、Prompt 字段留空不伪造、7 个错误码落账、402 不被记成 429、
连接失败记 failed、读超时记 outcome_unknown、响应非法记 failed、
未预期异常记 outcome_unknown、终态不可改、**in_flight 在发送前已提交**
（用第二个连接在 `send()` 内查询，得到 `('in_flight', None)`）。

### 集成测试抓出的真实缺陷

**问题**：`Gateway` 用 `with conn.transaction()` 提交 in_flight，但如果连接上已有隐式事务
（例如构造前执行过 `PriceTable.load()` 的 SELECT），`transaction()` 会退化成 SAVEPOINT，
**in_flight 根本没有提交**，"崩溃后仍能看到记录"这条保证失效。

**修法**：`Gateway.__init__` 强制要求 `conn.autocommit is True`，否则直接拒绝构造并说明原因。
生产与测试都改为 autocommit 连接 + 显式事务。这条如果没被测出来，会在第一次进程崩溃时暴露。

---

## 6. 全量回归

```
$ .venv/bin/python -m pytest -p no:cacheprovider -q
215 passed in 2.77s
```

| 项 | 数值 |
|---|---|
| 用例总数 | **215**（原 116 + 新增 99） |
| 通过 / 失败 / 跳过 | 215 / 0 / 0 |
| 持久库指纹（测试前后） | `7eb880a2966b97cd7940d83e074616b6` 完全一致 |
| 持久库 model_calls / attempts | 0 / 0（测试未写入） |
| 持久库迁移 | 仍为 12 条，无新增 |
| 真实网络调用 | **0**（测试中 `StdlibTransport(` 出现 0 次、无 `HTTPSConnection`/`urlopen`） |

---

## 7. 状态矩阵

| 能力 | IMPLEMENTED | UNIT_TESTED | INTEGRATION_TESTED | ENVIRONMENT_VERIFIED | NOT_VERIFIED |
|---|---|---|---|---|---|
| DeepSeek Adapter（构造/解析） | ✅ | ✅ 24 | ✅ | — | **真实端点契约** |
| StdlibTransport | ✅ | — | — | — | **真实 HTTPS 连接** |
| 可注入 Transport | ✅ | ✅ | ✅ | — | — |
| 错误分类（10 类） | ✅ | ✅ 24 | ✅ | — | — |
| Usage Ledger（calls+attempts） | ✅ | ✅ 16 | ✅ 19 | — | 崩溃恢复的真实进程中断 |
| 状态管理（4 态） | ✅ | ✅ | ✅ | — | — |
| 费用估算（6 档） | ✅ | ✅ 16 | ✅ | — | 真实账单对账 |
| 自动重试 | ❌ 不在本批 | — | — | — | — |
| 预算预留 | ❌ | — | — | — | — |
| Prompt Registry | ❌ | — | — | — | 字段目前留空（未伪造） |
| 原始响应加密存储 | ❌ | — | — | — | — |
| Docker 部署 | ❌ | — | — | — | 本机无 Docker |

**"ENVIRONMENT_VERIFIED" 全为空是事实，不是遗漏**：本轮按任务要求禁止真实联网请求，
所以真实 API 契约、真实账单、真实 HTTPS 均未验证。

---

## 8. 偏差与风险

| # | 项 | 说明 |
|---|---|---|
| 1 | 未使用 `httpx` | 改用标准库 `http.client`：零新增依赖、锁文件不变。替换只需重写 `StdlibTransport` 一个类 |
| 2 | 增加了 `pricing.py` | 不在任务清单，但数据库约束要求成功必须带费用；不实现就只能伪造 0 或绕过约束，两者都不可接受 |
| 3 | 状态名 `success` 而非 `succeeded` | 以数据库枚举为准 |
| 4 | `Gateway` 要求 autocommit 连接 | 真实缺陷的修法，调用方需注意 |
| 5 | 节假日数据仍是空占位 | 默认 `conservative_peak`：峰时窗口内不区分星期 → 费用**偏高**，不会偏低 |
| 6 | 403 归为 `AUTHENTICATION_FAILED` | 官方文档未列 403，按语义归入认证失败 |
| 7 | attempt 的 `id` 未回传给调用方 | 表里有，但 CallResult 未暴露；Batch 2 可补 |
| 8 | 无幂等实现 | `idempotency_key` 字段已写，去重逻辑未实现（不在本批） |

---

## 9. 下一步（Batch 2）建议入口

1. **真实 API 冒烟**（需要你提供 Key 且明确授权）：`max_tokens=16` 一次，验证契约与 `usage` 字段，
   花费应 < $0.00001；
2. 自动重试（仅 `RETRYABLE` 集合，上限 3 次，429 尊重 `Retry-After`）；
3. 幂等（`idempotency_key` 去重，命中直接返回历史结果）；
4. 崩溃恢复巡检（把超时的 `in_flight` 标为 `outcome_unknown`，绝不标成 success/failed）；
5. 预算预留（`reserve_budget`/`settle_budget` 已就绪，接口可直接接）。
