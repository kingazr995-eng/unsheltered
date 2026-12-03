# 持久开发库迁移执行验收（015 + 017）

> 执行时间：2026-12-03 15:45—15:50 (Asia/Shanghai)
> 授权：项目负责人批准，**仅限**在持久开发库执行 015 与 017；016 为手工回滚脚本，**未执行**。
> 执行结果：**成功**，恰好应用 2 个迁移。验收结论由项目负责人出具，本文只提供取证。

---

## 1. 备份（执行前，第一步）

```
[CMD] .venv/bin/python scripts/devdb.py backup
备份完成: /Users/zhuoma/projects/unsheltered/backups/unsheltered-20261203-154523.dump
大小: 133521 字节
SHA-256: 2e0f037a237d2d54030ab3a80bce73bce1d6dc1d2b5ceb1cd96dbd0dde896411
```

`[CMD] shasum -a 256` 复核一致。

> 注：本机没有 `pg_restore` 二进制（`pg_restore --list` 返回空），因此**未做清单级恢复演练**。
> 备份文件存在且 SHA-256 已记录；恢复动作未验证（见 §7 风险）。

---

## 2. 执行前基线

```
[CMD] .venv/bin/python scripts/devdb.py status
表      : 31  索引: 87  触发器: 37
迁移    : 14 条，最后一条 014_idempotency_scope.sql

[CMD] scripts/dbfingerprint.py
表数 31 / 行数 187 / 迁移 14
短指纹   45bf552707f0bac6e249faa92ab41450
完整指纹 45bf552707f0bac6e249faa92ab4145011183b25ffc6c6e3c88a23cf68cae6a2
```

---

## 3. migrate 原始输出（无删改）

```
$ POSTGRES_SOCKET_DIR=…/data/devdb POSTGRES_PORT=55432 POSTGRES_DB=unsheltered \
  POSTGRES_USER=postgres PYTHONPATH=src .venv/bin/python -m unsheltered migrate

迁移目标：unix socket /Users/zhuoma/projects/unsheltered/data/devdb / 库 unsheltered
  跳过 001_extensions.sql（已应用）
  跳过 002_enums.sql（已应用）
  跳过 003_core_tables.sql（已应用）
  跳过 004_personal_core.sql（已应用）
  跳过 005_research.sql（已应用）
  跳过 006_rights.sql（已应用）
  跳过 007_triggers.sql（已应用）
  跳过 008_audit_indexes.sql（已应用）
  跳过 009_vectors.sql（已应用）
  跳过 010_seed_disciplines.sql（已应用）
  跳过 011_model_gateway.sql（已应用）
  跳过 012_seed_prices.sql（已应用）
  跳过 013_provider_usage.sql（已应用）
  跳过 014_idempotency_scope.sql（已应用）
  应用 015_research_pipeline.sql（21 ms）
  应用 017_review_guard_fixes.sql（1 ms）
完成，本次执行 2 个迁移
```

**恰好 2 个迁移，无 016。**

---

## 4. 执行后取证

### 4.1 status

```
表      : 36  索引: 109  触发器: 67
迁移    : 16 条，最后一条 017_review_guard_fixes.sql
PG 版本 : 16.2     pgvector: 0.6.2
```

### 4.2 指纹

```
[CMD] POSTGRES_* … .venv/bin/python scripts/dbfingerprint.py

表数        : 36
行数合计    : 189
迁移        : 16 条
数据库      : 2 个
短指纹      : 733b3ea0073ef72f12ac1c2b15359893
完整指纹    : 733b3ea0073ef72f12ac1c2b15359893ccc40cfa65281084c1138a0f168c3c24
```

**新旧对照**：

| 项 | 执行前 | 执行后 |
|---|---|---|
| 表 | 31 | **36** |
| 视图 | 1 | **2** |
| 索引 | 87 | **109** |
| 触发器 | 37 | **67** |
| 迁移 | 14 | **16** |
| 行数 | 187 | **189** |
| 短指纹 | `45bf552707f0bac6e249faa92ab41450` | **`733b3ea0073ef72f12ac1c2b15359893`** |

### 4.3 对象核对

