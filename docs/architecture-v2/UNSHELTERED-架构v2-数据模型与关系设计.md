# UNSHELTERED 总体架构 v2 · 数据模型与关系设计

> 阶段：G1｜设计冻结　基线：`cea8be6`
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
**不改用 `assets`**：现有 `assets` 是视频脚本资产（`asset_usages.script_id`），与原始资料无关（差异见评审报告）。

#### 2.3.1 `source_files.sha256` 与 `documents.file_sha256` 的语义关系

两者**不是重复字段**，职责不同：

| 字段 | 所属 | 语义 | 唯一性 | 写入者 |
|---|---|---|---|---|
| `source_files.sha256` | Raw 层 | **原始文件字节**的内容哈希（权威内容身份） | **全局唯一**（同一文件只存一份 blob） | ingest 服务 |
| `documents.file_sha256` | Structured 层 | 该解析版本**所依据的输入文件哈希**；是 source_files.sha256 的引用副本（反规范化，便于不 join 查询与完整性校验） | **不全局唯一**（同一文件可有多解析版本）；改为「同一 source_file 仅一个 current 版本」的部分唯一索引 | parse 服务（取自 source_files.sha256，禁止自行计算成不同值） |

引用关系：`documents.source_file_id → source_files.id`；`documents.file_sha256` 必须等于所引用 source_files.sha256（由 parse.persist 校验，失败则拒绝入库）。

**与迁移 018 的关系（显式整改）**：
- 迁移 018 建立了 `documents_file_sha256_unique UNIQUE(file_sha256)`；该约束在"一份文件多解析版本"模型下会阻塞历史版本。
- 迁移 020 **不是简单删除约束**，而是替换为更精确的约束：
  1. `documents(source_file_id, version)` UNIQUE（版本唯一）；
  2. `documents(file_sha256) WHERE is_current` 部分唯一索引（同一文件只有一个当前版本）；
  3. 保留 `documents.file_sha256 ~ '^[0-9a-f]{64}$'` 校验。
- 理由：保留"当前版本与文件哈希一一对应"的完整性意图，同时允许历史版本；迁移与回滚均需单独审批。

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

**唯一约束调整（迁移 020）**：用 `UNIQUE(source_file_id, version)` + `UNIQUE(file_sha256) WHERE is_current` 替换 018 的 `UNIQUE(file_sha256)`；理由见 §2.3.1。
既有 `UNIQUE(source_id, version)` 保留（约束更严，与 `source_file_id` 版本约束兼容）。

扩展 CHECK：
- `parser` 允许 `'pymupdf','pdfplumber','docling','manual','mineru'`（迁移需替换旧 CHECK）；
- `status` 增加 `'needs_review'`。

保留：version（同 source_file 内递增）、is_current（同 source 的当前版本，唯一部分索引）、file_sha256、page_count、language、access。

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

1. 每条 knowledge_unit 至少 1 条 `knowledge_evidence`（stance ∈ supports/refutes/context），指向 chunk（优先）或 locator+quote；
2. `relations` 仅表达知识对象之间关系，必须经服务层校验两端存在且未 deleted；
3. 证据冲突：同一 statement 存在 supports 与 refutes → `evidence_status='disputed'`（既有枚举）；
4. 重解析：旧 document 保留；knowledge_units 引用旧 chunk 不受影响，但 `stale=true`；人工复核后 `stale=false` 并记录新 chunk；
5. 合并：`merged_into` 指向保留单元，被合并单元 `deleted_at` 置位（软删），禁止物理删除。

### 4.4 stale 证据重定位（B 批启动前必须补齐）

**触发**：同一 source_file 产生新 document 版本并成为 current 时，引用旧 document/chunk 的 knowledge_units 标记 `stale=true`，`stale_reason` 记录 `old_document_id/old_chunk_id`。

**原则**：
1. **禁止自动替换**：不得把旧证据静默改指向新 chunk；
2. **独立复核接口**：知识证据复核不复用解析的 `review_items`（后者面向解析异常）；
3. 复核通过后**追加**新证据行，旧证据保留，形成可追溯的替换链。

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
1. `POST /api/v1/knowledge/{id}/evidence-relocation`（reviewer）或 CLI `knowledge relocate`；
2. 提交 old/new chunk、decision、note；
3. 服务层校验新 chunk 属于新 document 且非 stale；
4. accepted → 插入 `knowledge_evidence`（新证据，stance 继承）+ 写 review 行 + `audit_log action=knowledge.relocate` + 清除 `stale`；
5. rejected/needs_more → 保持 stale，记录原因，不修改证据。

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
| 索引 | `source_external_ids(scheme,normalized_value)` UNIQUE；`source_files(sha256)` UNIQUE；`documents(source_file_id,version)` UNIQUE；`documents(file_sha256) WHERE is_current` UNIQUE（替换 018 的全局唯一）；`documents(parsing_run_id)` UNIQUE；`review_items(stable_id)` UNIQUE；`knowledge_evidence_reviews(knowledge_unit_id, reviewed_at)`；`chunks(document_id, ordinal)` 既有；`chunks.embedding` HNSW（迁移 022）；`knowledge_units(chunk_id)` |
| 定时/一致性 | 无新触发器；一致性由服务层+校验任务保证 |

---

## 7. 现有表兼容性评估（不重建）

| 表 | 兼容性 | 处理 |
|---|---|---|
| `sources` | 兼容 | 加 2 列；`file_path` legacy |
| `documents` | 需改 CHECK + 加列 | 迁移 020 |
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

1. `source_files.sha256` 全局唯一；blob 与行必须 1:1（一致性校验：导入后、恢复后、定期巡检）。
   `documents.file_sha256` 必须等于其 `source_file_id` 对应 source_files.sha256。
2. `documents.parsing_run_id` 唯一；同一 source 至多一个 `is_current=true`（部分唯一索引）。
3. `chunks.ranges` 每段满足 `0 ≤ start < end`，且 `join(page_text[s:e]) == text`（服务层校验）。
4. `review_items.stable_id` 由内容哈希生成，重复解析不新增。
5. `knowledge_units` 证据锚点必须存在（chunk 未删除）或显式 stale。
6. `approved` 状态的知识单元/结论不可物理删除；只能 revision/rejected。
7. `model_calls` 必须关联 task_id 或明确的直接调用 actor（审计）。
