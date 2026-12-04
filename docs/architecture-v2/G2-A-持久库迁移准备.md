# G2-A 持久库迁移准备（023 → 020）

> 性质：**准备报告，未执行**。持久库迁移需 ChatGPT 单独授权。
> 执行基线：17 migrations / 36 tables / 190 rows；指纹 `58998eb0…747b`。
> 本报告基于临时集群（pgserver）验证与代码/迁移静态核对。

---

## 1. 迁移文件与顺序

| 顺序 | 文件 | SHA-256 |
|---|---|---|
| 1 | `migrations/023_task_model.sql` | `2492608de81c2024a23f3ffcf3310ec8c7b3f176409b102fb854e04f1f1d87a0` |
| 2 | `migrations/020_source_structure.sql` | `f3d18fc362bdc08405f07a16668cb7a69596806070e7a00eddbd5c3383248708` |

- `migrations/APPLY_ORDER`：`…018 → 023 → 020`（020 的 `parsing_runs.task_id` 依赖 023）；
- 回滚工件：
  - `maintenance/rollback/020_rollback_source_structure.sql`（`359d7286…`）
  - `maintenance/rollback/023_rollback_task_model.sql`（`2087d489…`）
- 回滚顺序：**020 → 023**。

## 2. 迁移前备份

1. 新建数据库 dump：`pg_dump`（custom 格式）到 `backups/`，生成 `.sha256`；
2. 备份 `inbox/`（当前 1 个文件）与 `managed_storage/`（当前空）；
3. 备份配置（`.env` 仅记录存在性，不入库）与关键证据目录 `env/evidence/`；
4. 记录迁移前指纹与计数（本报告 §3）；
5. 校验 dump：`pg_restore --list <dump>` 可读、sha256 匹配。

## 3. 迁移前基线（实测）

| 项 | 值 |
|---|---|
| migrations | 17 |
| tables | 36 |
| rows | 190 |
| documents / chunks | 0 / 0 |
| 新表 | 0（source_files/parsing_runs/review_items/task_runs/task_profiles 均不存在） |
| 指纹 | `58998eb0aae9fe80e3760126e86f4fcc`（完整 `…747b`） |
| managed_storage | 0 文件 |
| inbox | 1 文件 |

## 4. 执行步骤（授权后）

1. **授权 023**（若分别授权）：仅应用 023（临时目录 + APPLY_ORDER 子集，或人工执行后登记 checksum）；
2. 验证 023：
   - `schema_migrations` 含 `023_task_model.sql`；
   - `task_runs`、`task_profiles` 存在；`model_calls.task_id`、`budget_reservation_id`、`extraction_runs.task_id` 存在；
   - 记新指纹；
3. **授权 020**：应用 020（或与 023 同一 `migrate` 运行，顺序由 APPLY_ORDER 保证）；
4. 验证 020：
   - `schema_migrations` 19 条；
   - 新表 6 个（含 023 的 2 个）→ 表总数 42；
   - `documents_source_file_hash_fkey`、`documents_one_current_per_file_idx`、`documents_file_sha256_current_uidx`（派生哈希守卫，非 source 级 current）、`documents_version_per_file_unique` 存在；
   - 018 的 `documents_file_sha256_unique`、015 的 `documents_version_unique`/`documents_one_current_idx` 已替换；
   - `documents` 仍 0 行；`chunks` 新列存在；
5. 记迁移后指纹（预期变化，记录在案）。

## 5. 回滚步骤（如需）

1. 先确认无 020 新数据或已备份；
2. 执行 020 回滚：预检（重复哈希/多 current/解析器标识/needs_review）失败会中止，不产生部分状态；
3. 执行 023 回滚；
4. 恢复 dump（若需要回退数据）。

## 6. 迁移后 P1 端到端验收（命令）

```bash
cd ~/projects/unsheltered
export POSTGRES_SOCKET_DIR="$PWD/data/devdb" POSTGRES_DB=unsheltered \
       POSTGRES_PORT=55432 POSTGRES_USER=postgres
PYTHONPATH=src .venv/bin/python -m unsheltered ingest tests/fixtures/p1/P1.pdf \
  --kind paper --title "情境教学在国际中文词汇教学中的应用研究" \
  --doi 10.5281/zenodo.14167264 --storage managed_storage
# 取输出 source_file_id
PYTHONPATH=src .venv/bin/python -m unsheltered parse --source-file <source_file_id>
# 取 document_id
PYTHONPATH=src .venv/bin/python -m unsheltered review list --document <document_id>
PYTHONPATH=src .venv/bin/python -m unsheltered search --query "情境教学" --limit 5
PYTHONPATH=src .venv/bin/python -m unsheltered brief --query "情境教学" \
  --out artifacts/g2a/p1-brief.md
```

验收判定：chunks ranges 全量回切、review 可决策、检索命中可回切、Brief ≥3 条引用校验通过。

## 7. 风险与限制

1. 020 预检要求 `documents` 为空（当前满足）；若已有数据需先回填 `source_file_id`；
2. 回滚恢复旧约束依赖数据兼容（重复哈希/多 current 会中止）；
3. `migrate` CLI 目前一次应用所有待执行迁移；分别授权需临时目录或人工分步；
4. 本轮**未**在持久库执行任何 DDL/DML；指纹未变。
