# UNSHELTERED 总体架构 v2 · 迁移与实施路线图

> 阶段：G1｜设计冻结
> 输入材料基线：`cea8be6`；设计包版本：`f38f9c2` → `4c9fddd` → 本轮 G1-R2
> 本文定义数据库迁移策略、A–E 批次、依赖关系、验收条件与回滚策略。
> **本轮不执行迁移**；所有迁移脚本在后续批次编写、评审后由迁移角色执行。

---

## 1. 迁移原则（沿用现有体系）

1. **forward-only**：迁移文件一经登记不得修改（现有校验和机制）；
2. **一个文件一个事务**：SQL + `schema_migrations` 记录原子提交；
3. **回滚工件**：每个迁移配 `maintenance/rollback/NNN_rollback_*.sql`，手工执行、不删迁移记录；
4. **不重建表**：只加表/加列/改 CHECK/加索引；不 DROP 现有列；
5. **双写兼容**：`chunks.kind` 与 `obj_type` 并存，切换后 `kind` 只读兼容；
6. **每批验证**：结构、约束、行数、指纹、回滚脚本空跑；
7. **数据迁移与结构迁移分离**：数据回填用独立脚本（可重入、分批、可暂停）；
8. **禁止**：修改 C1-2A 冻结证据；在未授权时操作持久库。

---

## 2. 迁移批次与内容

### 1.1 迁移应用顺序与独立授权（审计整改）

| 顺序 | 迁移 | 原因 |
|---|---|---|
| **1** | `023_task_model` | 创建 `task_runs`（020 的 `parsing_runs.task_id` 外键依赖它） |
| **2** | `020_source_structure` | 创建 `parsing_runs` 等；其 `task_id` FK → `task_runs(id)` |
| 3 | `021_knowledge` | 依赖 020 的 documents/chunks |
| 4 | `022_retrieval` | 依赖 020 的 chunks；且须先完成决策 #7（embedding 模型/维度） |
| 5 | `024_governance` | 最后执行 |

- **应用顺序：023 → 020**；**回滚顺序：020 → 023**（先撤依赖方，再撤被依赖方）。
- **023 与 020 分别授权**：不得因同属 A 批而合并为一次迁移授权；每次迁移单独审批、单独执行、单独记录指纹。
- 020 回滚脚本必须能在 023 存在的前提下执行，且不删除 `task_runs`。

### 020_source_structure（依赖 023；在 023 之后应用）

**目的**：资料/原始文件/解析运行/结构对象/复核项。

新增表：
- `source_external_ids`
- `source_files`
- `parsing_runs`
- `review_items`

修改表：
- `sources`：加 `published_at`、`collected_at`
- `documents`：加 `parsing_run_id`；替换 `parser` CHECK（+pymupdf/pdfplumber）；`status` CHECK +needs_review
- `chunks`：加 `obj_type`、`level`、`ranges`、`structure_status`、`table_data`
- `documents`：加 `source_file_id`；建复合外键 `(source_file_id,file_sha256)→source_files(id,sha256)`（source_files 需 `UNIQUE(id,sha256)`）；current 粒度改为 **per source_file**；version 唯一改为 per source_file；替换 018 的全局唯一（完整生命周期见数据模型 §9）
- 索引：`source_external_ids(scheme,normalized_value)` UNIQUE、`source_files(sha256)` UNIQUE、
  `documents(parsing_run_id)` UNIQUE、`documents(source_file_id) WHERE is_current AND source_file_id IS NOT NULL` 部分唯一、
  `documents(file_sha256) WHERE is_current` 派生哈希守卫（不是 source 级 current 规则；与 C6 等价，依赖 `source_files.sha256` 全局唯一）、
  `review_items(stable_id)` UNIQUE、`review_items(status,created_at)`

验证：
- 结构：`\d+` 五张表列齐全；CHECK 生效；
- 约束空跑：插入重复 sha256/review stable_id 必须失败；
- 行数：现有 0 业务行不受影响；指纹变化记录为新基线；
- 回滚：`maintenance/rollback/020_rollback_source_structure.sql`（DROP 新约束/索引/列；恢复 C1–C3 前做数据预检，失败中止；完整顺序见数据模型 §9）。
- 019 交互：020 应用后不得再执行 019；020 回滚恢复 018 约束时若数据不兼容（存在重复非空 file_sha256）必须中止并报告，不得假成功。

### 021_knowledge（B 批）

新增：
- `knowledge_evidence_reviews`（stale 证据重定位复核；见数据模型 §4.4）