| 检查项 | 结果 |
|---|---|
| 迁移记录条数 / 最后一条 | 16 / `017_review_guard_fixes.sql` |
| 是否含 016 记录 | **否** |
| 迁移 checksum 与文件 SHA-256 | **16/16 一致** |
| 新表 | `documents`、`chunks`、`extraction_runs`、`extraction_run_calls`、`knowledge_evidence` 全部存在 |
| 新视图 | `v_affected_knowledge_by_source_status` 存在（与既有 `active_knowledge_units` 共 2 个） |
| `sources.status` | 存在 |
| TRUNCATE 守卫 | **20 个** |
| 函数 | `guard_knowledge_review`、`extraction_run_finalize_only`、`forbid_truncate` 均存在；`forbid_ai_auto_approval` 保留未删 |
| 审核触发器 | 新 `knowledge_units_review_guard` 存在；旧 `knowledge_units_ai_approval_guard` **已不存在** |

### 4.4 新表数据

五张新表行数：**全部 0**（未写入任何业务数据）。

---

## 5. 验收基准对照

| # | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1 | migrate 恰好 2 个迁移：015、017 | 015 + 017 | ✅ 一致 |
| 2 | 迁移记录 14 → 16，无 016 | 16 条，无 016 | ✅ 一致 |
| 3 | 表 31 → 36 | 31 → 36 | ✅ 一致 |
| 4 | 视图（预期"+2"） | **1 → 2（+1）** | ⚠️ **与预期不符，见下** |
| 5 | 索引 87 → 109 | 87 → 109 | ✅ 一致 |
| 6 | 触发器 37 → 67 | 37 → 67 | ✅ 一致 |
| 7 | 业务行数 187 不变 | **总行数 187 → 189；业务数据 173 → 173** | ⚠️ **口径需澄清，见下** |
| 8 | 指纹由 45bf5527 变为新值，如实记录 | `733b3ea0073ef72f12ac1c2b15359893` | ✅ 如实记录，未倒凑 |

### 5.1 视图数量差异说明

执行前库里**已有 1 个视图**（`active_knowledge_units`，Phase 1 创建），015 新增 1 个
（`v_affected_knowledge_by_source_status`），因此是 **1 → 2**，不是 +2。
验收基准里的"+2 视图"与库内实际情况不符——**以实测的 1 → 2 为准**。

### 5.2 行数差异说明（重要）

"187 不变"这个预期把 `schema_migrations` 自身算进了行数。实测：

| 组成 | 执行前 | 执行后 |
|---|---|---|
| `schema_migrations` | 14 | **16**（新记录了 015、017） |
| 业务数据（其余 35 张表） | 173 | **173** |
| 合计 | 187 | **189** |

逐表核对（非零表）：`disciplines 160`、`schema_migrations 16`、`model_prices 6`、
`audit_log 2`、`model_attempts 2`、`model_calls 2`、`model_providers 1`。
**除 `schema_migrations` 外没有任何一行变化**，五张新表为 0 行。

结论：**纯 DDL，未写入任何业务数据**；+2 全部是迁移记录本身（这是迁移执行的必然结果）。

---

## 6. 未执行项（与禁止项一致）

| 项 | 状态 |
|---|---|
| 016 回滚脚本 | **未执行**（不在迁移序列） |
| 数据库角色 / GRANT | 未创建 |
| 业务数据写入 | 无（五张新表 0 行） |
| 阶段 C 业务代码 | 未开始 |
| 001—015 历史迁移文件 | 未修改（checksum 全部一致） |

回归测试（临时库，非持久库）：`328 passed in 4.79s`。

---

## 7. 风险与回滚可用性

| # | 项 | 说明 |
|---|---|---|
| 1 | **回滚可用** | 五张新表均为空，满足 `maintenance/rollback/016_rollback_015.sql` 的前置条件；执行后结构可回到 014 基线 |
| 2 | 回滚后 015 记录仍在 | 迁移历史只增不改；重新应用 015 需人工处理记录（脚本不做，避免伪造历史） |
| 3 | 回滚会带回旧审核 bug | 人工无法审核 AI 卡片；仅在尚未进入真实审核流程时可用 |
| 4 | 备份未做恢复演练 | 本机无 `pg_restore`；备份文件与 SHA-256 已留存 |
| 5 | 身份隔离仍未实现 | `reviewed_by` 仍是字符串；`pg_roles` 只有 postgres 超级用户 |
| 6 | 资料出境检查未实现 | 应用层无代码，仅文档约定 |
| 7 | 原始响应加密 / 审计写入 | 未实现 |

---

## 8. 后续动作（待授权，不在本次范围）

1. 数据库四角色与 GRANT（docs/23）—— 解决"`reviewed_by` 不能证明真人"；
2. 迁移 018：locator 多形态 + `source_kind` 扩枚举（docs/21、docs/24）；
3. 阶段 C：资料登记 → 解析 → 片段 → 抽取 → 候选卡 → 人工审核（需另行批准）。
