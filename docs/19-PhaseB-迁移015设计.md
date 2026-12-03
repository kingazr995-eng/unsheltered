# 阶段 B · 迁移 015 设计（v2 · 按最终审批修订）

> **文档版本：v2**（v1 → v2 按 2026-12-03 审批意见修订）
> **状态：设计草案，未执行。** 未创建 `migrations/015`、未执行 DDL、未修改数据库对象、
> 未写业务代码、未写入持久库。
>
> **本文件的所有"设计"不等于"已实现"。** 文末 §16 列出全部尚未实现的项（权限隔离、审计写入、
> 删除控制、来源失效提示），请勿把设计读成能力。
>
> 判断依据：2026-12-03 14:35 前后对持久库（PG 16.2 / 31 表 / 14 迁移）的只读查询。

---

## 0. 修订记录（v1 → v2）

| # | 审批意见 | 本版处理 |
|---|---|---|
| 1 | 批准审核触发器修正，补充规则与主体隔离说明 | §8 重写：合法状态转换表、签名不可覆盖、**明确 `reviewed_by` 不能证明真人**、主体隔离设计（含 v1 不可行的声明） |
| 2 | 不批准给 `selections`/`reports`/`scripts` 加统一 DELETE 触发器 | §9 改为**三表分别策略**，本阶段不改这三张表 |
| 3 | 不批准永久 1:1，改为 1→N | 新增 `extraction_run_calls`；`extraction_runs` 移除 `model_call_request_id`；§7 SQL 与 §4 ER 同步 |
| 4 | 批准 chunks 不可变 | §10 明确：新版本产生新 chunks，旧版/哈希/页码全部保留 |
| 5 | 批准不级联，但必须能查询受影响知识 | §11：新增视图 `v_affected_knowledge_by_source_status` + 查询口径 |
| 6 | 重新检查 ER/外键/唯一/CHECK/索引/触发器 | §4—§7 全部重算，数量见 §7.12 |
| 7 | 交付物与审批边界 | §12—§17；文末"未执行清单" |

---

## 1. 迁移编号核验（不假定）

`[DB]` `SELECT count(*), max(version) FROM schema_migrations` → **14 条，最大 014**。
`[CMD]` `migrations/*.sql` → 14 个文件，编号连续。

**结论**：下一个编号确为 **015**，文件名 `015_research_pipeline.sql`。
实施前需再核验一次（编号以 `schema_migrations` 实际最大值为准）。

---

## 2. 当前结构与主体核对（只读实测）

### 2.1 复用表关键列

| 表 | 关键列 |
|---|---|
| `sources` | `id, kind, title, authors[], year, page_count, language, file_path, discipline[], access, metadata, deleted_at`；**无 status** |
| `knowledge_units` | `id, code, kind, statement, source_id, locator, quote, discipline[], provenance, review_state, reviewed_by, reviewed_at, deleted_at` |
| `relations` | `from_unit, to_unit, kind, note, provenance, evidence_status`（卡片↔卡片） |
| `claims` | `report_id, statement, claim_level, unit_id`（报告断言） |
| `prompt_versions` | `id, prompt_key, version, body, body_sha256, params` |
| `model_calls` | `request_id, status, cost_estimated, price_version…`（30 列） |

枚举：`review_state = draft/ai_extracted/reviewed/approved/rejected`；
`provenance = human/ai/imported`；`access_level = public/internal/private/restricted`。

### 2.2 数据库主体现状（决定"审核隔离"能否落地）

`[DB] SELECT rolname, rolsuper FROM pg_roles` → 只有 `postgres`（superuser, login）与内建角色。
`[DB] SELECT current_user` → **`postgres`（superuser）**。

**结论：当前应用以超级用户连接，任何"数据库层主体隔离"都尚未存在。**
§8 的隔离设计全部是**待实现**，且 v1 可能无法实施——这会被明确记录为安全限制。

### 2.3 阻塞项（v1 发现，v2 保留）

现有 `forbid_ai_auto_approval` 的规则是 `provenance='ai' AND review_state='approved'` → 拒绝，
**在 INSERT 与 UPDATE 上都触发**。实测：AI 卡片插入为 `ai_extracted` 成功，但人工把它改成
`approved` **被拦**。阶段 C 的审核链路在当前库中走不通，必须由 015 修正（已获批准）。

---

## 3. 设计范围

**新增 5 张表**：`documents`、`chunks`、`extraction_runs`、`extraction_run_calls`、`knowledge_evidence`。
**修改 1 张现有表**：`sources` 增加 `status` 列（不动其它字段）。
**新增 1 个视图**：受影响知识查询。
**替换 1 个触发器函数**：审核守卫。

**不做**：向量/BM25/Reranker、自动重试、预算、删除执行系统、真实数据迁移。

---

## 4. ER 图（含 extraction_run_calls）

```
┌──────────────┐
│   sources    │  + status: active / withdrawn / archived
└──────┬───────┘
       │ 1:N（版本）
┌──────▼───────┐     is_current 唯一；version 递增
│  documents   │     status: pending / parsed / partial / failed
│ file_sha256  │     parser / parser_version / page_count
└──────┬───────┘
       │ 1:N
┌──────▼───────┐     不可变；ordinal 有序；parent_chunk_id 自引用
│   chunks     │     page_start/page_end、char_start/char_end、heading、locator
└──┬────────┬──┘
   │        │
   │ 1:N    │ 1:N
   │        │
   │   ┌────▼──────────────────┐     1:N      ┌──────────────────────┐
   │   │ extraction_runs       │────────────►│ extraction_run_calls  │
   │   │ status/counts         │             │ call_order / purpose  │
   │   └────▲──────────────────┘             │ chunk 范围 / status   │
   │        │ 1:N                            └──────────┬───────────┘
   │        │                                            │ N:1
   │        │                                            ▼
   │        │                                   ┌──────────────────┐
   │        │                                   │   model_calls    │（已有）
   │        │                                   └──────────────────┘
   │        │
┌──▼────────▼────────┐    N:1 knowledge_units（已有）
│ knowledge_evidence │    每行 = 一条证据（chunk + stance + locator + quote）
└────────────────────┘
```

