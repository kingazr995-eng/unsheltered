# UNSHELTERED 总体架构 v2 · 数据模型与关系设计

> 阶段：G1｜设计冻结
> 输入材料基线：`cea8be6`（docs/48 现状盘点）
> 设计包版本：`f38f9c2`（G1 原始设计）→ `4c9fddd`（G1-R1 整改）→ 本轮 G1-R2 整改提交
> 本文定义实体、关系、字段、约束与三层边界；**不执行迁移**。
> 字段类型沿用现有 PostgreSQL 16 约定；新表/新列只给设计，迁移脚本在实施批次中编写并审批。

---

## 1. 实体关系总览

```
sources (作品)
 ├── source_external_ids (标识: doi/isbn/url/news_id/video_id)
 ├── source_files (原始文件, sha256 唯一) ── managed_storage blob
 ├── rights_records (许可/权利)
 ├── parsing_runs (一次解析尝试)
 │     └── documents (解析版本, 1:1) ── chunks (结构对象)
 │                                   └── review_items (待复核)
 └── knowledge_units (知识对象) ── knowledge_evidence ── chunks/documents
                    ├── relations (knowledge_units 之间)
                    └── claims → research_reports
conclusions / hypotheses / questions / topics / observations（研究域，既有）
task_runs（任务）── parsing_runs / extraction_runs / model_calls
model_calls ── model_attempts / budget_reservations / validated_outputs
audit_log（横切）
```

**三层归属**：`sources/source_external_ids/source_files/rights_records` = Raw；
`parsing_runs/documents/chunks/review_items` = Structured；
`knowledge_units/knowledge_evidence/relations` + 研究域 = Knowledge。
`task_runs/model_calls/budget/audit` = 运营域（不属于三层内容）。

---

## 2. M1 资料模型

### 2.1 现有 `sources`（22 列，保留）

既有：id、kind(source_kind)、title、title_orig、authors[]、year、publisher、edition、language、page_count、duration_seconds、isbn、doi、url、file_path、discipline[]、access、metadata jsonb、created_at、updated_at、deleted_at、status。

**变更**：
| 变更 | 说明 |
|---|---|
| 新增 `published_at timestamptz NULL` | 新闻/报告/论文的发布时间（year 仅年级） |
| 新增 `collected_at timestamptz NULL` | 采集时间 |
| `file_path` 标记 legacy | 新文件走 `source_files`，不再写入 |
| 约束补充 | `paper/report/news` 至少一个外部标识（doi/url/external_id），由 ingest 服务校验（不急于加 DB 约束，避免历史数据阻塞） |

### 2.2 新增 `source_external_ids`

| 字段 | 类型 | 约束 |
|---|---|---|
| id | uuid | PK default gen_random_uuid() |
| source_id | uuid | FK sources(id) ON DELETE RESTRICT |
| scheme | text | CHECK in ('isbn13','isbn10','doi','url','arxiv','news_id','video_id','other') |
| value | text | NOT NULL |
| normalized_value | text | NOT NULL（去空格/大小写/协议归一） |
| created_at | timestamptz | NOT NULL default now() |

约束：`UNIQUE (scheme, normalized_value)`；`INDEX (source_id)`。
用途：作品级去重、跨库匹配。

### 2.3 新增 `source_files`（Raw 文件）

| 字段 | 类型 | 约束 |
|---|---|---|
| id | uuid | PK |
| source_id | uuid | FK sources(id) ON DELETE RESTRICT |
| sha256 | char(64) | NOT NULL UNIQUE，`^[0-9a-f]{64}$` |
| size_bytes | bigint | NOT NULL CHECK (>0) |
| mime | text | NOT NULL |
| storage_path | text | NOT NULL（managed_storage 相对路径） |
| role | text | CHECK in ('original','scan','transcript','subtitle','supplement','cover') |
| origin | jsonb | NOT NULL default '{}'（下载 URL/工具/时间） |
| created_at | timestamptz | NOT NULL |

