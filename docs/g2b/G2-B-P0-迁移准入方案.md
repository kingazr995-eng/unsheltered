# G2-B-P0 迁移准入方案（023 → 020）

> 性质：**准入准备，不执行迁移**。持久库执行需 ChatGPT 单独授权。
> 基线：`53e80a0`（G2-B-0）；持久库 17 migrations / 36 tables / 190 rows；
> 指纹 `58998eb0aae9fe80e3760126e86f4fcc…747b`。
> 迁移文件与回滚工件本轮**未修改**。

---

## 1. 迁移文件与依赖

| 顺序 | 文件 | 行数 | 主要依赖 |
|---|---|---|---|
| 1 | `migrations/023_task_model.sql` | 78 | 001（task 表基础）、011（model_calls）、015（extraction_runs/prompt_versions）、budget_reservations |
| 2 | `migrations/020_source_structure.sql` | 159 | 003（sources）、015（documents/chunks）、007（forbid_hard_delete）、**023（task_runs）**、018（被替换的约束） |

`migrations/APPLY_ORDER` 显式规定 `…018 → 023 → 020`。
**顺序理由**：020 的 `parsing_runs.task_id` 外键引用 `task_runs(id)`；若不先执行 023，020 必然失败。

## 2. Schema 变化

### 2.1 023（任务与模型任务表）

- 新增 `task_runs`（状态机/幂等键/attempt/heartbeat/cost）；
- 新增 `task_profiles`（task→provider/model/params/budget），含 active 部分唯一索引；
- `model_calls` 增加 `task_id`、`budget_reservation_id` + 索引；
- `extraction_runs` 增加 `task_id` + 索引；
- 新增 `task_profiles_touch` 触发器。

### 2.2 020（资料/原始文件/解析运行/结构/复核）

- `sources` 增加 `published_at`、`collected_at`；
- 新增 4 表：`source_external_ids`、`source_files`、`parsing_runs`、`review_items`；
- `documents`：增加 `source_file_id`、`parsing_run_id`；替换 parser/status CHECK；
  删除 018 的 `documents_file_sha256_unique`、015 的 `documents_version_unique` 与 `documents_one_current_idx`；
  增加复合外键 `(source_file_id,file_sha256)→source_files(id,sha256)`、per-source_file current 部分唯一索引、
  per-source_file version 唯一、`parsing_run_id` 唯一、`file_sha256` current 唯一、归属索引；
- `chunks`：增加 `obj_type`、`level`、`ranges`、`structure_status`、`table_data` + 索引；
- 新增 4 个 Raw/复核删除守卫触发器。

## 3. 预期影响（对照当前基线）

| 指标 | 迁移前 | 023 后 | 020 后 |
|---|---|---|---|
| `schema_migrations` | 17 | 18 | 19 |
| 表数量 | 36 | 38（+2） | 42（+6） |
| 总行数 | 190 | 190（不增行） | 190（不增行） |
| documents/chunks | 0/0 | 0/0 | 0/0（列变化，无数据） |
| 新表 | 0 | 2 | 6 |
| 指纹 | `58998eb0…` | 变化（记录） | 变化（记录） |

**不变量**：已有 190 行不删除、不重写；`documents` 为空，因此约束替换无数据风险；020 预检要求 documents 为空（当前满足）。

## 4. 执行前备份

1. 停止所有写入（无 worker/API；单用户）；
2. 记录基线：指纹、migrations、tables、rows、关键约束/索引清单；
3. `pg_dump "$DSN" -Fc -f backups/pre-g2b-<UTC>.dump`，生成 `.sha256`；
4. `pg_restore --list <dump>` 可读校验；
5. 备份 `inbox/`（当前 1 文件）、`managed_storage/`（当前空）、`env/evidence/`、`config/`（不含密钥）；
6. 在临时集群做**恢复演练**：`pg_restore` 到临时库，比对 migrations/tables/rows 与指纹；
7. 演练通过后，才允许申请持久库执行。

## 5. 执行步骤与指纹检查点

| 步骤 | 操作 | 验证 | 记录 |
|---|---|---|---|
| P0 | 备份 + 恢复演练 | 临时库计数/指纹与基线一致 | 备份路径+SHA |
| 1 | 执行 023 | migrations=18；`task_runs/task_profiles` 存在；model_calls/extraction_runs 新列 | 023 后指纹 |
| 2 | G2-A 前置自检 | 023 新表可插入/回滚？仅结构检查，不写业务数据 | 结构清单 |
| 3 | 执行 020 | migrations=19；表=42；复合 FK/current/version 索引存在；旧约束已替换 | 020 后指纹 |
| 4 | 结构验收 | 逐项 SQL 断言；`documents` 0 行；无失败迁移 | 验收记录 |
| 5 | P1 端到端验收 | G2-A ingest→parse→review→search→brief | 验收证据 |

**注意**：P1 验收会写入业务数据（sources/source_files/documents/chunks 等），指纹会再次变化；该变化属预期，需与迁移变化分开记录。

## 6. 失败处理与回滚

- 迁移执行器每个文件一个事务；失败即回滚该文件，不留半截；
- 023 失败：无 schema 变化，修复后重试；若已部分执行（不应发生），以备份恢复为准；
- 020 失败：023 已登记，**不要手工删除 schema_migrations**；可修复后重试 020，或恢复备份（推荐）；
- 回滚：先 `020_rollback_source_structure.sql`（预检失败会中止），再 `023_rollback_task_model.sql`；
  回滚后与备份比对；若数据不兼容，回滚中止 → 用备份恢复，不强行继续；
- 所有回滚脚本手工执行，不修改迁移历史。

## 7. 授权拆分

- **023 可先单独批准**：变更仅任务/模型关联，低风险；
- **020 在 023 成功、结构验证通过后单独批准**；
- 两次执行分别记录指纹、分别提交报告；不得合并授权。

## 8. 本轮声明

本文件只准备方案；**未执行 023/020、未修改持久库、未修改迁移/回滚文件**。
执行需 ChatGPT 单独授权。
