# 阶段 B · 迁移 015 实施报告

> 执行时间：2026-12-03 14:40—15:00 (Asia/Shanghai)
> 授权范围：创建 015 迁移、写测试、**只在临时库执行**、跑回归、出报告。
> 禁止项全部遵守：**未在持久库执行迁移、未改历史迁移、未改业务代码、未创建真实业务数据、未进入阶段 C**。
>
> 结论：**015 可在临时库原子执行；302 测试全过；持久库仍是 14 迁移 / 187 行 / `45bf5527…`。**
>
> **v1.1 修订（2026-12-03，响应代码复核 M1/M2/L1/L2/L3）**：见第 12 节。
> 015 当前 checksum 为 `621a9bbe…`（修订前 `e98b0790…`）；因 015 从未在持久库执行，修订不产生漂移。

---

## 1. 文件清单

### 新增（5）

| 文件 | 说明 |
|---|---|
| `migrations/015_research_pipeline.sql` | 迁移本体（结构 §1—§7 + 触发器 §8—§12）；v1.1 含 M1/L1 修正 |
| `rollbacks/015_rollback.sql` | **真实回滚工件**（不在 migrations/，不会被自动执行） |
| `scripts/fingerprint.py` | 指纹算法固化（可独立复算 `45bf5527…`） |
| `tests/test_migration_015.py` | 39 个用例（结构 / 审核 / 不可变 / 来源 / 迁移完整性 / M1 / L1） |
| `tests/test_rollback_015.py` | 4 个用例（回滚工件可执行、可重应用、旧 bug 复现） |

### 修改（2）

| 文件 | 改动 | 原因 |
|---|---|---|
| `tests/test_phase2_schema.py` | 1 行断言：旧文案 → `"AI 生成的知识"` | 015 替换了审核触发器，错误文案改变；**行为变化已在审批范围内** |
| `docs/19-PhaseB-迁移015设计.md` | §7.12 对象统计改为实测值 | 设计估算是显式对象计数，实测含隐式索引/匿名 CHECK，需以实测为准 |

**未修改**：`src/` 下任何业务代码、001—014 任何迁移文件。

---

## 2. 迁移 SQL

文件：`migrations/015_research_pipeline.sql`，按审批拆成两轮评审的两段：

**第一轮 · 数据库结构（§1—§7）**

| 节 | 内容 |
|---|---|
| §1 | `ALTER TABLE sources ADD COLUMN status`（active/withdrawn/archived）+ 部分索引 |
| §2 | `documents`：版本 + `is_current` 部分唯一索引 + 解析状态 CHECK |
| §3 | `chunks`：章节树（自引用）+ 页码 + 字符区间 + locator 正则 + `checksum` |
| §4 | `extraction_runs`：批次状态 + 计数 + 终态耦合 CHECK |
| §5 | `extraction_run_calls`：run 1:N call，`call_order` 唯一、`model_call` 唯一 |
| §6 | `knowledge_evidence`：unit ↔ chunk，stance + locator + quote≤200 |
| §7 | 视图 `v_affected_knowledge_by_source_status` |

**第二轮 · 触发器与权限语义（§8—§12）**

| 节 | 内容 |
|---|---|
| §8 | 替换审核守卫：`guard_knowledge_review()`（白名单转换 + 签名保护） |
| §9 | `chunks` 不可变 + 不可删 |
| §10 | documents / runs / run_calls / evidence 禁止物理删除；run_calls 与 evidence 不可改 |
| §11 | `extraction_runs` 只允许 `running → 终态` 一次 |
| §12 | `documents` 时间戳维护 |

> **权限隔离不在本迁移内**：§8 的白名单只能拦"状态转换不合法"，无法拦"AI 冒充人写签名"。
> 角色与 GRANT 属于阶段 C（见第 9 节）。

---

## 3. 数据库结构差异（临时库实测，014 → 015）

| 对象 | 014 后 | 015 后 | 增量 |
|---|---|---|---|
| 表 | 31 | **36** | +5 |
| 视图 | 1 | **2** | +1 |
| 索引 | 87 | **109** | +22 |
| 触发器 | 37 | **47** | **净 +10**（新增 11，替换移除 1） |
| 外键 | 27 | **37** | +10 |
| CHECK | 116 | **159** | +43 |
| UNIQUE | 21 | **26** | +5 |
| 枚举 | 20 | 20 | 0 |