约束：`UNIQUE(sha256)` 即全局去重；同一 source 允许多个 role。
**复合唯一（迁移 020）**：`UNIQUE (id, sha256)`，作为 `documents` 复合外键的目标（PostgreSQL 外键必须引用一组列上的唯一约束，`id` 主键本身不足以让 `(id, sha256)` 成为外键目标）。
**不改用 `assets`**：现有 `assets` 是视频脚本资产（`asset_usages.script_id`），与原始资料无关（差异见评审报告）。

#### 2.3.1 `source_files.sha256` 与 `documents.file_sha256` 的语义关系

两者**不是重复字段**，职责不同：

| 字段 | 所属 | 语义 | 唯一性 | 写入者 |
|---|---|---|---|---|
| `source_files.sha256` | Raw 层 | **原始文件字节**的内容哈希（权威内容身份） | **全局唯一**（同一文件只存一份 blob） | ingest 服务 |
| `documents.file_sha256` | Structured 层 | 该解析版本**所依据的输入文件哈希**；是 source_files.sha256 的引用副本（反规范化，便于不 join 查询与完整性校验） | **不全局唯一**（同一文件可有多解析版本）；改为「同一 source_file 仅一个 current 版本」的部分唯一索引 | parse 服务（取自 source_files.sha256，禁止自行计算成不同值） |

引用关系（**数据库级，不只应用层**）：
- `documents.source_file_id uuid NULL` → FK `source_files(id)`；
- **复合外键**：`FOREIGN KEY (source_file_id, file_sha256) REFERENCES source_files (id, sha256)`，
  要求 `source_files UNIQUE (id, sha256)`；
- 该复合外键由数据库强制 `documents.file_sha256 = 所引用 source_files.sha256`，应用层校验仅作早失败提示；
- 删除/更新语义：`source_file_id` 单列 FK 与 `(source_file_id, file_sha256)` 复合 FK 均为 `ON DELETE RESTRICT`；删除 `source_files` 行不得级联删除 `documents`，必须先确认无解析版本引用。两列 FK 未声明 `ON UPDATE`，采用 PostgreSQL 默认 `NO ACTION`；`source_files.sha256` 属于不可变内容身份，不允许原地改哈希。`source_files` 另有 020 的 `source_files_no_delete` 守卫触发器。
- 复合外键使用默认 `MATCH SIMPLE`：任一引用列为 NULL 时不检查，因此：
  - 历史行（`source_file_id IS NULL`）不受影响；
  - 新增 `CHECK (source_file_id IS NULL OR file_sha256 IS NOT NULL)`，禁止"有文件归属但无哈希"的新行；
  - 020 迁移预检：若存在无法映射的旧 `documents` 行，迁移**中止并报错**，不静默放行。

**为什么不用触发器**：复合外键是声明式、可被 `pg_dump`/恢复/并发写入统一强制，且无需维护触发器逻辑；触发器仅作为复合外键不可用时的备选（本设计不采用）。

**数据库保证边界（必须按此理解，不得扩大表述）**：
- 复合外键 + CHECK 对 `source_file_id IS NOT NULL` 的行构成**数据库级**哈希一致性保证；不一致写入被数据库拒绝；
- `source_file_id` 为 `NULL` 的行是 020 前的历史兼容形态；`MATCH SIMPLE` 使其不参与复合外键检查，因此这部分**没有**哈希对应的数据库保证；
- 020 的正向预检要求 `documents` 为空，故 020 之后不应再产生需要 `NULL` 的历史行；新写入路径必须提供 `source_file_id`，否则不能声称已验证；
- 若要将"新行不得为 NULL"也升级为数据库级强制，需要 020 增补 `NOT NULL` 或等效触发器；**当前 020 未包含该强制**，列为未实施/后续验证项，本文不把应用层校验写成数据库保证。