修改：
- `knowledge_units`：加 `chunk_id`、`document_id`、`stale`、`stale_reason`、`merged_into`、`version`
- `knowledge_evidence`：加 `role` 可选（stance 已够；若需要 context 扩展）
- 索引：`knowledge_units(chunk_id)`、`knowledge_units(source_id, review_state)`
- 约束：`merged_into` 自引用 FK；`stale` 默认 false

验证：证据链插入/删除约束、stale 标记流程；回滚 021。

### 022_retrieval（B 批）

修改：
- `chunks.embedding vector(1024)`（维度由决策 #7 待验证后定稿；迁移前必须确认）
- HNSW 索引：`chunks_embedding_hnsw`、`knowledge_units_embedding_hnsw`
- 说明：不安装 pg_trgm/zhparser；词法走 LIKE

验证：索引创建耗时、查询计划、无 embedding 时查询降级；回滚 022（DROP INDEX/COLUMN）。

### 023_task_model（A 批第一个迁移，**先于 020**；不得并入 C 批）

新增：
- `task_runs`（先建；020 的 `parsing_runs.task_id` 外键依赖此表）
- `task_profiles`

修改：
- `model_calls`：加 `task_id`、`budget_reservation_id`
- `extraction_runs`：加 `task_id`

验证：幂等键唯一、状态 CHECK、预算外键；回滚 023。

### 024_governance（E 批）

- 审计动作字典（代码内常量 + 文档）；
- 备份 manifest 表（可选）或仅文件清单；
- 角色/GRANT 用**手工 runbook**（`ops/migrate_roles`），不放进自动迁移（避免权限锁死）；
- 验证：app 角色可 CRUD 业务表、不可 DDL；migrator 可 DDL；回滚 runbook（REVOKE）。

---

## 3. A–E 批次

### A：统一数据底座（迁移 023 → 020，分别授权）

| 项 | 内容 |
|---|---|
| 交付 | 迁移 **023 先、020 后**（分别授权/执行/记录）；ingest 服务（source/file/external ids）；parse 服务（run/persist）；chunks 新字段入库；review_items 持久化；CLI 扩展（ingest/parse） |
| 依赖 | 无（首个批次） |
| 验收 | 场景 1、2 端到端；P1 解析产物可入库（parser check 扩展后）；418 既有测试不退化；**回滚顺序 020 → 023** 可用；020 依赖 023 的外键验证 |
| 回滚 | **020 rollback → 023 rollback**（逆序）+ 恢复 dump |
| 风险 | parser CHECK 替换影响历史（当前 0 行，低风险） |

### B：检索与知识引擎（021 + 022）

| 项 | 内容 |
|---|---|
| 交付 | knowledge 服务（units/evidence/relations/stale）；retrieval 服务（vector+LIKE+RRF）；索引任务；review 状态联动知识审核 |
| 依赖 | A（chunks 入库 + embedding 列） |
| 并行 | B 的 knowledge 部分可与 A 后期并行开发（契约先行）；embedding 待决策 #7 验证 |
| 验收 | 场景 3、4；证据链可回溯；知识审核状态流转；检索返回原文定位 |
| 回滚 | 021/022 rollback；重跑索引任务 |

### C：AI 研究与生产引擎（使用 A 批已应用的 023 schema + 服务；C 批不新增迁移）

| 项 | 内容 |
|---|---|
| 交付 | task_profiles seed；prompt 版本管理（CLI/迁移 seed）；extract 服务（units+evidence）；research 服务（问题→报告）；预算联动；egress guard |
| 依赖 | A（task schema）、B（检索/知识） |
| 验收 | 场景 5；模型调用有 task_id/预算/成本；AI 推断隔离；报告含定位 |
| 回滚 | 服务回退；023 已在 A 批应用、保留（不在 C 批回滚） |

### D：交互与任务系统（worker + API/Web）

| 项 | 内容 |
|---|---|
| 交付 | worker（DB 队列）；FastAPI `/api/v1`；轻量 Web（导入/列表/解析状态/复核/检索/知识/研究/成本/健康）；鉴权与角色 |
| 依赖 | A+B+C |
| 并行 | 前端可用 Mock API 依契约先行；worker 可与 C 并行 |
| 验收 | 场景全部可在 UI 完成；Web 不直连 DB；review 操作写审计 |
| 回滚 | 停 API/worker，DB 无 schema 变更（D 不新增迁移，除 024 可选） |

### E：系统集成与验收（024 + 运维）

| 项 | 内容 |
|---|---|
| 交付 | 角色/GRANT；备份+blob manifest+一致性+恢复演练；监控/健康；成本报表；端到端故障演练 |
| 依赖 | A–D |
| 验收 | 场景 6；恢复演练成功；app 角色最小权限；成本报表与预算一致 |
| 回滚 | runbook 回退角色；恢复 dump + blob manifest |

### 批次依赖图