> 与设计估算的差异（外键 12→10、触发器 11→净10、CHECK 27→43、索引 12→22）已回写 docs/19 §7.12：
> 估算只数了显式对象，实测包含列级匿名 CHECK 与外键/唯一带来的隐式索引。

---

## 4. 正向测试结果

| # | 用例 | 断言 |
|---|---|---|
| 1 | `test_five_tables_and_view_exist` | 5 表 + 1 视图存在 |
| 2 | `test_sources_has_status_column` | 列存在；非法值被 CHECK 拒绝 |
| 3 | `test_documents_one_current_per_source` | 第二个 `is_current` 被部分唯一索引拒绝 |
| 4 | `test_documents_version_unique_and_requires_pages` | 版本唯一；`parsed` 需页数；`failed` 需原因 |
| 5 | `test_chunk_constraints` | ordinal/locator/页码/段落偏移四类约束 |
| 6 | `test_chunk_parent_self_reference` | 章节树父子正确 |
| 7 | `test_run_state_coupling` | running⇔finished、failed 需原因、kept≤emitted |
| 8 | `test_run_finalize_once` | 终态后不可改、不可回退 running |
| 9 | `test_run_linked_to_many_calls` | **一次 run 关联 2 次调用**（1:N 成立） |
| 10 | `test_one_call_cannot_belong_to_two_runs` | 同一 call 挂两个 run 被 `run_calls_call_unique` 拒绝 |
| 11 | `test_run_call_order_unique_and_error_needed` | 序号唯一；失败需 error_class |
| 12 | `test_evidence_unique_and_quote_limit` | 三元组唯一；quote≤200 |
| 13 | `test_evidence_locator_syntax` | locator 词法校验 |
| 14 | `test_ai_can_be_created_as_ai_extracted` | AI 卡以 `ai_extracted` 创建成功 |
| 15 | `test_human_can_approve_ai_candidate` | **ai→reviewed→approved 全链路成功（旧触发器会拦住这一步）** |
| 16 | `test_re_review_requires_back_to_reviewed` | approved→reviewed（改签名）→ 合法 |
| 17 | `test_rejected_and_returned_transitions` | rejected→draft 合法 |
| 18 | `test_review_change_is_audited` | 状态变化写入 `audit_log`（`review_state_change`） |
| 19 | `test_source_withdrawal_is_visible_and_does_not_cascade` | 来源撤回后卡片状态不变 + 视图可查 |
| 20 | `test_active_source_not_in_affected_view` | active 来源不进视图 |
| 21 | `test_migration_015_recorded_with_matching_checksum` | 015 记录与文件 SHA-256 一致 |
| 22 | `test_all_historical_checksums_match_files` | **15/15 checksum 全部一致** |
| 23 | `test_rerun_is_noop` | 重复执行返回 `[]`（幂等） |
| 24 | `test_failed_migration_leaves_no_partial_state` | **坏迁移整体回滚**：`broken_part` 不存在、`schema_migrations` 仍 14 条 |

正向合计 **24**（含参数化展开的 4 个删除用例中的正向部分见第 5 节）。

---

## 5. 负向测试结果（全部被拒绝）

| 类别 | 场景 | 拒绝方式 |
|---|---|---|
| 结构 | `sources.status='deleted'` | CHECK |
| 结构 | 同 source 两个 current | 部分唯一索引 |
| 结构 | 版本重复 / 缺页数 / 缺失败原因 | UNIQUE / CHECK |
| 结构 | ordinal 重复、`page 12`、`page_end<page_start`、段落缺 offset | UNIQUE / CHECK |
| 结构 | run：running 带 finished、failed 无 class、kept>emitted | CHECK |
| 结构 | run 终态再改 / 回退 running | 触发器 |
| 结构 | 同一 call 挂两个 run | UNIQUE |
| 结构 | run_calls 序号重复 / 失败无 class | UNIQUE / CHECK |
| 结构 | evidence 重复三元组 / quote 超长 / 非法 locator | UNIQUE / CHECK |
| 审核 | **INSERT `provenance='ai'` + `approved`** | 守卫（"AI 生成的知识…"） |
| 审核 | `draft → approved` 直跳 | 守卫白名单 |
| 审核 | `ai_extracted → approved` 直跳 | 守卫白名单 |
| 审核 | 进 `reviewed` 不写签名 | 守卫 |
| 审核 | 清除已有 `reviewed_by` | 守卫 |
| 审核 | `approved` 原地改签名 | 守卫 |
| 不可变 | `UPDATE chunks` | `forbid_update` |
| 删除 | `DELETE` chunks / documents / run_calls / evidence | `forbid_hard_delete`（4 个参数化用例） |

