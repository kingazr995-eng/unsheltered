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

> **更正（2026-12-03 16:28）**：`pg_restore` 并非缺失——它由 pgserver 自带在
> `.venv/.../pgserver/pginstall/bin/pg_restore`，只是不在 PATH。恢复演练已于 C1-P1 完成，
> 见 `docs/27-回滚恢复操作规程.md` §6。
> 备份文件与 SHA-256 已记录；迁移后已另存 `unsheltered-20261203-162832.dump`。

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

### 3.1 关于"分步执行"的说明（执行器能力核实）

按指令要求先核实执行器是否支持分步：

| 检查 | 结果 |
|---|---|
| `python -m unsheltered migrate --help` | **无任何参数**（只有 `-h`） |
| `cli.py` 子命令 | 仅 `migrate / status / config / health`，无 `--up-to`、`--only` |
| `migrations.apply_all()` | 遍历全部未应用文件，**一次性应用**，无截止点参数 |
| 单文件事务 | ✅ 每个迁移 `with conn.transaction():` 执行 SQL **并**插入 `schema_migrations` 记录（同事务，原子） |

**采用的方案**：**015+017 由一次 `migrate` 完成**（不是手工 psql 执行 017）。
原因：执行器无单迁移模式；用 psql 手工执行 017 会绕过 checksum 登记。
每个迁移文件各自独立事务，015 与 017 都有原子性测试背书（`tests/test_migration_015.py`、
`tests/test_migration_017.py`、`tests/test_migrations_lifecycle.py`）。
**未**使用任何绕过执行器的手工 DDL 方式。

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

### 4.4 约束有效性验证（按批准的操作口径）

分两层：**结构核验用纯只读查询；行为验证必须包在显式事务里并 ROLLBACK**（不在持久库留行）。

**① 结构核验（只读，不写探针）**

| 检查 | 结果 |
|---|---|
| `knowledge_units_review_guard` | 存在 |
| `chunks_immutable` / `chunks_no_delete` | 存在 |
| `documents_no_truncate` / `selections_no_truncate` / `scripts_no_truncate` | 存在（20 个 TRUNCATE 守卫之一） |
| `guard_knowledge_review` 函数体含 `ai_extracted` 规则 | 是 |
| `forbid_truncate` 函数体含"禁止 TRUNCATE"文案 | 是 |
| `extraction_run_finalize_only` 函数体含"一次性推进到终态" | 是 |

**② 行为验证（显式事务 + ROLLBACK）**

| # | 探针 | 预期 | 实际 |
|---|---|---|---|
| 1 | `provenance='ai' + review_state='draft'` 插入 | 拒绝 | ✅ "AI 生成的知识必须以 ai_extracted 状态创建，不能以 draft 状态出生" |
| 2 | `provenance='ai' + review_state='approved'` 插入 | 拒绝 | ✅ "…不能以 approved 状态出生" |
| 3 | `UPDATE chunks SET body=…` | 拒绝 | ✅ "禁止修改 chunks：这是追加型表（append-only）" |
| 4 | `TRUNCATE documents CASCADE` | 拒绝 | ✅ "禁止 TRUNCATE 表 documents：该表是历史证据链的一部分，只能逐行处理" |
| 5 | `TRUNCATE selections CASCADE` | 拒绝 | ✅ "禁止 TRUNCATE 表 selections：…" |
| 6 | 人工审核 `ai_extracted → reviewed → approved` | 成功 | ✅ 未报错（正常链路可用） |

**③ 事后核对（重要：序列留痕）**

| 项 | 结果 |
|---|---|
| 36 张表行数 | **全部一致**，总行数仍 **189** |
| 序列 `audit_log_id_seq` | **2 → 4（推进 2）** |
| 其余 4 个序列 | 未推进 |

原因：探针 6（正常审核链路）在事务内触发了 `knowledge_units_state_log`，
该触发器向 `audit_log` 插了两行（reviewed、approved 各一次）——写入被 ROLLBACK 撤销，
但**序列已推进**。

> **留痕声明**：`audit_log` 的下一个 id 将是 5，id 3、4 不存在。这是回滚探针造成的序列空洞，
> **不是数据丢失**。后续审计看到 id 跳号时请以此为准。

### 4.5 新表数据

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

> 回滚与恢复的**操作规程**见 `docs/27-回滚恢复操作规程.md`（判定矩阵、对象校验、备份恢复、重放步骤）。

| # | 项 | 说明 |
|---|---|---|
| 1 | **回滚可用** | 五张新表均为空，满足 `maintenance/rollback/016_rollback_015.sql` 的前置条件；执行后结构可回到 014 基线 |
| 2 | 回滚后 015 记录仍在 | 迁移历史只增不改；重新应用 015 需人工处理记录（脚本不做，避免伪造历史） |
| 3 | 回滚会带回旧审核 bug | 人工无法审核 AI 卡片；仅在尚未进入真实审核流程时可用 |
| 4 | 备份恢复演练 | **已补做**（C1-P1）：两份备份均成功还原到临时集群，见 docs/27 §6 |
| 5 | 身份隔离仍未实现 | `reviewed_by` 仍是字符串；`pg_roles` 只有 postgres 超级用户 |
| 6 | 资料出境检查未实现 | 应用层无代码，仅文档约定 |
| 7 | 原始响应加密 / 审计写入 | 未实现 |
| 8 | `audit_log_id_seq` 已推进到 4（id 3、4 为回滚探针） | 序列空洞，非数据丢失 |

---

## 8. 后续动作（待授权，不在本次范围）

1. 数据库四角色与 GRANT（docs/23）—— 解决"`reviewed_by` 不能证明真人"；
2. 迁移 018：locator 多形态 + `source_kind` 扩枚举（docs/21、docs/24）；
3. 阶段 C：资料登记 → 解析 → 片段 → 抽取 → 候选卡 → 人工审核（需另行批准）。