**关系要点**：
- 一个 `extraction_run` 可以关联 **多个** `model_calls`（章节分批）；
- 一个 `model_call` 只属于**一个** `extraction_run`（`UNIQUE(model_call_request_id)`）；
- 一条 `knowledge_evidence` 可以指向产生它的那次调用（`extraction_run_id`，可空）。

---

## 5. 表结构设计（5 张新表 + 1 列 + 1 视图）

### 5.1 `documents`

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | uuid PK | `gen_random_uuid()` |
| source_id | uuid NOT NULL | FK→sources，RESTRICT |
| version | integer NOT NULL | ≥1 |
| is_current | boolean NOT NULL | 部分唯一索引保证每 source 仅一个 true |
| kind | text NOT NULL | `pdf/epub/ocr/manual` |
| parser | text NOT NULL | `mineru/docling/manual` |
| parser_version | text | 解析器版本，升级后仍可区分 |
| file_sha256 | char(64) | 被解析文件的哈希（可空=手工录入） |
| page_count | integer | `>0`；`parsed/partial` 必填 |
| language | text | `zh/en/bo/other` |
| status | text | `pending/parsed/partial/failed`；`failed` 必须有 parse_error |
| parse_error | text | 失败原因（脱敏） |
| access | access_level | 默认 internal |
| created_at / updated_at | timestamptz | |

**为什么不用"一个 source 一个 document"**：解析器/OCR/分段策略升级会产生不同结果，
必须能并存并追溯（§10）。

### 5.2 `chunks`

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | uuid PK | |
| document_id | uuid NOT NULL | FK→documents RESTRICT |
| ordinal | integer NOT NULL | ≥0；`UNIQUE(document_id, ordinal)` |
| parent_chunk_id | uuid | 自引用，RESTRICT（章节树） |
| kind | text | `chapter/section/paragraph` |
| heading | text | 章节标题（可空） |
| body | text NOT NULL | 非空 |
| char_start / char_end | integer | 解析后文本内的偏移；`char_end > char_start` |
| page_start | integer NOT NULL | ≥1（原始书页） |
| page_end | integer | ≥ page_start |
| locator | text NOT NULL | 与 `knowledge_units.locator` **同一正则** |
| checksum | char(64) | 正文哈希（可空=手工） |
| created_at | timestamptz | |

**不可变**：`forbid_update` + `forbid_hard_delete`（§10）。

### 5.3 `extraction_runs`（批次，不含 model_call 直连）

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | uuid PK | |
| document_id | uuid NOT NULL | FK→documents RESTRICT |
| prompt_version_id | uuid | FK→prompt_versions RESTRICT（可空=手工） |
| status | text | `running/succeeded/partial/failed` |
| candidates_emitted | integer | ≥0 |
| candidates_kept | integer | ≤ emitted |
| calls_total | integer | ≥0，冗余计数便于汇总 |
| calls_succeeded | integer | ≤ calls_total |
| error_class / error_message_redacted | text | `failed` 必须有 error_class |
| started_at / finished_at | timestamptz | `running ⇔ finished_at IS NULL` |
| created_by | text NOT NULL | 发起者（主体） |

**状态语义**：`succeeded` 要求 `candidates_kept ≥ 1`；`partial` 表示部分调用失败或部分候选被拒；
`failed` 表示没有任何可用候选。

### 5.4 `extraction_run_calls`（1 run → N calls）

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | uuid PK | |
| extraction_run_id | uuid NOT NULL | FK→extraction_runs RESTRICT |
| model_call_request_id | uuid NOT NULL | FK→model_calls(request_id) RESTRICT；**UNIQUE** |
| call_order | integer NOT NULL | ≥1；`UNIQUE(run_id, call_order)` |
| purpose | text | `extract/verify/summarize` |
| chunk_seq_start / chunk_seq_end | integer | 本次调用覆盖的 chunk ordinal 范围（可空） |
| status | text | `succeeded/failed/unknown`（本表只记录已发生的调用） |
| result_unit_count | integer | ≥0，本次产出候选数 |
| error_class | text | `failed/unknown` 必填 |
| created_at | timestamptz | |

**为什么用关联表而不是单列**：支持章节分批、部分失败、单批重试（新 `call_order`）、
按批汇总（`extraction_runs.calls_total/calls_succeeded` 由应用在收尾时写入）。

### 5.5 `knowledge_evidence`

| 列 | 类型 | 约束/说明 |
|---|---|---|
| id | uuid PK | |
| knowledge_unit_id | uuid NOT NULL | FK→knowledge_units RESTRICT |
| chunk_id | uuid NOT NULL | FK→chunks RESTRICT |
| stance | text | `supports/refutes/context` |
| locator | text NOT NULL | 同正则（精确到页） |
| quote | text | ≤200 字 |
| extraction_run_id | uuid | FK→extraction_runs RESTRICT（可空=人工补证据） |
| created_at | timestamptz | |

**不可变 + 不可删**：`UNIQUE(knowledge_unit_id, chunk_id, stance)`。

### 5.6 `sources.status`（新增列）

`active / withdrawn / archived`，默认 `active`；与 `deleted_at` 语义分开（§11、§9）。

### 5.7 视图 `v_affected_knowledge_by_source_status`

列出"引用了非 active 来源"的知识卡片与研究报告，供人工复核（§11）。

---

## 6. 十五个问题的回答（v2 更新）

**Q1 书 / source / document 版本**：`sources` 是身份（去重靠 `sources_dedupe_idx`）；
`documents` 是"某次解析的结果"，`(source_id, version)` 唯一，`is_current` 标当前版本。

**Q2 解析产物 ↔ 原始文件 / 版本**：`documents.file_sha256` 绑定被解析文件的内容；
`parser`/`parser_version` 记录工具与版本；正文仍在 NAS（`sources.file_path`），库内只存元数据与片段。

