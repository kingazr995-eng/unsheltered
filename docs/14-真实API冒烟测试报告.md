# 真实 API 冒烟测试报告（已执行）

> 执行时间：2026-12-03 14:00—14:05 (Asia/Shanghai)
> 结论：**ENVIRONMENT_VERIFIED（成功路径已验证）**。共发生 **2 次**真实请求，总计约 **$0.00002**。
>
> ⚠️ **安全提示**：本次使用的 Key 曾出现在聊天记录中，应视为已泄露。
> 测试过程中**没有**写入 `.env`、没有保存到任何文件、没有进入 git。
> 该 Key 应在 platform.deepseek.com 吊销并重建。

---

## 1. 两次调用的完整时间线

| # | 参数 | 结果 | 说明 |
|---|---|---|---|
| 1 | `max_tokens=16` | HTTP 200，**内容为空** → `RESPONSE_INVALID`，540ms | thinking 默认开启吃光 token |
| 2 | `max_tokens=16` + `thinking: {"type":"disabled"}` | HTTP 200，**成功**，864ms | 修正后拿到真实内容 |

第 1 次失败不是网络或认证问题，而是**模型行为**：
官方文档明确「thinking mode 默认开启，默认 effort 为 high」，16 个 token 全部用于推理，
最终 `message.content` 为空字符串。我们把这判定为 `RESPONSE_INVALID`（正确，但需要后续改进提示）。

---

## 2. 九项报告（基于第 2 次成功调用）

| # | 项目 | 结果 |
|---|---|---|
| 1 | 是否成功认证 | **是**。HTTP 200，未出现 401 |
| 2 | 实际使用的模型 ID | 请求侧确认为 `deepseek-flash`；**响应回显的 `model` 字段未被记录**（账本只存请求侧模型）→ 部分未验证 |
| 3 | HTTP 状态码 | **200** |
| 4 | 响应结构是否符合预期 | **是**：`choices[0].message.content` 非空（30 字）；`usage` 可解析 |
| 5 | 输入 / 输出 Token | 输入 **12**（缓存命中 0 / 未命中 12）；输出 **16**；总计 **28** |
| 6 | 调用耗时 | **864 ms** |
| 7 | 估算费用与价格版本 | **$0.00001140 USD**，`price_version=2026-12-official-docs`，时段 `off_peak` |
| 8 | Ledger 记录 | `request_id=d928ad2b-…`，`status=success`，`attempts=1`，见第 3 节 |
| 9 | 是否产生未预期重试 | **否**。两次调用各 1 行 attempt，`attempt_no` 均为 1 |

补充事实：`finish_reason = "length"` —— 16 token 上限把答案截断了，属于预期行为（不是错误）。

### 费用算式核对

```
12 × $0.150/M（缓存未命中输入，谷时）
+ 16 × $0.600/M（输出，谷时）
= $0.00001140
账本记录 = 0.00001140   完全一致
```

谷时判定依据：调用时刻 13:40 CST = **05:40 UTC**，不在峰时窗口（01–04 / 06–10）内。
节假日数据缺失，账本记录了假设：`holiday_data_incomplete:ignore_weekday`。

---

## 3. 账本真实记录

`[DB] SELECT … FROM model_calls ORDER BY started_at`

| request_id | status | http | hit | miss | out | total | cost | price_version | latency | error_class |
|---|---|---|---|---|---|---|---|---|---|---|
| ea0432fb | failed | ← **NULL** | 0 | 0 | 0 | 0 | ← NULL | — | 540 | RESPONSE_INVALID |
| d928ad2b | success | 200 | 0 | 12 | 16 | 28 | 0.00001140 | 2026-12-official-docs | 864 | — |

`[DB] SELECT count(*), … FROM model_attempts GROUP BY request_id`

| request_id | attempts | first | last |
|---|---|---|---|
| d928ad2b | 1 | 1 | 1 |
| ea0432fb | 1 | 1 | 1 |

**每通逻辑调用恰好 1 次物理请求**，无重试（Batch 1 本身没有重试代码）。

---

## 4. 这次实测暴露的四个问题

### 4.1 解析失败时丢失 HTTP 状态（缺陷，未修）

第 1 次调用 HTTP 明明是 200，但账本 `http_status` 是 **NULL**。
原因：`DeepSeekProvider._parse_success()` 抛 `ProviderError` 时没有带上 `http_status`。
影响：事后无法从账本区分"HTTP 层失败"与"HTTP 成功但解析失败"。

**建议修法**（Batch 2 一并做，本轮未改 Batch 1 代码）：
`_parse_success(status, …)` 抛错时统一 `http_status=status`。

### 4.2 失败调用可能已花钱，但账本看不见（设计缺口，重要）

第 1 次调用消耗了真实 token（官方已计费），但账本记 `failed` 且：
- `cost_estimated` 必须是 NULL（约束 `cost_null_when_not_success` 强制）；
- token 列全是 0（我们没写）。

**结果：约一半的真实花费在账本里不可见。** 这是一个真实的建模缺口：
"失败"不等于"没花钱"，尤其在"HTTP 200 但内容不可用"这种情况下。

**建议**（需你决策，不在本轮实施）：失败路径也记录 token（列允许），
费用单独用一列 `cost_estimated_any` 或放宽约束为"成功必须有费用，失败可有费用"。
这触及 Phase 1 已验收的约束，**必须你批准后才能改**。

### 4.3 `finish_reason=length` 不告警（可接受但应显式）

适配器把"内容非空"一律当成功，即使被截断。作为冒烟可接受，
但正式生产时应把 `finish_reason=length` 透出给调用方（当前 `ChatCompletion.finish_reason` 已有，只是没人在意）。

### 4.4 thinking 默认开启，必须显式关闭

`deepseek-flash` 默认 `thinking=enabled, effort=high`。
任何小 `max_tokens` 的场景（抽取、分类、短回答）都会得到空内容。
**Batch 2 的 Prompt Registry 必须把 thinking 作为 per-prompt 配置项**（设计文档 13 已按此写）。

---

## 5. 状态更新

| 项 | 之前 | 现在 |
|---|---|---|
| Provider Adapter 基本路径 | NOT_VERIFIED | **ENVIRONMENT_VERIFIED**（200 + 解析 + usage） |
| 认证方式（Bearer） | NOT_VERIFIED | **ENVIRONMENT_VERIFIED** |
| Token 计量 | 单元测试 | **ENVIRONMENT_VERIFIED**（12/16/28 与账本一致） |
| 费用估算 | 单元测试 | **ENVIRONMENT_VERIFIED**（算式与账本一致） |
| 谷时判定 | 单元测试 | **ENVIRONMENT_VERIFIED**（05:40 UTC 判为 off_peak） |
| 错误码 401/402/429/5xx | 假 Transport | **仍未验证**（未真实触发） |
| 缓存命中的价格档 | 单元测试 | **仍未验证**（本次 hit=0，未走命中档） |
| 供应商端幂等 | UNKNOWN | **仍 UNKNOWN** |
| Docker 部署 | NOT_VERIFIED | 仍 NOT_VERIFIED |

---

## 6. 安全与收尾

- Key 未写入任何文件（`.env` 仍不存在，`git status` 干净）；
- 报告中不含 Key、认证头；
- 两次请求的完整原始响应**未保存**（只有元数据进了账本）；
- 建议：立即吊销该 Key，重新生成后通过 `.env`（600 权限）提供。