**与迁移 018 的关系（显式整改，与 §9 约束生命周期表一致）**：
- 迁移 018 建立了 `documents_file_sha256_unique UNIQUE(file_sha256)`；该约束在"一个 `source_file` 可产生多个解析版本"的模型下会阻塞历史版本，由迁移 020 按 §9 的 C1 生命周期替换。
- 迁移 020 建立/替换为以下**数据库级**约束：
  1. `source_files UNIQUE(id, sha256)`（复合外键目标）；
  2. `documents(source_file_id, file_sha256) → source_files(id, sha256)` 复合外键——**哈希一致性由数据库级约束保证**，不依赖应用层；
  3. `documents(source_file_id, version)` UNIQUE——**版本唯一性按 `source_file_id` 维度**；
  4. `documents(source_file_id) WHERE is_current AND source_file_id IS NOT NULL` 部分唯一索引——**current 唯一性按 `source_file_id` 维度**；
  5. 保留 `documents.file_sha256 ~ '^[0-9a-f]{64}$'` 校验。
- 018 的全局 `UNIQUE(file_sha256)` 不再保留；回滚 020 时按 §9 的 C1 规则先做数据预检、通过后恢复（不兼容则中止，不假成功）。迁移与回滚均需单独审批。

### 2.4 类型专属字段策略

- 通用：标题/作者/年份/语言/许可/学科/access/status；
- 专属：放 `metadata` JSONB，键名固定（`format`、`page_count`、`duration_seconds`、`publisher`、`issue`、`program` 等）；
- 每次写入前由 ingest 服务按 `kind` 校验最小必填集（见《接口与任务契约》§2）。

### 2.5 `rights_records`（既有，保留）

许可与商业使用/修改/署名/到期。Raw 层不可删除；`access='restricted'` 的 source 禁止外部模型调用（egress guard）。

---

## 3. M2 结构模型

### 3.1 新增 `parsing_runs`

| 字段 | 类型 | 约束 |
|---|---|---|
| id | uuid | PK |
| source_file_id | uuid | FK source_files(id) |
| task_id | uuid | FK task_runs(id) NULL |
| parser | text | NOT NULL（pymupdf/pdfplumber/docling/manual/...） |
| parser_version | text | NOT NULL |
| params | jsonb | NOT NULL default '{}' |
| params_sha256 | char(64) | NOT NULL |
| status | text | CHECK in ('queued','running','succeeded','partial','failed','canceled') |
| evidence_manifest | jsonb | NOT NULL default '{}'（文件→sha256） |
| warnings | jsonb | NOT NULL default '[]' |
| error_class | text | |
| error_message_redacted | text | |
| started_at | timestamptz | |
| finished_at | timestamptz | |
| created_by | text | NOT NULL |
| created_at | timestamptz | NOT NULL |

索引：`(source_file_id, started_at desc)`、`(status)`。

### 3.2 `documents`（语义收窄为"解析版本"）

新增：
- `parsing_run_id uuid FK parsing_runs(id) UNIQUE`（一次 run 最多一个 document）；
- `source_file_id uuid FK source_files(id)`（版本归属的原始文件；`file_sha256` 必须与其 sha256 一致）。

**current 粒度（审计整改 AUD-02B，统一为 source_file 维度）**：
- 定义：**同一个 `source_file` 至多一个 `is_current=true` 的解析版本**；
- 索引：`CREATE UNIQUE INDEX documents_one_current_per_file_idx ON documents(source_file_id) WHERE is_current AND source_file_id IS NOT NULL`；
- **替换** 015 的 `documents_one_current_idx UNIQUE(source_id) WHERE is_current`：一个 source 可含多个 source_files（original/scan/transcript/subtitle），source 级唯一会错误地禁止各文件拥有各自的当前版本；
- "source 当前版本"不再是 DB 约束，而是**派生查询**：按 `source_files.role` 优先级（original > scan > transcript > subtitle > supplement > cover）取各文件 current 文档，API 返回 `files[].current_document_id`；检索默认使用每个文件的 current 文档；
- 版本编号：`documents.version` 在**同一 source_file 内**递增；因此替换 015 的 `UNIQUE(source_id, version)` 为 `UNIQUE(source_file_id, version)`（理由：source 级版本号会把不同文件的独立解析历史混在一起；当前 documents 0 行，替换无数据风险）；
- 迁移 020 前的预检：如存在 `documents` 行且无法回填 `source_file_id`，迁移中止（不假成功）。