**Q3 章节 / 段落 / chunk**：`chunks.ordinal` 表达顺序，`parent_chunk_id` 表达层级，
`kind` 区分 chapter/section/paragraph。**不另建章节表**——章节也是一个 chunk。

**Q4 页码 / 标题 / 位置 / locator**：见 §5.2 表；`locator` 与 `knowledge_units.locator` 同一正则，
保证全套引文词法一致。

**Q5 extraction_runs ↔ model_calls**：**1:N，经 `extraction_run_calls`**。
第一版即使只调一次，也走关联表——避免将来迁移关系。

**Q6 区分解析失败 / 提取失败 / 部分成功 / 完整成功**：

| 层 | 字段 | 判据 |
|---|---|---|
| 解析 | `documents.status` | `partial`=有页失败但产出可用；`failed`=必须有 `parse_error` |
| 提取（批次） | `extraction_runs.status` + `calls_total/calls_succeeded` | `partial`=部分调用失败或部分候选被拒；`failed`=无可用候选 |
| 提取（单次） | `extraction_run_calls.status` | 每次调用独立成败，支持单独重试（新增 `call_order`） |

**Q7 一个候选 ↔ 多个 chunk**：`knowledge_evidence` 多行。

**Q8 一个 unit ↔ 多个证据**：1:N，`UNIQUE(unit, chunk, stance)` 防重复。

**Q9 接入审核状态机**：沿用五态，见 §8 的合法转换表。

**Q10 确认 / 拒绝 / 退回**：`UPDATE` 状态 + 签名，全部经 `knowledge_units_state_log` 写审计。

**Q11 重新解析保留历史**：新 `documents.version`；旧版 `is_current=false`；旧 chunks 不变；
旧 `extraction_runs` / `knowledge_evidence` 仍指向旧 chunk。

**Q12 来源失效**：不级联。可查询（§11），下游必须识别 `sources.status`，人工复核后决定。

**Q13 约束清单**：见 §7.12 的统计与 §7 的 SQL。

**Q14 防 AI 未审入库**：三层（创建即审被禁、进已审需签名、审计留痕）+
**主体隔离（待实现，见 §8）**。

**Q15 历史可追溯**：unit → evidence → chunk（页码）→ document（版本/parser/sha256）→ source；
另可沿 `extraction_run_calls` → `model_calls` → `provider_usage` 追到花费。

---

## 7. 迁移 SQL 草案（v2）

> **实施后注记**：本草案对应已落盘的 `migrations/015_research_pipeline.sql`
> （checksum `e98b0790…`）。复核发现的 **M1（AI 出生状态）**、**L1（报错文案）**、
> **TRUNCATE 洞** 不在 015 内，而是由后续 `migrations/017_review_guard_fixes.sql`
> 修正——见 §8.3.1、§8.3.2 与 §17 风险 #11。
> 回滚由 **维护脚本** `maintenance/rollback/016_rollback_015.sql` 承担：它**不是迁移**，
> 不在 `migrations/` 目录，普通 `migrate` 不扫描、不执行、不登记；必须手工 `psql -f` 执行。

> 文件：`migrations/015_research_pipeline.sql`（**草案，未创建**）