```
A ──→ B ──→ C ──→ D ──→ E
│        │
└──→（A 后期可并行 B 的 knowledge 契约开发）
                C 与 D 的 worker/前端可并行（契约先行）
```

---

## 4. 数据兼容与迁移顺序

1. **023 先建 `task_runs`/`task_profiles`**（020 的外键依赖）；再 **020** 建资料/结构对象；旧代码继续用旧字段（双写期开始）。
2. A 批代码上线后，新解析写新字段；旧数据为空不影响。
3. 021/022 在 A 稳定后应用；embedding 列允许 NULL。
4. **023 是 A 批的第一个迁移（先于 020），不是 C 批迁移；C 批不新增迁移。**
5. 024 最后，且角色 runbook 需在维护窗口执行。

**不变量**：任何批次不得 DROP 现有列/表；不得修改已登记迁移文件；回滚只撤销本批新增对象。

---

## 4.1 迁移批次归属（唯一口径）

| 迁移 | 所属批次 | 说明 |
|---|---|---|
| 023_task_model | **A** | A 批第一个迁移；先于 020；不得描述为 C 批 |
| 020_source_structure | **A** | 依赖 023；在 023 之后 |
| 021_knowledge | B | 依赖 020 |
| 022_retrieval | B | 依赖 020；启动前须完成决策 #7 |
| 024_governance | E | 最后 |

## 4.2 Raw 一致性校验策略（审计整改）

**原则不变**：Raw 不可变；校验只读，不重写 blob、不修改原始文件。

| 时点 | 校验内容 | 失败行为 |
|---|---|---|
| 资料导入后（ingest） | blob 实际 sha256 == `source_files.sha256`；size 一致；DB 行与 blob 1:1 | 拒绝入库，删除本次新建孤儿 blob，写审计 |
| 备份恢复后 | `source_files` ↔ blob 清单逐项比对；`parsing_runs.evidence_manifest` 哈希复核；`documents.file_sha256` 抽查（≥10%） | 恢复判定失败，禁止对外提供服务直到修复 |
| 定期巡检 | 全量 `source_files` ↔ blob；孤儿 blob / 缺失 blob 报告；manifest 抽样 | 生成报告 + 审计 + 告警；不自动删除任何文件 |

实现载体：`ops.consistency_check()`（只读）+ `task_type='verify'` 任务（可定时触发）。
**E 批验收条件**：以上三类校验均通过，且恢复演练中包含一次完整一致性校验。

## 5. 回滚策略

| 批次 | 回滚动作 | 数据影响 |
|---|---|---|
| A | 020/023 rollback（DROP 新表/新列/恢复 CHECK）+ dump 恢复 | 新数据丢失（可重建） |
| B | 021/022 rollback；保留原表数据 | 知识/索引丢失 |
| C | 停服务；无 schema 回滚（023 属 A 批，保留） | 任务记录保留 |
| D | 停 API/worker；无 schema 依赖 | 无 |
| E | 角色 REVOKE；恢复演练快照；一致性校验报告归档 | 无业务数据影响 |

---

## 6. 端到端验收场景与批次映射

| 场景 | 批次 | 验收要点 |
|---|---|---|
| 1 资料入库 | A | 书/论文/新闻/报告/表格/视频 各 1 条；去重生效；原始文件哈希可验；解析任务入队 |
| 2 结构化与追溯 | A | 章节/段落/表格入库；ranges 可回溯；解析版本记录；review 入口；能回到原始文件 |
| 3 跨资料检索 | B | 混合检索返回多类型结果；来源/定位；过滤 |
| 4 知识抽取 | B/C | units+evidence；原文与 AI 隔离；冲突标记（disputed） |
| 5 研究报告 | C | 问题拆解→检索→比较→证据不足→带定位报告 |
| 6 故障恢复 | E | 解析失败/模型失败/中断/重启：不重复写入、不丢原始、可恢复、可追溯、备份可恢复 |

---

## 7. 每批验收通用条件

1. 迁移结构/约束/回滚空跑通过；
2. 既有 418 测试不退化，新增测试覆盖本批契约；
3. 数据库指纹变化记录在案（预期变化，不是意外）；
4. 数据完整性不变量（数据模型 §8）成立；
5. 真实样本只使用已授权材料（A1/N1 不在内）；
6. 文档与实现同步更新（契约变更必须改 03 文档）。

---

## 8. 已知限制（冻结时随附，不阻塞批次）

1. 中文全文检索受扩展限制（LIKE+向量替代）；
2. embedding 模型/维度待验证（022 前必须定稿）；
3. A1/N1 真实材料仍阻断；
4. Docling 仍隔离（模型来源不可验证）；
5. Docker 未验证（若部署方式变化需单列批次）。