**唯一约束调整（迁移 020）**：
1. `UNIQUE(source_file_id, version)`（版本唯一，替换 015 的 source 级版本唯一）；
2. `UNIQUE(file_sha256) WHERE is_current`（保留 018 的"当前版本唯一"完整性意图；由于 `source_files.sha256` 全局唯一，该索引与 per-`source_file_id` current 约束等价，作为冗余保护）；
3. **复合外键**强制 `file_sha256` 与 `source_files.sha256` 一致（§2.3.1）；
4. 018 的 `UNIQUE(file_sha256)` 由 020 移除（详见 §9 约束生命周期表）；不是"删除约束了事"，而是用上述 1–3 精确替代。

扩展 CHECK：
- `parser` 允许 `'pymupdf','pdfplumber','docling','manual','mineru'`（迁移需替换旧 CHECK）；
- `status` 增加 `'needs_review'`。

保留：version（同 source_file 内递增）、is_current（**同一 source_file 的当前版本**，per-file 唯一部分索引）、file_sha256、page_count、language、access。

### 3.3 `chunks` 扩展（关键）

| 新字段 | 类型 | 说明 |
|---|---|---|
| `obj_type` | text NOT NULL default 'body_text' | CHECK in ('body_text','heading','table','footnote','header','footer','image','text_region') |
| `level` | smallint NULL | 标题层级 1/2/3；非标题 NULL |
| `ranges` | jsonb NOT NULL default '[]' | `[[start,end],...]` 多区间精确偏移（相对规范化页文本） |
| `structure_status` | text NOT NULL default 'confirmed' | confirmed/provisional/unresolved/review_required |
| `table_data` | jsonb NULL | 表格 cells/row_count/col_count/bbox |
| `embedding` | vector(1024) NULL | 预留检索（模型维度见决策 #7） |

保留 `kind`（chapter/section/paragraph）作为**粗粒度兼容字段**；新消费者读 `obj_type`+`level`。`kind` 与 `obj_type` 映射：
- heading(level1)↔chapter；heading(level2/3)↔section；table/footnote/header/footer/image/text_region/body_text↔paragraph。
迁移期双写，一次性切换后为只读兼容。

### 3.4 新增 `review_items`

| 字段 | 类型 | 约束 |
|---|---|---|
| id | uuid | PK |
| stable_id | char(16) | NOT NULL UNIQUE（内容哈希：document+parser+page+type+ranges+reason） |
| document_id | uuid | FK documents(id) |
| parsing_run_id | uuid | FK parsing_runs(id) |
| page_start | integer | NOT NULL |
| element_type | text | NOT NULL |
| source_ranges | jsonb | NOT NULL default '[]' |
| reason | text | NOT NULL |
| status | text | CHECK in ('pending','accepted','rejected','resolved') default 'pending' |
| reviewer | text | |
| reviewed_at | timestamptz | |
| notes | text | |
| text_preview | text | NOT NULL（≤60 字摘录，不存全文） |
| created_at | timestamptz | NOT NULL |

约束：`UNIQUE(stable_id)` 保证重复解析不产生重复复核项；索引 `(status, document_id)`。

### 3.5 Structured 持久化边界

| 内容 | 位置 | 原因 |
|---|---|---|
| 结构对象（章节/段落/表格/页眉页脚/偏移/状态） | DB `chunks` | 需查询、检索、证据引用 |
| 解析原始输出/规范化输出 | `managed_storage`（content-addressed）+ `parsing_runs.evidence_manifest` | 可重建，避免大 JSON 入库 |
| 表格 cells | `chunks.table_data` | 检索与展示都需要；暂不单列 `table_cells` 表 |
| 复核清单 | DB `review_items`（导出 `review_required.json` 作为兼容产物） | 人工闭环必须入库 |

---

## 4. M3 知识模型

### 4.1 复用既有结构（不新增本体表）