```sql
-- 015 · 第一条业务竖切：文档 / 片段 / 提取批次 / 调用关联 / 证据链
-- 依赖：003(sources, knowledge_units), 007(forbid_update/forbid_hard_delete/touch_updated_at),
--       011(model_calls, prompt_versions)

-- 7.1 来源状态
ALTER TABLE sources ADD COLUMN status text NOT NULL DEFAULT 'active'
    CHECK (status IN ('active','withdrawn','archived'));
COMMENT ON COLUMN sources.status IS
  'active=在用；withdrawn=撤回（不再引用，历史保留）；archived=归档。与 deleted_at 不同：后者是逻辑删除。';
CREATE INDEX sources_status_idx ON sources (status) WHERE status <> 'active';

-- 7.2 文档版本
CREATE TABLE documents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id      uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    version        integer NOT NULL CHECK (version >= 1),
    is_current     boolean NOT NULL DEFAULT true,
    kind           text NOT NULL CHECK (kind IN ('pdf','epub','ocr','manual')),
    parser         text NOT NULL CHECK (parser IN ('mineru','docling','manual')),
    parser_version text,
    file_sha256    char(64) CHECK (file_sha256 IS NULL OR file_sha256 ~ '^[0-9a-f]{64}$'),
    page_count     integer CHECK (page_count IS NULL OR page_count > 0),
    language       text NOT NULL DEFAULT 'zh' CHECK (language IN ('zh','en','bo','other')),
    status         text NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending','parsed','partial','failed')),
    parse_error    text,
    access         access_level NOT NULL DEFAULT 'internal',
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT documents_version_unique UNIQUE (source_id, version),
    CONSTRAINT documents_failed_needs_error CHECK (status <> 'failed' OR parse_error IS NOT NULL),
    CONSTRAINT documents_parsed_needs_pages CHECK (status NOT IN ('parsed','partial') OR page_count IS NOT NULL)
);
CREATE UNIQUE INDEX documents_one_current_idx ON documents (source_id) WHERE is_current;

-- 7.3 片段（不可变）
CREATE TABLE chunks (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    ordinal         integer NOT NULL CHECK (ordinal >= 0),
    parent_chunk_id uuid REFERENCES chunks(id) ON DELETE RESTRICT,
    kind            text NOT NULL CHECK (kind IN ('chapter','section','paragraph')),
    heading         text,
    body            text NOT NULL CHECK (length(btrim(body)) > 0),
    char_start      integer CHECK (char_start IS NULL OR char_start >= 0),
    char_end        integer CHECK (char_end IS NULL OR char_end >= 0),
    page_start      integer NOT NULL CHECK (page_start >= 1),
    page_end        integer CHECK (page_end IS NULL OR page_end >= page_start),
    locator         text NOT NULL CHECK (locator ~ '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$'),
    checksum        char(64) CHECK (checksum IS NULL OR checksum ~ '^[0-9a-f]{64}$'),
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chunks_ordinal_unique UNIQUE (document_id, ordinal),
    CONSTRAINT chunks_char_range_valid CHECK (char_end IS NULL OR char_start IS NULL OR char_end > char_start),
    CONSTRAINT chunks_paragraph_needs_offset CHECK (kind <> 'paragraph' OR char_start IS NOT NULL)
);
CREATE INDEX chunks_document_idx ON chunks (document_id, ordinal);
CREATE INDEX chunks_parent_idx   ON chunks (parent_chunk_id);
CREATE INDEX chunks_pages_idx    ON chunks (page_start, page_end);

-- 7.4 提取批次
CREATE TABLE extraction_runs (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id            uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    prompt_version_id      uuid REFERENCES prompt_versions(id) ON DELETE RESTRICT,
    status                 text NOT NULL DEFAULT 'running'
                           CHECK (status IN ('running','succeeded','partial','failed')),
    candidates_emitted     integer NOT NULL DEFAULT 0 CHECK (candidates_emitted >= 0),
    candidates_kept        integer NOT NULL DEFAULT 0 CHECK (candidates_kept >= 0),
    calls_total            integer NOT NULL DEFAULT 0 CHECK (calls_total >= 0),
    calls_succeeded        integer NOT NULL DEFAULT 0 CHECK (calls_succeeded >= 0),
    error_class            text,
    error_message_redacted text,
    started_at             timestamptz NOT NULL DEFAULT now(),
    finished_at            timestamptz,
    created_by             text NOT NULL CHECK (length(btrim(created_by)) > 0),
    CONSTRAINT runs_terminal_iff_finished CHECK ((status = 'running') = (finished_at IS NULL)),
    CONSTRAINT runs_failed_needs_class    CHECK (status <> 'failed' OR error_class IS NOT NULL),
    CONSTRAINT runs_kept_le_emitted        CHECK (candidates_kept <= candidates_emitted),
    CONSTRAINT runs_calls_ok              CHECK (calls_succeeded <= calls_total),
    CONSTRAINT runs_success_needs_candidates CHECK (status <> 'succeeded' OR candidates_kept >= 1)
);
CREATE INDEX extraction_runs_document_idx ON extraction_runs (document_id);
CREATE INDEX extraction_runs_running_idx  ON extraction_runs (status) WHERE status = 'running';

-- 7.5 批次 ↔ 调用（1:N）
CREATE TABLE extraction_run_calls (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    extraction_run_id     uuid NOT NULL REFERENCES extraction_runs(id) ON DELETE RESTRICT,
    model_call_request_id uuid NOT NULL REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    call_order            integer NOT NULL CHECK (call_order >= 1),
    purpose               text NOT NULL DEFAULT 'extract'
                          CHECK (purpose IN ('extract','verify','summarize')),
    chunk_seq_start       integer CHECK (chunk_seq_start IS NULL OR chunk_seq_start >= 0),
    chunk_seq_end         integer CHECK (chunk_seq_end IS NULL OR chunk_seq_end >= 0),
    status                text NOT NULL CHECK (status IN ('succeeded','failed','unknown')),
    result_unit_count     integer NOT NULL DEFAULT 0 CHECK (result_unit_count >= 0),
    error_class           text,
    created_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT run_calls_order_unique UNIQUE (extraction_run_id, call_order),
    CONSTRAINT run_calls_call_unique  UNIQUE (model_call_request_id),
    CONSTRAINT run_calls_range_valid  CHECK (chunk_seq_end IS NULL OR chunk_seq_start IS NULL
                                             OR chunk_seq_end >= chunk_seq_start),
    CONSTRAINT run_calls_error_needed CHECK (status = 'succeeded' OR error_class IS NOT NULL)
);
CREATE INDEX run_calls_run_idx ON extraction_run_calls (extraction_run_id, call_order);

-- 7.6 证据链
CREATE TABLE knowledge_evidence (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    knowledge_unit_id uuid NOT NULL REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    chunk_id          uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    stance            text NOT NULL CHECK (stance IN ('supports','refutes','context')),
    locator           text NOT NULL CHECK (locator ~ '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$'),
    quote             text CHECK (quote IS NULL OR length(quote) <= 200),
    extraction_run_id uuid REFERENCES extraction_runs(id) ON DELETE RESTRICT,
    created_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT evidence_unique UNIQUE (knowledge_unit_id, chunk_id, stance)
);
CREATE INDEX evidence_unit_idx  ON knowledge_evidence (knowledge_unit_id);
CREATE INDEX evidence_chunk_idx ON knowledge_evidence (chunk_id);
CREATE INDEX evidence_run_idx   ON knowledge_evidence (extraction_run_id);

-- 7.7 审核守卫（替换旧触发器）
DROP TRIGGER IF EXISTS knowledge_units_ai_approval_guard ON knowledge_units;
CREATE OR REPLACE FUNCTION guard_knowledge_review() RETURNS trigger AS $$
DECLARE
    allowed boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.provenance = 'ai' AND NEW.review_state IN ('reviewed','approved') THEN
            RAISE EXCEPTION 'AI 生成的知识不能直接以已审核状态创建：必须由人审核（reviewed_by）'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- 审核签名不许被清除
    IF (OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS NULL)
       OR (OLD.reviewed_at IS NOT NULL AND NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '审核签名不允许被清除' USING ERRCODE = 'check_violation';
    END IF;

    -- 已批准且状态不变时，不许改写签名（重新审核必须先回到 reviewed）
    IF OLD.review_state = 'approved' AND NEW.review_state = 'approved'
       AND (NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by
            OR NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at) THEN
        RAISE EXCEPTION '已批准记录的审核签名不可直接改写：请先退回 reviewed 再重新审核'
            USING ERRCODE = 'check_violation';
    END IF;

    -- 进入已审状态必须有签名（与 CHECK review_needs_reviewer 呼应）
    IF NEW.review_state IN ('reviewed','approved')
       AND (NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '进入已审核状态必须同时写入 reviewed_by 与 reviewed_at（人工签名）'
            USING ERRCODE = 'check_violation';
    END IF;

    -- 合法状态转换白名单
    IF NEW.review_state IS DISTINCT FROM OLD.review_state THEN
        allowed := (OLD.review_state, NEW.review_state) IN (
            ('draft','ai_extracted'),
            ('draft','reviewed'),
            ('ai_extracted','reviewed'),
            ('ai_extracted','rejected'),
            ('ai_extracted','draft'),
            ('reviewed','approved'),
            ('reviewed','rejected'),
            ('reviewed','draft'),
            ('approved','reviewed'),
            ('rejected','draft')
        );
        IF NOT allowed THEN
            RAISE EXCEPTION '非法的审核状态转换：% → %', OLD.review_state, NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER knowledge_units_review_guard
    BEFORE INSERT OR UPDATE ON knowledge_units FOR EACH ROW
    EXECUTE FUNCTION guard_knowledge_review();

-- 7.8 删除与不可变治理
CREATE TRIGGER documents_no_delete       BEFORE DELETE ON documents FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER chunks_no_delete          BEFORE DELETE ON chunks    FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER chunks_immutable          BEFORE UPDATE ON chunks    FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER extraction_runs_no_delete BEFORE DELETE ON extraction_runs FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER run_calls_no_delete       BEFORE DELETE ON extraction_run_calls FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER run_calls_immutable       BEFORE UPDATE ON extraction_run_calls FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER evidence_no_delete        BEFORE DELETE ON knowledge_evidence FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER evidence_immutable        BEFORE UPDATE ON knowledge_evidence FOR EACH ROW EXECUTE FUNCTION forbid_update();

-- 7.9 提取批次：只允许 running → 终态一次
CREATE OR REPLACE FUNCTION extraction_run_finalize_only() RETURNS trigger AS $$
BEGIN
    IF OLD.status <> 'running' THEN
        RAISE EXCEPTION '提取批次 % 已是终态（%），不允许修改', OLD.id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status = 'running' THEN
        RAISE EXCEPTION '不允许把终态改回 running' USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.document_id <> OLD.document_id
       OR NEW.prompt_version_id IS DISTINCT FROM OLD.prompt_version_id
       OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION '不允许修改提取批次的身份字段' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER extraction_runs_finalize BEFORE UPDATE ON extraction_runs
    FOR EACH ROW EXECUTE FUNCTION extraction_run_finalize_only();

-- 7.10 时间戳
CREATE TRIGGER documents_touch BEFORE UPDATE ON documents FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- 7.11 受影响知识视图（来源失效时人工复核用）
CREATE VIEW v_affected_knowledge_by_source_status AS
SELECT ku.id            AS knowledge_unit_id,
       ku.code          AS knowledge_unit_code,
       ku.statement     AS statement,
       ku.review_state  AS review_state,
       s.id             AS source_id,
       s.title          AS source_title,
       s.status         AS source_status,
       ku.updated_at    AS knowledge_updated_at
  FROM knowledge_units ku
  JOIN sources s ON s.id = ku.source_id
 WHERE s.status <> 'active' AND ku.deleted_at IS NULL;
```