负向合计 **11 个用例覆盖 20 条拒绝路径**（含 4 个参数化删除用例）。

---

## 6. 完整回归测试结果

```
[TEST] .venv/bin/python -m pytest -p no:cacheprovider -q
       302 passed in 4.43s
```

| 项 | 数值 |
|---|---|
| 总数 | **302**（015 之前 259；015 相关新增 43） |
| 通过 / 失败 / 跳过 | 302 / 0 / 0 |
| 数据库用例 | 全部通过 `tests/dbtest.py` 的**守卫连接**（临时集群 + 拒绝持久库名） |

**一处既有测试被更新**（已在第 1 节报备）：`test_phase2_schema.py::test_ai_knowledge_cannot_be_approved`
的文案断言从旧触发器消息改为 `"AI 生成的知识"`——因为 015 按批准替换了触发器。

---

## 7. 历史迁移 checksum

| 检查 | 结果 |
|---|---|
| 持久库（14 条） | 与文件 SHA-256 **全部一致** |
| 临时库（15 条，含 015） | 与文件 SHA-256 **全部一致** |
| 001—014 是否被修改 | **没有**（`[CMD] git status` 只显示新增 015 与测试） |

---

## 8. 持久数据库指纹

| 时点 | 迁移 | 表 / 索引 / 触发器 | 行数 | 指纹 |
|---|---|---|---|---|
| 本轮开始前 | 14 | 31 / 87 / 37 | 187 | `45bf552707f0bac6e249faa92ab41450` |
| 本轮结束后 | **14**（015 **未应用**） | 31 / 87 / 37 | 187 | **`45bf552707f0bac6e249faa92ab41450`** |

`[DB] SELECT … FROM schema_migrations` → 015 不存在。**持久库未被本轮改动。**

---

## 9. 未实现的权限与安全限制

| # | 项 | 状态 | 后果 |
|---|---|---|---|
| 1 | 数据库角色（迁移管理员 / AI 主体 / 审核主体 / 查询主体） | **未实现** | 现只有 `postgres` superuser，应用以其连接 |
| 2 | AI 与人工在数据库层的隔离 | **未实现** | `reviewed_by` 只是字符串；**不能证明操作者是真人** |
| 3 | AI 无法批准的强制保证 | **仅部分** | 守卫挡住"创建即已审"和非法转换，挡不住"AI 冒充人写签名" |
| 4 | 资料出境检查 | **未实现** | 只有文档约束，无代码执行 |
| 5 | 审计写入（注册/解析/抽取/审核四类） | **部分** | 仅审核状态变化由触发器写 `audit_log`；其余动作无写入方 |
| 6 | `selections`/`research_reports`/`scripts` 删除控制 | **未实现** | 按审批不加触发器，依赖应用权限（未实现） |
| 7 | 来源失效的接口层提示 | **未实现** | 只有视图；接口返回 `source_status` 属阶段 C |

> **明确声明**：本次迁移**没有实现 AI/人工身份隔离**。阶段 C 若继续用超级用户连接，
> 必须在验收文档中保留这条限制，不得宣称数据库已隔离。

---

## 10. 回滚方案（**已有真实工件**）

迁移执行器无 downgrade。回滚工件：`rollbacks/015_rollback.sql`
（放在 `rollbacks/`，执行器只扫 `migrations/`，因此**不会被自动执行**；须手工 `psql -f`）。

```sql
-- 摘要（完整版见工件）
DROP VIEW v_affected_knowledge_by_source_status;
DROP TRIGGER knowledge_units_review_guard;  DROP FUNCTION guard_knowledge_review();
CREATE TRIGGER knowledge_units_ai_approval_guard ... EXECUTE FUNCTION forbid_ai_auto_approval();
DROP TRIGGER extraction_runs_finalize;      DROP FUNCTION extraction_run_finalize_only();
DROP TABLE knowledge_evidence, extraction_run_calls, chunks, extraction_runs, documents;
DROP INDEX sources_status_idx; ALTER TABLE sources DROP COLUMN status;
DELETE FROM schema_migrations WHERE version='015_research_pipeline.sql';
```