| 实体 | 现有表 | v2 用法 |
|---|---|---|
| Concept | `knowledge_units(kind='concept')` | 概念/术语/方法 |
| Fact | `knowledge_units(kind='fact')` | 可核验事实 |
| Claim | `knowledge_units(kind='opinion')` + `claims`（研究产出） | 论点/主张 |
| Evidence | `knowledge_evidence`（stance）+ `chunks` | 支持/反驳/背景 |
| Inference | `knowledge_units(kind='theory'/'method')` + `provenance='ai'` | 推论必须标 AI |
| Relation | `relations`（kind: supports/refutes/rival/condition/analogy/causes/derives_from） | 知识对象之间 |
| Topic | `topics`（既有） | 主题聚合 |

决策：**不为 Concept/Fact/Entity 单独建表**（见决策 #6）；`kind` 6 类枚举已够 MVP。

### 4.2 `knowledge_units` 扩展

| 新字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | uuid NULL | FK chunks(id)；证据锚点（首选） |
| `document_id` | uuid NULL | FK documents(id)，便于按解析版本查询 |
| `stale` | boolean NOT NULL default false | 源文档出现新解析版本且本单元未复核 |
| `stale_reason` | text | |
| `merged_into` | uuid NULL | FK knowledge_units(id)，合并追踪 |
| `version` | integer NOT NULL default 1 | 单元版本 |

保留：statement、source_id、locator、quote、provenance、review_state、reviewed_by/at、evidence_status、source_quality、freshness、discipline、embedding。

**最小必填（服务层校验）**：statement 非空；`provenance` 必填；`source_id` 必填；且满足
`chunk_id IS NOT NULL OR (locator IS NOT NULL AND quote IS NOT NULL)`。
AI 生成：`provenance='ai'` 且 `review_state='ai_extracted'`（既有 M1 守卫强制）。

### 4.3 证据链规则

5. 每条 knowledge_unit 至少 1 条 `knowledge_evidence`（stance ∈ supports/refutes/context），指向 chunk（优先）或 locator+quote；
6. `relations` 仅表达知识对象之间关系，必须经服务层校验两端存在且未 deleted；
7. 证据冲突：同一 statement 存在 supports 与 refutes → `evidence_status='disputed'`（既有枚举）；
8. 重解析：旧 document 保留；knowledge_units 引用旧 chunk 不受影响，但 `stale=true`；人工复核后 `stale=false` 并记录新 chunk；
9. 合并：`merged_into` 指向保留单元，被合并单元 `deleted_at` 置位（软删），禁止物理删除。

### 4.4 stale 证据重定位（B 批启动前必须补齐）

**触发**：同一 source_file 产生新 document 版本并成为 current 时，引用旧 document/chunk 的 knowledge_units 标记 `stale=true`，`stale_reason` 记录 `old_document_id/old_chunk_id`。

**原则**：
10. **禁止自动替换**：不得把旧证据静默改指向新 chunk；
11. **独立复核接口**：知识证据复核不复用解析的 `review_items`（后者面向解析异常）；
12. 复核通过后**追加**新证据行，旧证据保留，形成可追溯的替换链。

**新增表 `knowledge_evidence_reviews`（迁移 021）**：

| 字段 | 类型 | 说明 |
|---|---|---|
| id | uuid PK | |
| knowledge_unit_id | uuid FK | 被复核单元 |
| old_chunk_id | uuid NULL FK chunks | 旧证据锚点 |
| old_document_id | uuid NULL FK documents | 旧解析版本 |
| new_chunk_id | uuid NULL FK chunks | 新证据锚点（人工确认后） |
| new_document_id | uuid NULL FK documents | 新解析版本 |
| old_locator / old_quote | text | 原始证据定位（保留原文证据） |
| decision | text CHECK in ('accepted','rejected','needs_more') | |
| reviewer | text NOT NULL | 复核人 |
| reviewed_at | timestamptz NOT NULL | |
| note | text | |
| audit_log_id | bigint NULL FK audit_log | 审计记录 |
| created_at | timestamptz NOT NULL | |