### 7.12 对象统计（**实施后以实测为准**）

实施时在临时库实测（014 后 → 015 后），与设计时的估算有差异，以实测为准：

| 项 | 设计估算 | **实测增量** |
|---|---|---|
| 新表 | 5 | **+5**（31 → 36） |
| 新增列 | 1 | +1（`sources.status`） |
| 视图 | 1 | +1（1 → 2） |
| 外键 | 12 | **+10**（27 → 37） |
| CHECK 约束 | 27 | **+43**（116 → 159，含列级匿名 CHECK） |
| UNIQUE 约束 | 6 | **+5**（21 → 26；`documents_one_current_idx` 是唯一索引，不计入约束） |
| 索引 | 12 | **+22**（87 → 109，含唯一/外键隐式索引） |
| 触发器 | 11 | **净 +10**（37 → 47；新增 11、替换移除 1） |
| 枚举 | 0 | 0（20 → 20） |

> 估算偏差的原因是：设计时只数了显式对象，未计列级匿名 CHECK 与外键/唯一带来的隐式索引。

---

## 8. 审核主体隔离设计（**全部待实现**）

### 8.1 先承认一件事

数据库里的 `reviewed_by` 只是**一个字符串**。任何能以应用账号发起 `UPDATE` 的代码都能写它。
**它不能证明操作者是真人。** v1 的"AI 不能自审"实际只靠触发器挡住"创建即已审"，
挡住"AI 冒充人批准"这件事，数据库做不到。

### 8.2 设计（阶段 C 目标态）

| 主体 | 权限 |
|---|---|
| `unsheltered_ai`（抽取服务） | `SELECT` 基础表；`INSERT` `knowledge_units`（只能 `ai_extracted`）、`knowledge_evidence`、`extraction_runs`、`extraction_run_calls`；`UPDATE extraction_runs`（仅收尾）；**对 `knowledge_units` 无 UPDATE 权限** |
| `unsheltered_reviewer`（人工审核服务） | `SELECT`；`UPDATE (review_state, reviewed_by, reviewed_at)` ON `knowledge_units`（列级授权） |

```sql
-- 草案（阶段 C 实施，本阶段不执行）
CREATE ROLE unsheltered_ai LOGIN PASSWORD '...';
CREATE ROLE unsheltered_reviewer LOGIN PASSWORD '...';
GRANT USAGE ON SCHEMA public TO unsheltered_ai, unsheltered_reviewer;
GRANT SELECT, INSERT ON knowledge_units TO unsheltered_ai;         -- 无 UPDATE
GRANT SELECT, INSERT ON knowledge_evidence TO unsheltered_ai;
GRANT SELECT, INSERT, UPDATE ON extraction_runs TO unsheltered_ai;
GRANT SELECT, INSERT ON extraction_run_calls TO unsheltered_ai;
GRANT SELECT ON knowledge_units TO unsheltered_reviewer;
GRANT UPDATE (review_state, reviewed_by, reviewed_at) ON knowledge_units TO unsheltered_reviewer;
```

