# 09 · Phase 2 实施记录

> 本文只记录**已经真实跑过**的结果。未做的步骤明确标注"未开始"。
> 测试环境：Python 3.9.6 / macOS arm64 / PostgreSQL 16.2 / pgvector 0.6.2（pgserver）。

---

## 步骤 1 · 模型配置与 .env.example（已完成）

**产出**

| 文件 | 内容 |
|---|---|
| `config/models.yaml` | 供应商、模型、超时、重试、限流、预算、计价规则 |
| `config/holidays.yaml` | 节假日结构 + 2026 空占位（`data_complete: false`） |
| `src/unsheltered/modelconfig.py` | 严格校验的加载器（约 380 行） |
| `.env.example` | `DEEPSEEK_MODEL=deepseek-flash`；新增加密密钥与保留天数占位 |
| `requirements.txt` | PyYAML 从 dev 移到运行期（配置是 YAML） |

**这一改动连带发现的问题**：`config.py` 里硬编码了 `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` /
`deepseek_api_key`。测试 `test_no_model_name_in_business_code` 直接抓出来了。
按第 3 条要求，provider 相关字段全部移出 `Settings`，密钥存在性改由 `cli config`
从 provider 配置通用报告（不认供应商名字）。

**实测**

```
$ pytest tests/test_model_config.py -q
19 passed

$ python -m unsheltered config
模型配置： config/models.yaml
  deepseek     https://api.deepseek.com     密钥(DEEPSEEK_API_KEY)=未设置  模型=deepseek-flash
  重试上限 3 次 ｜ 超时 读 120s / 总 180s ｜ 并发 4 ｜ QPS 2.0
  预算 日 2.00 / 月 30.00，超限 block
```

**校验覆盖**（全部为启动期失败，不带病运行）：
`api_key_env` 写成密钥本体 / `base_url` 非 https / `max_attempts` > 5 /
`default_params.thinking`（决策 6 禁止全局默认）/ 未知 `unknown_outcome_on` /
月预算小于日预算 / 峰时区间倒置 / `read_s > total_s` / `max_output >= context_limit` /
节假日 `data_complete=true` 却缺 source / 日期重复 / 同一天既放假又上班。

---

## 步骤 2 · 迁移 011 + 012 与触发器（已完成）

**011_model_gateway.sql**（表 10 张 + 枚举 7 个 + 触发器 8 个 + 函数 4 个）

| 表 | 关键约束 |
|---|---|
| `model_providers` | base_url 必须 https |
| `model_prices` | 6 档唯一键；`price_version` / `source_url` NOT NULL；生效期可校验 |
| `prompt_keys` / `prompt_versions` | 正文与 sha256 不可改；同 key 仅一个 active；`params` 禁止 thinking |
| `model_calls` | 终态不可改；身份字段不可改；成功必须有费用、非成功必须无费用；未知必须带原因；`cost_basis` 只允许 `price_sheet` |
| `model_attempts` | 只追加；`attempt_no` 唯一；unknown 必须带原因 |
| `validated_outputs` | 密文三件套必须同时存在；只允许"清除密文"这一种更新；rejected 必须有 violations |
| `raw_response_access_log` | 只追加 |
| `budget_periods` / `budget_reservations` | 预留只能 held→consumed/released；禁止删除 |
| `reserve_budget` / `settle_budget` / `release_budget` / `purge_expired_raw` | 原子预留（日+月一起）；重复结算拒绝；到期清理写审计 |

**012_seed_prices.sql**：deepseek-flash 六档价格，来源官方定价页，`price_version='2026-12-official-docs'`。

**实测（全新数据库）**

```
应用 001 … 010（10 个）
应用 011_model_gateway.sql（25 ms）
应用 012_seed_prices.sql（1 ms）
完成，本次执行 12 个迁移

$ python -m unsheltered health
PG:        PostgreSQL 16.2
表数量:    31
迁移已应用: 12
```

---

## 步骤 3 · 迁移的正向/负向测试（已完成）

`tests/test_phase2_schema.py`，**37 个用例**，其中 30 个是负向。

| 组 | 关键断言 |
|---|---|
| 结构 | 10 张新表存在；价格正好 6 行且数值与官方一致 |
| 价格 | 缺 version/source 拒绝；生效期倒置拒绝；重复版本拒绝 |
| 账本 | 先落 in_flight；终态后再改拒绝；回退 in_flight 拒绝；删除拒绝；改身份字段拒绝；成功无费用拒绝；失败带费用拒绝；`outcome_unknown` 无原因拒绝；`cost_basis='actual'` 拒绝；幂等键唯一 |
| 尝试 | 更新拒绝；删除拒绝；unknown 无原因拒绝；attempt_no 重复拒绝 |
| Prompt | 改正文拒绝；删除拒绝；两个 active 拒绝；状态流转允许；`thinking` 拒绝；changelog 空拒绝；sha256 格式拒绝 |
| 校验 | 密文三件套不齐拒绝；只允许清除密文；删除拒绝；rejected 无 violations 拒绝；过期清理写审计 |
| 预算 | 预留→结算→释放全流程；超限拒绝；重复结算拒绝；**双连接并发只成一个** |
| AI 门禁 | `provenance='ai'` + `approved` 拒绝；`ai` + `ai_extracted` 允许 |

**实测**

```
$ pytest tests/test_phase2_schema.py -q
37 passed

$ pytest -q
107 passed in 2.05s        # Phase 1 原 51 + Phase 2 新增 56
```

并发现两处真实缺陷：
1. `model_attempts` 的 UPDATE 触发器把 DELETE 也拦了，报错文案与预期不符 → 拆成 `no_update` + `no_delete`。
2. `raw_response_access_log.request_id` 缺索引（Phase 1 的外键索引测试抓到）→ 补索引。

---

## 对 Phase 1 的三处改动（必须报备）

| 文件 | 改了什么 | 为什么必须改 | 回滚 |
|---|---|---|---|
| `src/unsheltered/config.py` | 删除 `DEEPSEEK_*` 默认值与 `deepseek_api_key` 字段 | 第 3 条禁止业务代码硬编码模型；不删则新测试失败 | `git checkout db6fac2 -- src/unsheltered/config.py` |
| `tests/test_config.py` | 1 行断言：`deepseek_key_set` → 断言该字段不存在 | 同上，字段已移除 | 同上 |
| `tests/test_migrations_lifecycle.py` | 迁移数从写死 `10` 改为按目录计数 | 新增 011/012 后写死数字必然失败；按目录计数更正确 | 可保留，无副作用 |

原 51 个测试**语义未被削弱**，仍是 51 个，仍全过。

---

## 未开始（等你确认继续）

- 步骤 4：Model Gateway
- 步骤 5：错误分类、重试、崩溃恢复
- 步骤 6：Usage Ledger 与预算控制（需要用 `reserve_budget`/`settle_budget`）
- 步骤 7：Prompt Registry
- 步骤 8：Response Validator
- 步骤 9：完整集成测试

## 两个需要你先给的输入

1. **2026 年法定节假日数据**：`config/holidays.yaml` 现在是空占位
   （`data_complete: false`）。在填好之前，计价按"缺数据即算峰时"的保守策略，会高估费用。
   请提供国务院办公厅当年通知，或授权我去查官方原文。
2. **原始响应加密的依赖**：pgserver 没有 `pgcrypto`（生产镜像有），
   所以加密走**应用层 AES-GCM**，需要增加 `cryptography` 依赖（步骤 6 用）。
   这不在你批准的 httpx/jsonschema 之内，需要你点头。