**受控流程（B 批实现）**：
13. `POST /api/v1/knowledge/{id}/evidence-relocation`（reviewer）或 CLI `knowledge relocate`；
14. 提交 old/new chunk、decision、note；
15. 服务层校验新 chunk 属于新 document 且非 stale；
16. accepted → 插入 `knowledge_evidence`（新证据，stance 继承）+ 写 review 行 + `audit_log action=knowledge.relocate` + 清除 `stale`；
17. rejected/needs_more → 保持 stale，记录原因，不修改证据。

**B 批进入条件**：本表与流程设计冻结；实现与迁移 021 同批完成。**在此之前不得启动 B 批的知识重定位功能。**

### 4.5 研究域（既有，保留）

`claims`（report_id→research_reports）、`conclusions` + `conclusion_revisions`、`hypotheses/questions/topics/observations/selections` 继续使用；v2 只补 `knowledge_units.chunk_id` 链接与 stale 机制。

---

## 5. 运营域

### 5.1 `task_runs`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | uuid PK | |
| task_type | text | CHECK in ('ingest','parse','extract','index','research','produce','backup','reindex','verify') |
| status | text | queued/running/succeeded/partial/failed/canceled/needs_review |
| idempotency_key | text UNIQUE | `type:business_key:input_sha256` |
| input | jsonb | 输入引用（ids/paths），不存大文件 |
| output | jsonb | 输出引用（ids/统计） |
| parent_task_id | uuid NULL | FK task_runs(id) |
| attempts | integer default 0 | |
| max_attempts | integer default 3 | |
| error_class/error_message_redacted | text | |
| cost_usd | numeric(12,6) default 0 | 汇总 model_calls |
| created_by | text | |
| created_at/started_at/finished_at/heartbeat_at | timestamptz | |

索引：`(status, created_at)`、`(task_type, status)`。

### 5.2 `task_profiles`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | uuid PK | |
| task_type | text NOT NULL | 与 task_runs.task_type 对齐 |
| provider | text NOT NULL | deepseek/... |
| model | text NOT NULL | |
| params | jsonb NOT NULL | temperature/max_tokens/response_schema |
| prompt_key | text NULL | 关联 prompt_keys |
| max_cost_usd | numeric(12,6) NULL | 单次任务预算上限 |
| timeout_ms | integer | |
| active | boolean | |
| created_at/updated_at | timestamptz | |

约束：`UNIQUE(task_type, provider, model, active=true)`（部分唯一索引）。

### 5.3 `model_calls` 扩展

新增：`task_id uuid NULL FK task_runs(id)`、`budget_reservation_id uuid NULL FK budget_reservations(id)`。
预算流程：`model.call` 前按 profile.max_cost_usd 预留 → 调用 → settle actual；超限返回 `budget_blocked`（既有 call_status），不发起外部请求。

### 5.4 审计

`audit_log` 既有（actor/action/entity/entity_id/detail）。v2 扩展动作命名：
`source.register`、`source_file.attach`、`parse.enqueue`、`parse.persist`、`review.decide`、
`extract.run`、`index.refresh`、`task.transition`、`api.request`（仅写操作）、`backup.run`。
写审计统一在服务层完成，数据库触发器只保留既有审核状态守卫。

---

## 6. 枚举与约束变更

| 对象 | 变更 |
|---|---|
| `documents.parser` CHECK | 增加 `pymupdf`/`pdfplumber`（当前仅 mineru/docling/manual） |
| `documents.status` CHECK | 增加 `needs_review` |
| `chunks.kind` CHECK | **保持不变**（兼容）；`obj_type` 为新维度 |
| 新表枚举 | `parsing_runs.status`、`review_items.status`、`task_runs.status/task_type`、`source_files.role`、`source_external_ids.scheme` 用 text+CHECK（不入 pg enum，降低迁移成本） |
| 索引/约束 | `source_external_ids(scheme,normalized_value)` UNIQUE；`source_files(sha256)` UNIQUE；**`source_files(id,sha256)` UNIQUE**；`documents(source_file_id,version)` UNIQUE；`documents(file_sha256) WHERE is_current` UNIQUE；`documents(source_file_id) WHERE is_current AND source_file_id IS NOT NULL` UNIQUE；`documents(parsing_run_id)` UNIQUE；`documents` 复合外键 `(source_file_id,file_sha256)→source_files(id,sha256)`；`CHECK(source_file_id IS NULL OR file_sha256 IS NOT NULL)`；`review_items(stable_id)` UNIQUE；`knowledge_evidence_reviews(knowledge_unit_id, reviewed_at)`；`chunks(document_id, ordinal)` 既有；`chunks.embedding` HNSW（迁移 022）；`knowledge_units(chunk_id)` |
| 定时/一致性 | 无新触发器；一致性由服务层+校验任务保证 |