可选加强：对 `knowledge_units` 开 RLS，让 AI 角色只能 `INSERT` `provenance='ai' AND review_state='ai_extracted'` 的行。

### 8.3 v1 的真实状态（安全限制声明）

`[DB]` 现只有 `postgres` 超级用户，应用以其连接。**因此：**

- 本节的角色与授权**一条都没有实现**；
- 第一版若继续用超级用户连接，**AI 与人工在数据库层没有隔离**；
- 阶段 C 若不落地角色隔离，必须在验收报告与文档中保留这条安全限制，
  **不得宣称"数据库已实现 AI/人工身份隔离"**。

### 8.3.1 出生状态约束（M1，**由 017 强制**）

复核指出：015 的规则只拦"出生即已审"，于是 `provenance='ai'` 以 `draft` 插入后，
可以合法走 `draft → reviewed → approved`，**完全绕开 `ai_extracted` 候选态**（已实证）。
**强制范围**：015/016 期间**不强制**；自 017 起强制为：

> **`provenance='ai'` 的行只能以 `review_state='ai_extracted'` 创建。**
> 其它任何出生状态（draft / reviewed / approved / rejected）都被拒绝。
> 人工起草与导入用 `provenance='human'` / `'imported'`，不受此限。

因此 `ai_extracted` 不是建议，而是**唯一入口**。

### 8.3.2 批次计数的语义（L1，**由 017 修正文案**）

`extraction_runs` 的四个计数（`candidates_emitted` / `candidates_kept` /
`calls_total` / `calls_succeeded`）**只在收尾时一次性写入**，运行中不允许增量更新，
015 的文案误报为"不允许把终态改回 running"（与实际场景不符）；017 起改为
"运行中的批次不允许增量更新计数：计数在收尾时一次性写入（设计取舍）"，
终态修改则如实描述为"批次只能由 running 一次性推进到终态"。

取舍理由：增量更新会在崩溃后留下无法与 `extraction_run_calls` 对账的中间计数；
宁可让应用在内存里累计、收尾时一次写入。

### 8.4 合法审核状态转换（与 §7.7 白名单一致）

| from → to | 谁做 | 附加条件 |
|---|---|---|
| draft → ai_extracted | 抽取服务 | 仅 AI 写入路径 |
| draft → reviewed | 人 | 必须有签名 |
| ai_extracted → reviewed | 人 | 必须有签名 |
| ai_extracted → rejected | 人 | — |
| ai_extracted → draft | 人（退回重写/重抽） | — |
| reviewed → approved | 人 | 必须有签名 |
| reviewed → rejected | 人 | — |
| reviewed → draft | 人（退回） | — |
| approved → reviewed | 人（重新审核） | 必须重写签名；不允许原地改签名 |
| rejected → draft | 人（重新开启） | — |

非法：任何 → `ai_extracted`（人工）、`approved` ↔ `rejected` 直跳、`draft` → `approved` 直跳。

---

## 9. 删除治理矩阵（三张表分别策略）

**本阶段不修改这三张表**；以下为策略，执行需要权限控制 + 审计（**审计写入待实现**）。

| 表 | 物理删除 | 允许条件 | 逻辑动作 | 当前技术强制 |
|---|---|---|---|---|
| `selections`（选题） | **谨慎允许** | 仅 `draft` 且无任何下游（无 `research_reports` 引用、无 `claims`）且操作者具备管理权限 | `deleted_at`（软删） | **无**（无 DELETE 触发器）→ 依赖应用 |
| `research_reports`（研究报告） | **原则禁止** | 仅当 `approved_by IS NULL`（未审核草稿）且无 `scripts`/`claims` 引用 | `deleted_at`；已审核报告只允许归档 | **无** → 依赖应用 |
| `scripts`（脚本） | **禁止**（一旦 `reviewed/approved/published`） | 仅 `draft` 且无 `asset_usages` | `deleted_at` | **无** → 依赖应用 |
| `sources` | **禁止** | — | `deleted_at` / `status` | ✅ `sources_no_delete` |
| `knowledge_units` | **禁止** | — | `deleted_at` / `review_state='rejected'` | ✅ `knowledge_units_no_delete` |
| `documents` / `chunks` / `extraction_runs` / `extraction_run_calls` / `knowledge_evidence` | **禁止** | — | 版本替代 / 状态终态 | ✅ 本次新增触发器 |
| `audit_log` | **禁止** | — | — | ✅ 现有 |
| `model_calls` / `provider_usage` | **禁止** | — | 终态不可改 | ✅ 现有 |

**关键区分**（本轮明确的五类动作）：

| 动作 | 含义 | 手段 |
|---|---|---|
| 物理删除 | 行消失 | 仅 `selections`/`reports`/`scripts` 的严格受限场景 |
| 逻辑撤回 | 不再使用但保留 | `deleted_at` |
| 归档 | 保留且不再出现在默认列表 | `status='archived'`（sources）/ 导出后 `deleted_at` |
| 版本替代 | 新版本取代旧产物 | `documents.version` + `is_current=false` |
| 来源失效 | 来源本身不可信/被撤回 | `sources.status='withdrawn'`（**不级联**） |

---

## 10. 文档版本与 chunks 不可变策略

- **解析器 / OCR / 分段策略升级 → 新 `documents.version`**，新 chunks；旧版 `is_current=false` 保留；
- **禁止原地修改 chunks**（`chunks_immutable` 触发器 + 禁止删除）；
- 保留项：`file_sha256`（原文内容）、`checksum`（片段正文）、`page_start/page_end`（原始页码）、
  `locator`（引文词法）、`char_start/char_end`（解析后偏移）、`parent_chunk_id`（章节树）；
- 旧版本的 `extraction_runs` 与 `knowledge_evidence` 继续指向旧 chunks，
  因此"这条知识来自哪一版"永远可回答；