原方案三处缺陷已修正：
1. **不存在工件** → 已落盘并加测试（`tests/test_rollback_015.py` 真的执行它）；
2. **漏删两个新函数** → 现在显式 DROP；
3. **恢复旧触发器会带回"人工无法审核 AI 卡片"的 bug** → 工件顶部有醒目警告，
   并提供"变体 B"（只回滚新表、保留审核修正）；测试 `test_rollback_reintroduces_old_guard_bug`
   把这个代价固化下来，避免有人不知不觉踩回去。

原方案（仅历史参考）：

```sql
DROP VIEW IF EXISTS v_affected_knowledge_by_source_status;
DROP TRIGGER IF EXISTS knowledge_units_review_guard ON knowledge_units;
-- 旧触发器函数 forbid_ai_auto_approval 仍在库中（015 只 drop 了触发器），直接重建即可
CREATE TRIGGER knowledge_units_ai_approval_guard
    BEFORE INSERT OR UPDATE ON knowledge_units FOR EACH ROW
    EXECUTE FUNCTION forbid_ai_auto_approval();

DROP TABLE knowledge_evidence;
DROP TABLE extraction_run_calls;
DROP TABLE chunks;
DROP TABLE extraction_runs;
DROP TABLE documents;
DROP INDEX IF EXISTS sources_status_idx;
ALTER TABLE sources DROP COLUMN status;
```

**注意两点**：
1. 回滚会删除 015 产生的业务数据，只能在"尚未产生业务数据"的窗口内执行；
2. 015 **有意保留**旧的 `forbid_ai_auto_approval` 函数（仅 drop 触发器），
   正是为了让回滚能一行重建。

---

## 11. 本轮未执行清单

- 未在持久开发库执行 015（指纹与迁移数均可证）；
- 未修改 001—014；
- 未修改 `src/` 业务代码；
- 未创建任何真实业务数据（测试数据全部在临时库，会话结束即销毁）；
- 未创建数据库角色；
- 未进入阶段 C。

**等待人工审批。** 审批通过后才考虑在持久库执行 015（需单独授权），以及阶段 C 的业务竖切。

---

## 12. 复核修正（M1 / M2 / L1 / L2 / L3）

| 编号 | 复核意见 | 处理 | 证据 |
|---|---|---|---|
| **M1** | AI 卡可绕开 `ai_extracted`：`provenance='ai'` 以 `draft` 插入后可合法走到 approved | **在 015 内加约束**（015 未部署，改它不产生漂移）：AI 只能以 `ai_extracted` 出生，其它出生状态一律拒绝；`human`/`imported` 不受影响 | `test_ai_cannot_be_born_as_draft`、`test_ai_cannot_be_born_as_rejected`、`test_human_and_imported_may_be_born_as_draft`；docs/19 §8.3.1 |
| **M2** | 回滚只有文档方案、无工件；且漏删两函数、会恢复旧 bug | 落盘 `rollbacks/015_rollback.sql`；显式 DROP 两个函数；删除 `schema_migrations` 记录以便重应用；顶部警告 + 变体 B；用测试真跑 | `tests/test_rollback_015.py` 4 个用例全过；`test_rollback_reintroduces_old_guard_bug` 证明代价 |
| **L1** | 运行中计数更新被拒，且报错文案错（"不允许把终态改回 running"） | 新增分支：状态仍为 running 且计数变化 → 专用文案；终态修改统一为"已是终态…不允许再修改或改回 running"；收尾仍可一次性写计数 | `test_running_run_cannot_update_incrementally`（断言消息含"增量更新计数"且**不含**"终态"） |
| **L2** | 指纹算法无记录、无法复算 | 固化 `scripts/fingerprint.py`（只读），算法与历史一致：`sha256(json{counts,dbs,mig})` 前 32 位 | 实测输出 `45bf552707f0bac6e249faa92ab41450`，与历史完全一致 |
| **L3** | `chunks.page_start NOT NULL` 与 locator 的时间戳格式矛盾 | 本期只做 PDF，**不阻塞**；已在 SQL 头部注释与 docs/19 §17 记录为未来迁移项（放宽 page_start 或加 time 列） | `migrations/015` 头部 v1.1 注释；docs/19 风险 #9 |

**修正后的 015 checksum**：`621a9bbe116c95e976ce6bb7ec8f89f317cfb436a53125fe1d8880481a9857ec`

**为什么改 015 而不是新建 016**：015 从未在持久库执行，改它不会造成任何已部署环境的校验漂移；
若另起 016，会让"回滚到 014"变成"回滚两个迁移"，反而更难审。如果你要求独立迁移文件，
我可以拆成 016 并把 M1/L1 从 015 移除。