---

## 7. 现有表兼容性评估（不重建）

| 表 | 兼容性 | 处理 |
|---|---|---|
| `sources` | 兼容 | 加 2 列；`file_path` legacy |
| `documents` | 需改 CHECK + 加列 + 约束替换（复合 FK / current 粒度 / version 粒度） | 迁移 020（约束生命周期见 §9） |
| `chunks` | 加列，不动既有列 | 迁移 020 |
| `knowledge_units` | 加列 | 迁移 021 |
| `knowledge_evidence` | 兼容（chunk_id 已存在） | 直接使用 |
| `relations` | 兼容 | 直接使用 |
| `model_calls`/`budget_*`/`prompt_versions` | 兼容 | 迁移 023 加 2 列 |
| `extraction_runs` | 兼容 | 迁移 023 加 `task_id` |
| `assets/asset_usages` | 无关 | 保持原样（视频脚本域） |
| 研究域表 | 兼容 | 保持 |

**结论**：v2 不需要重建任何现有表；全部为加列/加表/改 CHECK。

---

## 8. 数据完整性与不变量

18. `source_files.sha256` 全局唯一；blob 与行必须 1:1（一致性校验：导入后、恢复后、定期巡检）。
   `documents.file_sha256` 必须等于其 `source_file_id` 对应 source_files.sha256（**复合外键强制；仅限 source_file_id 非空行**）。`source_file_id IS NULL` 仅作为 020 前历史兼容，不享受该数据库级保证；020 后新写入必须非空，禁止 NULL 的数据库约束当前未实施（见 §2.3.1）。
19. `documents` 同一 `source_file_id` 至多一个 `is_current=true`（部分唯一索引）。
20. `documents.parsing_run_id` 唯一；current 粒度按 source_file（见 §3.2）。
21. `chunks.ranges` 每段满足 `0 ≤ start < end`，且 `join(page_text[s:e]) == text`（服务层校验）。
22. `review_items.stable_id` 由内容哈希生成，重复解析不新增。
23. `knowledge_units` 证据锚点必须存在（chunk 未删除）或显式 stale。
24. `approved` 状态的知识单元/结论不可物理删除；只能 revision/rejected。
25. `model_calls` 必须关联 task_id 或明确的直接调用 actor（审计）。


---

## 9. 约束生命周期表（018 / 019 / 020 / 023）

> 目的：明确同一约束在 018、019、020、023 之间的创建、删除、恢复时点，避免重复 DROP、错误恢复或"假成功"。
> 所有 DROP 使用 `IF EXISTS`；所有 CREATE 前用 `DO $$` 检查对象是否存在；回滚前做数据预检，失败即中止（不静默通过）。

### 9.1 生命周期