- **代价（明确记录）**：拼写错误无法在 chunk 里直接修正，只能出新版本。

---

## 11. 来源失效的传播与查询策略

**不级联**：`sources.status` 变化**不修改** `knowledge_units`、`documents`、`research_reports`。

| 需求 | 实现 |
|---|---|
| 查询全部受影响知识卡片 | 视图 `v_affected_knowledge_by_source_status`（§7.11） |
| 查询受影响研究报告 | 需要二期视图（本版只做卡片视图，见 §16 未实现清单） |
| 下游识别来源状态 | 任何读取知识卡的接口必须 `JOIN sources` 并返回 `source_status` |
| 人工复核 | 由人决定 `review_state`（rejected / 保持）或加 `relations` 的 refutes |

**为什么不做连带视图到报告**：报告引用链是 `claims.unit_id` → `knowledge_units` → `sources`，
可以 JOIN 出来，但"报告是否受影响"还要看断言强度；这属于阶段 C 的业务判断，
现在写死视图会把判断固化在 schema 里。

---

## 12. 正向测试设计（阶段 C 实施）

| # | 场景 | 期望 |
|---|---|---|
| P1 | source → document(v1, current) | 成功 |
| P2 | 再解析产生 v2，旧版置 false | 两版并存，仅一个新 current |
| P3 | chapter/section/paragraph 三层 chunk | 成功，`ordinal` 唯一 |
| P4 | chunk 页码与 locator 自洽 | 通过 CHECK |
| P5 | 一个 run 关联 3 次调用（call_order 1..3） | 成功，`calls_total=3` |
| P6 | 部分调用失败 → run 结算为 `partial` | 允许（`calls_succeeded < calls_total`） |
| P7 | 单批重试：新增 `call_order=4` 的调用 | 成功（不覆盖旧记录） |
| P8 | AI 卡 `provenance='ai'`, `review_state='ai_extracted'` | 成功 |
| P9 | 一卡挂 3 条证据（2 supports + 1 refutes） | 成功 |
| P10 | 人工审核：`ai_extracted → reviewed`，同时写签名 | **成功**（新守卫放行） |
| P11 | `reviewed → approved`（重写签名） | 成功 |
| P12 | `approved → reviewed`（重新审核，重写签名） | 成功 |
| P13 | 拒绝 `rejected` / 退回 `draft` | 成功 + 审计行 |
| P14 | source 置 `withdrawn` | 卡片不变；视图能查到 |
| P15 | 关联 model_calls 后能查到 tokens/cost | JOIN 正确 |

---

## 13. 负向测试设计

| # | 场景 | 期望 |
|---|---|---|
| N1 | document 引用不存在 source | FK 拒绝 |
| N2 | 同 source 两个 `is_current` | 部分唯一索引拒绝 |
| N3 | `(source_id, version)` 重复 | UNIQUE 拒绝 |
| N4 | `status='failed'` 无 `parse_error` | CHECK |
| N5 | `status='parsed'` 无 `page_count` | CHECK |
| N6 | `page_end < page_start` | CHECK |
| N7 | `char_end <= char_start` | CHECK |
| N8 | `kind='paragraph'` 无 `char_start` | CHECK |
| N9 | `locator='page 12'` | CHECK |
| N10 | 同 document 内 `ordinal` 重复 | UNIQUE |
| N11 | 更新 chunk 正文 | `forbid_update` |
| N12 | 删除 chunk | `forbid_hard_delete` |
| N13 | run `running` 却有 `finished_at` | CHECK |
| N14 | run `failed` 无 `error_class` | CHECK |
| N15 | `kept > emitted` / `calls_succeeded > calls_total` | CHECK |
| N16 | run 终态后再 UPDATE | 触发器 |
| N17 | 同一 `model_call` 关联两个 run | UNIQUE 拒绝 |
| N18 | 同一 run 的 `call_order` 重复 | UNIQUE |
| N19 | `run_call.status='failed'` 无 `error_class` | CHECK |
| N20 | 同一 (unit, chunk, stance) 重复 | UNIQUE |
| N21 | evidence `quote` > 200 字 | CHECK |
| N22 | 删除 evidence / documents / run_calls | 触发器 |
| N23 | **INSERT** `provenance='ai'` + `approved` | 守卫拒绝 |
| N24 | `ai_extracted → approved` 直跳 | 守卫拒绝（不在白名单） |
| N25 | 进入 `reviewed` 但不写签名 | 守卫 + CHECK 拒绝 |
| N26 | 清除已有 `reviewed_by` | 守卫拒绝 |
| N27 | 已 `approved` 原地改签名 | 守卫拒绝 |
| N28 | `sources.status='deleted'`（非法值） | CHECK |
| N29 | 未经授权覆盖审核信息（模拟非 reviewer 主体） | **当前无法在 DB 层验证**（无角色隔离，见 §8.3） |

---

## 14. 兼容性与回滚

| 项 | 分析 |
|---|---|
| 新表 | 空表创建，无数据迁移 |
| `ALTER TABLE sources ADD COLUMN … DEFAULT 'active'` | PG 11+ 快速默认，不重写；当前 0 行 |
| 触发器替换 | **行为变更**：旧版拦住一切 AI 卡片审核；新版按白名单 + 签名放行。已获批准 |
| 新增视图 | 只读，无副作用 |
| 现有数据 | 无 documents/chunks/…，无需回填 |
| 迁移顺序 | 依赖 003 / 007 / 011 |

**回滚**（只能前向，`016_rollback_015.sql`；完整操作规程见 `docs/27-回滚恢复操作规程.md`）：

```sql
DROP VIEW IF EXISTS v_affected_knowledge_by_source_status;
DROP TRIGGER IF EXISTS knowledge_units_review_guard ON knowledge_units;
-- 恢复旧触发器 forbid_ai_auto_approval（原函数体已记录在 docs/19 v1 / 数据库 prosrc）
DROP TABLE knowledge_evidence;
DROP TABLE extraction_run_calls;
DROP TABLE chunks;
DROP TABLE extraction_runs;
DROP TABLE documents;
DROP INDEX IF EXISTS sources_status_idx;
ALTER TABLE sources DROP COLUMN status;
```

**限制**：只有在"015 尚未产生业务数据"的窗口内才能这样回滚；有数据后应做业务退役而不是删表。

---

## 15. 第一条业务竖切的数据流（阶段 C 输入）

```
① source.register     INSERT sources(status='active')
② doc.register        INSERT documents(version=1, is_current=true, status='pending')
③ doc.parse           UPDATE documents SET status/parse_error/page_count
④ chunk.rebuild       INSERT chunks（先父后子；ordinal 递增）
⑤ extract.begin       INSERT extraction_runs(status='running', created_by=...)
⑥ for 每批章节:
      Gateway.call(idempotency_key='extract:<run_id>:<batch_no>')
      INSERT extraction_run_calls(run, request_id, call_order, purpose, chunk 范围, status, 计数)
⑦ extract.finish      INSERT knowledge_units(provenance='ai', review_state='ai_extracted')
                      INSERT knowledge_evidence(unit, chunk, stance, locator, quote, run)
                      UPDATE extraction_runs(终态 + calls_total/calls_succeeded + 候选计数)
⑧ review.approve      UPDATE knowledge_units(approved + 签名)
   review.reject      UPDATE review_state='rejected'
   review.return      UPDATE review_state='draft'
⑨ 全链路查询          unit → evidence → chunk → document → source
                      run → run_calls → model_calls → provider_usage
```

**崩溃语义**：⑥ 之前崩溃 → run 停在 `running`（可见、不重试）；单批失败 → 记
`run_calls.status='failed'`，可另起 `call_order` 重试（**手工**，本阶段不做自动重试）。

---

## 16. 尚未实现的项（**请勿读成能力**）

| # | 项 | 状态 |
|---|---|---|
| 1 | 015 迁移文件本身 | **未创建** |
| 2 | 5 张表 / 1 列 / 1 视图 / 11 触发器 | **未创建** |
| 3 | 审核守卫替换 | **未实施**（当前库仍是旧规则，人工审核 AI 卡片会失败） |
| 4 | 数据库角色与权限隔离（§8.2） | **未实现**，且 v1 连接是 superuser → 安全限制 |
| 5 | 审计写入（注册/解析/抽取/审核四类） | **未实现**（`audit_log` 仍只有 A3 的两行手工记录） |
| 6 | 删除控制（selections/reports/scripts） | **未实现**（本阶段不批准加触发器，仅策略） |
| 7 | 来源失效提示（接口层返回 `source_status`） | **未实现**（只有视图设计） |
| 8 | 报告受影响视图 | **未设计**（§11 说明理由） |
| 9 | 资料出境检查 | **未实现**（阶段 C 必须由应用代码执行） |
| 10 | 自动重试 / 预算 / 巡检 | 明确不在范围 |

---

## 17. 风险清单

| # | 风险 | 严重度 | 说明 |
|---|---|---|---|
| 1 | 无角色隔离时 AI 可冒充审核 | **高** | 只能靠应用主体 + 审计；验收报告必须保留此限制 |
| 2 | 审核白名单可能挡住合法业务 | 中 | 例如"直接 draft → approved"，若确有需要，需显式扩白名单 |
| 3 | 一次 run 多调用的收尾计数易错 | 中 | `calls_total/succeeded` 由应用维护，数据库只能校验 `<=` 关系 |
| 4 | `chunks` 不可变的代价 | 低 | 解析错误只能出新版本 |
| 5 | 来源失效没有下游视图（仅卡片） | 低 | 报告影响面靠 JOIN 临时查询 |
| 6 | 三表删除仍无技术强制 | 中 | 依赖权限与审计（均未实现） |
| 7 | 视图 `v_affected_…` 依赖 `sources.status` 语义 | 低 | 需要在阶段 C 明确"默认列表"口径 |
| 8 | 迁移 015 体量偏大（5 表 + 触发器替换） | 中 | 建议实施时拆两步：结构 → 触发器（仍属同一编号内分步提交评审） |
| 9 | **`chunks.page_start NOT NULL` 只适用于分页介质**（L3） | 低 | `locator` 正则已支持时间戳（`12:30`），但 `page_start` 必填会让音视频转录片段无法入库。本期只做 PDF，**留待后续迁移**：要么放宽 `page_start` 为空，要么加 `time_start/time_end` 列 |
| 10 | 运行中不更新计数（L1） | 低 | 崩溃时计数停留在初始值，需靠 `extraction_run_calls` 明细对账 |
| 11 | **TRUNCATE 洞**（017 修正） | **高** | 行级 `forbid_hard_delete` 对 `TRUNCATE` 无效，`TRUNCATE … CASCADE` 可一次清空整条链（已实证）。017 为 **20 张表**加 `BEFORE TRUNCATE FOR EACH STATEMENT` 守卫：015 新增 5 张 + 007/011 已有行级删除守卫的 12 张（sources、knowledge_units、conclusions、conclusion_revisions、model_calls、model_attempts、provider_usage、audit_log、prompt_versions、validated_outputs、raw_response_access_log、budget_reservations）+ 3 张业务表（selections、research_reports、scripts）。规则：**凡有行级 DELETE 守卫的表，都必须有语句级 TRUNCATE 守卫** |
| 12 | 对象统计口径 | 低 | 设计估算只数显式对象；实测含列级匿名 CHECK 与外键/唯一隐式索引（见 §7.12 双列对照） |

---

## 18. 本轮未执行清单

- 未创建 `migrations/015_research_pipeline.sql`（`[CMD] ls migrations/*.sql` 仍为 14 个）；
- 未执行任何 DDL / 迁移；
- 未创建表、列、索引、视图、触发器、角色；
- 未写入持久库（本轮仅只读查询；唯一一次写操作是验证旧触发器，已在事务内 `ROLLBACK`）；
- 未修改业务代码；
- 未进入阶段 C。

**等待审批。**