| # | 对象（名称/类型） | 创建 | 删除/替换 | 恢复（020 回滚） | 依赖与说明 |
|---|---|---|---|---|---|
| C1 | `documents_file_sha256_unique`（UNIQUE 约束，018） | 018 | 019 可手工删除；020 正向 `DROP CONSTRAINT IF EXISTS` | 预检"无重复非空 file_sha256"后 `ADD CONSTRAINT`；若重复→中止 | 018 迁移文件不可改；019 仅适用于 020 之前的状态 |
| C2 | `documents_one_current_idx`（UNIQUE INDEX，015） | 015 | 020 `DROP INDEX IF EXISTS` | 预检"每 source 至多 1 current"后重建；失败→中止 | 被 C6（per-file current）替代 |
| C3 | `documents_version_unique`（UNIQUE 约束，015） | 015 | 020 `DROP CONSTRAINT IF EXISTS` | 预检"每 source 至多 1 行同 version"后重建 | 被 C7（per-file version）替代 |
| C4 | `source_files_id_sha256_unique`（UNIQUE，020） | 020 | 020 回滚 `DROP CONSTRAINT IF EXISTS` | — | 复合外键 C5 的目标 |
| C5 | `documents_source_file_hash_fkey`（复合 FK，020） | 020（**依赖 C4**；与 023 无直接依赖） | 020 回滚 `DROP CONSTRAINT IF EXISTS` | — | 强制 file_sha256 = source_files.sha256；020 对 023 的依赖仅来自 C11 |
| C6 | `documents_one_current_per_file_idx`（UNIQUE INDEX，020） | 020 | 020 回滚 `DROP INDEX IF EXISTS` | — | per source_file current 唯一 |
| C7 | `documents_version_per_file_unique`（UNIQUE，020） | 020 | 020 回滚 `DROP CONSTRAINT IF EXISTS` | — | per source_file 版本唯一 |
| C8 | `documents_file_sha256_current_uidx`（UNIQUE INDEX，020） | 020 | 020 回滚 `DROP INDEX IF EXISTS` | — | **派生的哈希 current 守卫，不是 source 级 current 规则**；因 `source_files.sha256` 全局唯一，与 C6 对当前版本等价，作为额外保护 |
| C9 | `documents_source_file_id_fkey`（FK→source_files.id，020） | 020 | 020 回滚 DROP | — | 归属外键 |
| C10 | `documents_source_file_id_check`（CHECK 020） | 020 | 020 回滚 DROP | — | source_file_id 非空则 file_sha256 非空 |
| C11 | `parsing_runs.task_id`（FK→task_runs.id，020） | 020（**依赖 023**） | 020 回滚先 DROP 该 FK | — | 020 必须在 023 之后应用；回滚 020 先于 023 |
| C12 | `task_runs` / `task_profiles`（表，023） | 023 | 020 回滚不得删除 | — | 023 先建；020 依赖其存在 |

### 9.2 正向顺序与回滚顺序

- **正向：023（C12）→ 020（C4–C11；020 内部先建 source_files 相关约束，再建 documents 约束）**；
- **回滚：020（先 C11/C10/C9/C8/C7/C6/C5/C4，再恢复 C1–C3 时按预检）→ 023（DROP C12 前确认无引用）**；
- 020 回滚不得删除 `task_runs`/`task_profiles`（023 负责）；
- **019 的适用前提**：`schema_migrations` 中没有 020 记录，且 `documents_file_sha256_unique` 仍存在；执行器必须在调用 019 前断言这两个条件，任一不满足即拒绝执行。
- 020 应用后，018 的约束已由 020 精确替代，**不得再执行 019**；`019_rollback_018.sql` 的 `IF NOT EXISTS` 只会输出 NOTICE 并 no-op，**NOTICE 不是成功证明**，操作者不得据此判定恢复完成。
- **020 回滚的执行前提**：先核对 C1–C12 中属于 020 的对象是否处于预期状态；若对象缺失/半套存在，回滚器必须中止并报告，不能仅靠 `IF EXISTS` 跳过。`IF EXISTS` 只用于可重试幂等，不作为成功判据。

### 9.3 防假成功规则

1. 每个迁移末尾校验目标对象存在/不存在（`to_regclass`/`pg_constraint` 查询），不符则 RAISE EXCEPTION 回滚整个迁移；
2. 回滚脚本同样校验；恢复 C1/C2/C3 前必须通过数据预检，否则中止；
3. 迁移记录（`schema_migrations`）不因回滚删除；020 回滚后若需重放，按既有手工流程处理；
4. 迁移预检：若 `documents` 存在无法回填 `source_file_id` 的行 → 020 中止，输出行数与原因。
