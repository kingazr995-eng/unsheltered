# 阶段 B · 迁移 015 设计（第一条业务竖切的数据模型）

> **状态：设计草案，未执行。** 本轮未创建任何数据库对象、未修改任何迁移文件、未写业务代码。
> 所有结构判断均基于 **2026-12-03 15:00 前后对持久库的只读查询**，不引用旧设计文档中的假定。
>
> 结论先行：**现有结构不足以支撑竖切**，需要 4 张新表 + 1 个列 + **1 处触发器语义修正**；
> 其中触发器修正是**阶段 C 的硬前置**，因为它现在会拦住"人工审核 AI 卡片"这个动作。

---

## 1. 迁移编号核验（不假定）

`[DB]` 实际查询：

```
SELECT count(*), max(version) FROM schema_migrations;
→ 14 条，最大 014_idempotency_scope.sql
```

`[CMD]` 文件清单：`001 … 014` 共 14 个，编号连续无缺口。

**结论**：下一个迁移编号确为 **015**，文件名 `015_research_pipeline.sql`。
（若在实施前又有新迁移合入，需重新核验——编号以 `schema_migrations` 实际最大值 +1 为准。）

---

## 2. 当前结构核对（只读实测）

### 2.1 复用表的关键字段

| 表 | 关键列（实测） |
|---|---|
| `sources` | `id, kind, title, authors[], year, page_count, language, file_path, discipline[], access, metadata jsonb, deleted_at`；**无 status / 无版本字段** |
| `knowledge_units` | `id, code, kind, statement, source_id, locator, quote(≤200), discipline[], provenance, review_state, reviewed_by, reviewed_at, deleted_at` |
| `relations` | `id, from_unit, to_unit, kind, note, provenance, evidence_status`（卡片↔卡片，**不是证据链**） |
| `claims` | `id, report_id, statement, claim_level, unit_id`（报告中的断言，**不是抽取证据**） |
| `prompt_versions` | `id, prompt_key, version, body, body_sha256, params jsonb, status` |
| `model_calls` | `request_id, status, cost_estimated, price_version, …`（30 列） |

枚举实测：`review_state = draft / ai_extracted / reviewed / approved / rejected`；
`provenance = human / ai / imported`；`access_level = public / internal / private / restricted`。

### 2.2 `sources` 现有约束（影响设计）

```
book_needs_page_count, video_needs_duration, paper_prefers_doi_or_url,
sources_dedupe_idx UNIQUE(kind, lower(title), coalesce(year,0)) WHERE deleted_at IS NULL,
sources_discipline_gin
```

**没有** `status` 列 —— "删除（deleted_at）"与"来源失效/撤回"目前无法区分。

### 2.3 必须先报告的阻塞：现有触发器会让"人工审核 AI 卡片"失败

`[DB] pg_proc.prosrc`（`forbid_ai_auto_approval`）：

```sql
IF NEW.provenance = 'ai' AND NEW.review_state = 'approved' THEN
    RAISE EXCEPTION 'AI 生成的知识不能直接进入已审核状态…'
```

`[DB]` 实测（事务内，已回滚）：

```
插入 provenance=ai, review_state=ai_extracted  → OK
UPDATE … SET review_state='approved', reviewed_by='human-reviewer', reviewed_at=now()
  → 被拦：AI 生成的知识不能直接进入已审核状态
```

**这条触发器的本意是防"AI 自审"，实际效果是"任何 AI 卡片都永远无法被人工审核通过"。**
阶段 C 的链路（AI 候选 → 人工审核 → 正式知识）在当前 schema 下**走不通**。

必须在 015 里修正它的语义（见 §7.6），并明确：数据库无法区分"人写的语句"和"AI 写的语句"，
真正的分离要靠应用层主体（actor）+ 审计，DB 这一层只保证"进入已审状态必须同时落下审核签名"。

---

## 3. 设计目标与范围

**目标**：让"一本书 → 来源登记 → 文档 → 章节/片段 → AI 提取 → 候选卡 → 人工审核"这条链路
在数据层可表达、可约束、可追溯。

**范围内**：4 个新实体（`documents` / `chunks` / `extraction_runs` / `knowledge_evidence`）、
`sources` 增加 1 列、审核触发器语义修正。

**范围外（本轮不做）**：向量/BM25/Reranker、自动研究报告、内容生产、重试、预算、删除执行系统。

---

## 4. ER 图

```
                        ┌──────────────┐
                        │   sources    │  （已有）
                        │ + status     │  active / withdrawn / archived
                        └──────┬───────┘
                               │ 1:N（版本）
                        ┌──────▼───────┐
                        │  documents   │  version 1..N，is_current 唯一
                        │ sha256/parser│  status: pending/parsed/partial/failed
                        └──────┬───────┘
                               │ 1:N
                        ┌──────▼───────┐
                        │   chunks     │  ordinal 有序；parent_chunk_id 自引用（章节树）
                        │ 页码/字符区间 │  page_start..page_end, char_start..char_end
                        └──┬────────┬──┘
             ┌─────────────┘        └──────────────┐
             │ N:1                                  │ 1:N
      ┌──────▼────────┐                    ┌────────▼──────────┐
      │knowledge_evidence│◄──── N:1 ───────│ knowledge_units   │（已有）
      │ stance/locator  │                  │ provenance/review │
      │ extraction_run  │                  └────────┬──────────┘
      └──────▲──────────┘                           │ N:M
             │                                      │
      ┌──────┴──────────┐                    ┌──────▼──────┐
      │ extraction_runs │─── N:1 ──────────►│  relations  │（已有，卡片↔卡片）
      │ status/counts   │   model_calls     └─────────────┘
      └─────────────────┘   prompt_versions
```

**证据链**：`knowledge_units` → `knowledge_evidence` → `chunks`（页码）→ `documents`（版本/parser/sha256）
→ `sources`；花费链：`knowledge_evidence.extraction_run_id` → `extraction_runs.model_call_request_id`
→ `model_calls` → `provider_usage`。

---

## 5. 四个新实体与现有表的关系

| 新表 | 关系 | 说明 |
|---|---|---|
| `documents` | N:1 `sources` | 同一本书多次解析 = 多个文档版本；`is_current` 唯一 |
| `chunks` | N:1 `documents`；自引用 `parent_chunk_id` | 章节树 + 段落；页码与字符区间保留 |
| `extraction_runs` | N:1 `documents`；N:1 `model_calls`；N:1 `prompt_versions` | 一次抽取 = 一次模型调用（v1） |
| `knowledge_evidence` | N:1 `knowledge_units`；N:1 `chunks`；N:1 `extraction_runs`（可空） | 一个知识单元挂多个证据 |

**不复用 `relations`**：`relations` 是卡片↔卡片（supports/refutes/…），语义是"知识之间的关系"；
`knowledge_evidence` 是"知识 ↔ 原文片段"的**溯源**关系。两者维度和约束都不同，
把证据塞进 `relations` 会让 `relations.kind` 枚举混入非关系语义，且无法携带页码与引用。

**不复用 `claims`**：`claims` 属于研究报告（`report_id` NOT NULL），是"报告里的一句话"，
不是抽取产物；两者受众与生命周期不同。

---

## 6. 十五个问题逐条回答

### Q1 书 / source / document 版本

`sources` 是"这本书是谁"的身份（唯一，靠 `sources_dedupe_idx` 去重）；
`documents` 是"这份文件被解析成了什么"，用 `(source_id, version)` 唯一表达多次解析。
同一 `source` 可以有 PDF 版与 OCR 版，也可以是同一文件的重新解析 —— 都用新版本表达，
旧版本 `is_current=false` 保留。

### Q2 解析结果如何关联原始文件与版本

`documents.file_sha256` 绑定被解析文件的内容哈希，`parser` / `parser_version` 记录解析器，
`source_id + version` 定位。**原文不进数据库**，`sources.file_path` 指向 NAS；
`documents` 只存"这份文字来自哪个文件、谁解析的、解析成什么样"。

### Q3 章节 / 段落 / chunk 如何组织

`chunks` 用 `ordinal` 表达线性顺序，用 `parent_chunk_id` 表达层级（章 → 节 → 段），
`kind` 三值（chapter / section / paragraph）。**不建单独的章节表**：
章节本身也是一个 chunk，只是 `kind='chapter'` 且通常有 `heading`。
这样"章节标题 + 页码范围"可以在同一行表达，避免两套树。

### Q4 原始页码 / 章节标题 / 段落位置 / locator

| 信息 | 落点 |
|---|---|
| 页码 | `chunks.page_start` / `page_end`（原始书页，必填 start） |
| 字符位置 | `chunks.char_start` / `char_end`（解析后文本内的偏移） |
| 章节标题 | `chunks.heading`（可空） |
| 定位串 | `chunks.locator`，**复用与 `knowledge_units.locator` 完全相同的正则**（`p.12`、`p.12-14`、`ch.4 §2`…） |
| 卡片级引用 | `knowledge_units.locator`（保留不动） |
| 证据级精确位置 | `knowledge_evidence.locator`（同一词法，可细到 `p.13`） |

### Q5 extraction_runs 如何关联 model_calls

`extraction_runs.model_call_request_id → model_calls(request_id) ON DELETE RESTRICT`（可空，手工抽取可空）。
v1 约定：**一次 run 对应一次 model_call**；将来需要多次调用时，把该列迁移到"run_calls"关联表，
而不是把数组塞进 jsonb。`prompt_version_id` 记录用的哪版提示词，与 `model_calls.prompt_version_id` 互证。

### Q6 区分解析失败 / 提取失败 / 部分成功 / 完整成功

| 层 | 字段 | 取值 | 判据 |
|---|---|---|---|
| 解析 | `documents.status` | `pending` / `parsed` / `partial` / `failed` | `partial` = 有页面解析失败但产出可用；`failed` 必须带 `parse_error` |
| 提取 | `extraction_runs.status` | `running` / `succeeded` / `partial` / `failed` | `partial` = 部分候选被校验拒绝；`failed` 必须带 `error_class` |
| 计数 | `candidates_emitted` / `candidates_kept` | 整数 | `kept ≤ emitted`；`succeeded` 要求 `kept ≥ 1` |

**两层独立**：一份文档可以"解析成功、提取失败"；也可以"解析部分成功、提取成功"。

### Q7 一个知识候选 ↔ 多个 chunk

`knowledge_evidence` 多行指向同一个 `knowledge_unit_id`，每行一个 `chunk_id`。
想表达"两条证据共同支持"就是两行，`stance` 各自独立。

### Q8 一个 knowledge_unit ↔ 多个证据

同上，1:N。**约束**：`UNIQUE (knowledge_unit_id, chunk_id, stance)` 防同一片段重复挂同一种立场。

### Q9 接入现有审核状态机

沿用 `review_state` 五态，不新增枚举：

| 状态 | 来源 | 谁能进入 |
|---|---|---|
| `draft` | 人手工起草 | 人 |
| `ai_extracted` | **AI 提取的唯一入口状态** | 抽取流程 |
| `reviewed` | 人工初核 | 人（需 `reviewed_by`+`reviewed_at`） |
| `approved` | 正式知识 | 人（需签名；且满足触发器新规则） |
| `rejected` | 拒绝 | 人 |

### Q10 人工如何确认 / 拒绝 / 退回

- **确认**：`UPDATE knowledge_units SET review_state='approved', reviewed_by=…, reviewed_at=now()`；
- **拒绝**：`review_state='rejected'`（不需要签名，但要写 `audit_log`）；
- **退回**：`review_state='draft'`（表示需要人补写或重抽），同样写审计。

三种操作都通过现有 `knowledge_units_state_log` 触发器写入 `audit_log`（该触发器已在库中生效）。

### Q11 重新解析如何保留旧版本与历史提取

新解析 = 新 `documents.version`；旧版本 `is_current=false`（不删）。
`chunks` 属于旧 document，因此**永不改动**；`extraction_runs` 与 `knowledge_evidence` 仍指向旧 chunk，
历史链完整。查询"当前版本"用 `documents.is_current`；查询"这条知识来自哪一版"沿 evidence 回溯即可。

### Q12 source 失效时下游怎么处理

新增 `sources.status`（`active` / `withdrawn` / `archived`）。

| 下游 | 规则 |
|---|---|
| `documents` | 不改；可正常查询，但视图/接口按 `sources.status='active'` 过滤默认列表 |
| `chunks` | 不改（历史证据必须可追溯） |
| `knowledge_units` | **不自动降级**。是否作废由人决定（改 `review_state` 或加 `relations` 的 refutes） |
| `research_reports` | 引用该来源的断言需人工复核；系统只提供"受影响清单"查询 |

**关键决定**：来源失效**不级联修改知识**。因为级联删除/降级会让人以为"这条知识错了"，
而事实可能只是"这本书被撤回了，但结论仍被其他证据支持"。

### Q13 外键 / CHECK / UNIQUE / 触发器

见 §7 的完整 SQL：4 张表共 6 个外键、20+ CHECK、4 个唯一约束、5 个触发器。

### Q14 如何避免 AI 未审即入库

三层：
1. **写入时**：抽取流程只允许 `review_state='ai_extracted'`；`INSERT` 分支触发器禁止
   `provenance='ai'` 且 `review_state IN ('reviewed','approved')`；
2. **状态迁移时**：进入已审状态必须同时写入 `reviewed_by` + `reviewed_at`（新触发器 + 现有 CHECK）；
3. **审计**：`knowledge_units_state_log` 把每次状态变化写进 `audit_log`。

**必须承认的局限**：数据库无法识别语句是人还是 AI 发的。真正的隔离靠
"抽取进程只有 `ai_extracted` 写权限、审核接口是独立入口且带人身份"——这是阶段 C 的应用层设计。

### Q15 历史证据可追溯

链路：`knowledge_units` → `knowledge_evidence`（页码 + 引用）→ `chunks`（页码/字符区间/标题）
→ `documents`（版本 / parser / 文件 SHA-256）→ `sources`（身份）。
加上 `extraction_runs` → `model_calls` → `provider_usage`，可回答"这条卡是哪次调用、哪个提示词版本、
花了多少钱产出的"。所有新表**禁止物理删除**。

---

## 7. 完整迁移 SQL 草案

> 文件：`migrations/015_research_pipeline.sql`（**草案，未创建**）

```sql
-- 015 · 第一条业务竖切：文档 / 片段 / 提取批次 / 证据链
-- 依赖：sources(003), knowledge_units(003), model_calls(011), prompt_versions(011)

-- 7.1 来源状态：区分「删除 / 失效 / 归档」
ALTER TABLE sources ADD COLUMN status text NOT NULL DEFAULT 'active'
    CHECK (status IN ('active', 'withdrawn', 'archived'));
COMMENT ON COLUMN sources.status IS
    'active=在用；withdrawn=撤回（不再引用但历史保留）；archived=归档。与 deleted_at 不同：后者表示记录被逻辑删除。';
CREATE INDEX sources_status_idx ON sources (status) WHERE status <> 'active';

-- 7.2 文档版本
CREATE TABLE documents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id      uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    version        integer NOT NULL CHECK (version >= 1),
    is_current     boolean NOT NULL DEFAULT true,
    kind           text NOT NULL CHECK (kind IN ('pdf', 'epub', 'ocr', 'manual')),
    parser         text NOT NULL CHECK (parser IN ('mineru', 'docling', 'manual')),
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
    CONSTRAINT failed_parse_needs_error CHECK (status <> 'failed' OR parse_error IS NOT NULL),
    CONSTRAINT parsed_needs_pages CHECK (status NOT IN ('parsed','partial') OR page_count IS NOT NULL)
);
CREATE UNIQUE INDEX documents_one_current_idx ON documents (source_id) WHERE is_current;

-- 7.3 片段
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
    locator         text NOT NULL CHECK (locator ~
        '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$'),
    checksum        char(64) CHECK (checksum IS NULL OR checksum ~ '^[0-9a-f]{64}$'),
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chunks_ordinal_unique UNIQUE (document_id, ordinal),
    CONSTRAINT char_range_valid CHECK (char_end IS NULL OR char_start IS NULL OR char_end > char_start),
    CONSTRAINT paragraph_needs_offset CHECK (kind <> 'paragraph' OR char_start IS NOT NULL)
);
CREATE INDEX chunks_document_idx ON chunks (document_id, ordinal);
CREATE INDEX chunks_parent_idx   ON chunks (parent_chunk_id);
CREATE INDEX chunks_pages_idx    ON chunks (page_start, page_end);

-- 7.4 提取批次
CREATE TABLE extraction_runs (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id            uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    prompt_version_id      uuid REFERENCES prompt_versions(id) ON DELETE RESTRICT,
    model_call_request_id  uuid REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    status                 text NOT NULL DEFAULT 'running'
                           CHECK (status IN ('running','succeeded','partial','failed')),
    candidates_emitted     integer NOT NULL DEFAULT 0 CHECK (candidates_emitted >= 0),
    candidates_kept        integer NOT NULL DEFAULT 0 CHECK (candidates_kept >= 0),
    error_class            text,
    error_message_redacted text,
    started_at             timestamptz NOT NULL DEFAULT now(),
    finished_at            timestamptz,
    created_by             text NOT NULL CHECK (length(btrim(created_by)) > 0),
    CONSTRAINT run_terminal_iff_finished CHECK ((status = 'running') = (finished_at IS NULL)),
    CONSTRAINT run_failed_needs_class   CHECK (status <> 'failed' OR error_class IS NOT NULL),
    CONSTRAINT run_kept_le_emitted      CHECK (candidates_kept <= candidates_emitted),
    CONSTRAINT run_success_needs_candidates CHECK (status <> 'succeeded' OR candidates_kept >= 1)
);
CREATE INDEX extraction_runs_document_idx ON extraction_runs (document_id);
CREATE INDEX extraction_runs_call_idx     ON extraction_runs (model_call_request_id);
CREATE INDEX extraction_runs_status_idx   ON extraction_runs (status) WHERE status = 'running';

-- 7.5 证据链
CREATE TABLE knowledge_evidence (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    knowledge_unit_id uuid NOT NULL REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    chunk_id          uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    stance            text NOT NULL CHECK (stance IN ('supports','refutes','context')),
    locator           text NOT NULL CHECK (locator ~
        '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$'),
    quote             text CHECK (quote IS NULL OR length(quote) <= 200),
    extraction_run_id uuid REFERENCES extraction_runs(id) ON DELETE RESTRICT,
    created_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT evidence_unique UNIQUE (knowledge_unit_id, chunk_id, stance)
);
CREATE INDEX evidence_unit_idx  ON knowledge_evidence (knowledge_unit_id);
CREATE INDEX evidence_chunk_idx ON knowledge_evidence (chunk_id);
CREATE INDEX evidence_run_idx   ON knowledge_evidence (extraction_run_id);

-- 7.6 审核触发器语义修正（关键）
-- 旧版：provenance='ai' AND review_state='approved' → 一律拒绝
--        结果：人工审核 AI 卡片也被拦（已实测），阶段 C 无法推进。
-- 新版：INSERT 时禁止「AI 知识一出生就已审」；
--       UPDATE 进入已审状态时，必须在同一语句带审核签名。
DROP TRIGGER IF EXISTS knowledge_units_ai_approval_guard ON knowledge_units;
CREATE OR REPLACE FUNCTION guard_ai_knowledge_review() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.provenance = 'ai'
       AND NEW.review_state IN ('reviewed','approved') THEN
        RAISE EXCEPTION 'AI 生成的知识不能直接以已审核状态创建：必须由人审核（reviewed_by）'
            USING ERRCODE = 'check_violation';
    END IF;

    IF TG_OP = 'UPDATE' AND NEW.review_state IN ('reviewed','approved')
       AND OLD.review_state IS DISTINCT FROM NEW.review_state THEN
        IF NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL
           OR (NEW.reviewed_by IS NOT DISTINCT FROM OLD.reviewed_by
               AND NEW.reviewed_at IS NOT DISTINCT FROM OLD.reviewed_at) THEN
            RAISE EXCEPTION '进入已审核状态必须在同一语句中写入 reviewed_by 与 reviewed_at（人工签名）'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER knowledge_units_review_guard
    BEFORE INSERT OR UPDATE ON knowledge_units FOR EACH ROW
    EXECUTE FUNCTION guard_ai_knowledge_review();

-- 7.7 删除治理：新表一律禁止物理删除（复用 007 的函数）
CREATE TRIGGER documents_no_delete        BEFORE DELETE ON documents        FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER chunks_no_delete           BEFORE DELETE ON chunks           FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER extraction_runs_no_delete  BEFORE DELETE ON extraction_runs  FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER evidence_no_delete         BEFORE DELETE ON knowledge_evidence FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();

-- 7.8 不可变与追加型
CREATE TRIGGER chunks_immutable           BEFORE UPDATE ON chunks              FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER evidence_immutable         BEFORE UPDATE ON knowledge_evidence  FOR EACH ROW EXECUTE FUNCTION forbid_update();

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
       OR NEW.model_call_request_id IS DISTINCT FROM OLD.model_call_request_id
       OR NEW.prompt_version_id IS DISTINCT FROM OLD.prompt_version_id
       OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION '不允许修改提取批次的身份字段' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER extraction_runs_finalize
    BEFORE UPDATE ON extraction_runs FOR EACH ROW EXECUTE FUNCTION extraction_run_finalize_only();

-- 7.10 updated_at 维护（复用 007）
CREATE TRIGGER documents_touch BEFORE UPDATE ON documents FOR EACH ROW EXECUTE FUNCTION touch_updated_at();
```

**对象计数**：4 表 / 6 外键 / 25 CHECK / 4 唯一约束 / 5 索引 / 8 触发器 / 1 列 ALTER。

---

## 8. 正向测试设计（阶段 C 实施时）

| # | 场景 | 期望 |
|---|---|---|
| P1 | 插入 source → document(version=1, is_current) | 成功 |
| P2 | 同 source 解析第二版，旧版置 false | 两版并存，仅一个新 current |
| P3 | 插入 chapter/section/paragraph 三层 chunk，parent 指向正确 | 成功，ordinal 连续 |
| P4 | chunk 的 page_start/page_end 与 locator 一致 | 通过 CHECK |
| P5 | 一次 run：succeeded + candidates_emitted=5, kept=3 | 成功 |
| P6 | 候选卡 `provenance='ai'`, `review_state='ai_extracted'` | 成功 |
| P7 | 一张卡挂 3 条 evidence（2 supports + 1 refutes） | 成功 |
| P8 | 人工审核：`UPDATE … approved, reviewed_by, reviewed_at` | **成功（新触发器放行）** |
| P9 | 拒绝：`review_state='rejected'` | 成功 + audit_log 有记录 |
| P10 | 退回：`review_state='draft'` | 成功 + audit_log |
| P11 | run 关联 model_call，能查到 tokens/cost | JOIN 结果正确 |
| P12 | source 置 `withdrawn` | 下游数据不变，默认列表过滤 |

---

## 9. 负向测试设计

| # | 场景 | 期望 |
|---|---|---|
| N1 | document 引用不存在的 source | FK 拒绝 |
| N2 | 同 source 两个 `is_current=true` | `documents_one_current_idx` 拒绝 |
| N3 | `(source_id, version)` 重复 | UNIQUE 拒绝 |
| N4 | document `status='failed'` 但 `parse_error` 为空 | CHECK 拒绝 |
| N5 | document `status='parsed'` 但 `page_count` 为空 | CHECK 拒绝 |
| N6 | chunk `page_end < page_start` | CHECK 拒绝 |
| N7 | chunk `char_end <= char_start` | CHECK 拒绝 |
| N8 | chunk `kind='paragraph'` 无 `char_start` | CHECK 拒绝 |
| N9 | chunk `locator='page 12'` | CHECK 拒绝 |
| N10 | chunk `ordinal` 在同一 document 内重复 | UNIQUE 拒绝 |
| N11 | session run `status='running'` 却有 `finished_at` | CHECK 拒绝 |
| N12 | run `failed` 无 `error_class` | CHECK 拒绝 |
| N13 | run `kept > emitted` | CHECK 拒绝 |
| N14 | run 成功后再次更新 | 触发器拒绝 |
| N15 | 同一 (unit, chunk, stance) 重复 | UNIQUE 拒绝 |
| N16 | evidence `quote` 超过 200 字 | CHECK 拒绝 |
| N17 | evidence 引用不存在的 unit/chunk | FK 拒绝 |
| N18 | 物理删除 documents/chunks/runs/evidence | 触发器拒绝 |
| N19 | 修改 chunk 正文 | `forbid_update` 拒绝 |
| N20 | **INSERT** `provenance='ai'` 且 `review_state='approved'` | 新触发器拒绝 |
| N21 | **UPDATE** 到 approved 但不写 reviewed_by/reviewed_at | 新触发器 + CHECK 拒绝 |
| N22 | 修改 `sources.status='deleted'`（不在枚举内） | CHECK 拒绝 |

---

## 10. 兼容性与数据迁移分析

| 项 | 分析 |
|---|---|
| 新增表 | 与现有表无数据冲突；空表创建，无数据迁移 |
| `ALTER TABLE sources ADD COLUMN status DEFAULT 'active'` | PG 11+ 快速默认，不重写表；`sources` 当前 0 行 |
| 新增索引 | `documents_one_current_idx` 部分唯一；其余为普通索引 |
| 触发器替换 | **行为变化**：旧版拦住一切 AI 卡片审核；新版允许带签名的审核，仍拦"新建即已审"。这是修复，不是放宽 |
| 现有数据 | 无 documents/chunks/runs/evidence，无需回填 |
| `knowledge_units.locator` 语义 | 不变（仍是卡片级引文） |
| `relations` / `claims` | 不动 |
| 迁移顺序 | 015 依赖 003（sources/knowledge_units）、011（model_calls/prompt_versions）、007（forbid_* / touch_updated_at） |

---

## 11. 回滚策略

迁移执行器没有 downgrade。回滚 = 新增一个前向迁移 `016_rollback_015.sql`：

```sql
DROP TRIGGER IF EXISTS knowledge_units_review_guard ON knowledge_units;
DROP FUNCTION IF EXISTS guard_ai_knowledge_review();
-- 恢复旧触发器（原函数体）
CREATE OR REPLACE FUNCTION forbid_ai_auto_approval() ... ;
CREATE TRIGGER knowledge_units_ai_approval_guard ...

DROP TABLE knowledge_evidence;
DROP TABLE chunks;            -- 先子后父
DROP TABLE extraction_runs;
DROP TABLE documents;
DROP INDEX IF EXISTS sources_status_idx;
ALTER TABLE sources DROP COLUMN status;
```

**注意**：若 015 已产生业务数据（documents/chunks/…），回滚会**删除这些数据**。
因此 015 发布后，回滚只允许在"尚未产生业务数据"的窗口内执行；有数据后的正确做法是
`documents.is_current` + `sources.status` 做业务层退役，而不是删表。

---

## 12. 竖切接口与数据流（阶段 C 的设计输入）

```
CLI/接口                     数据动作
─────────────────────────────────────────────────────────────
source.register            INSERT sources (status='active')
doc.register               INSERT documents (version=1, is_current)
doc.parse                  UPDATE documents SET status/parse_error/page_count
chunk.rebuild              INSERT chunks (逐段，父节点先插)
extract.run                INSERT extraction_runs (running)
                           → Gateway.call(idempotency_key='extract:<run_id>')
                           → INSERT knowledge_units (provenance='ai', review_state='ai_extracted')
                           → INSERT knowledge_evidence (unit, chunk, stance, locator, quote, run)
                           → UPDATE extraction_runs (终态 + 计数)
review.approve             UPDATE knowledge_units (approved + reviewer 签名)
review.reject / return     UPDATE review_state + 写 audit_log
```

**关键点**：`extract.run` 必须先插 run 再调模型（与 `model_calls` 同理），
这样崩溃后能看到"哪次抽取跑了一半"。

---

## 13. 安全与审计设计

| 要求 | 设计 | 层次 |
|---|---|---|
| 最小权限 | 抽取进程只允许 `INSERT knowledge_units(review_state='ai_extracted')` 与 `INSERT knowledge_evidence`；审核接口独立，只允许 UPDATE 状态字段 | 应用层（DB 无法区分主体） |
| 出境检查 | `egress.check(source, chunks) -> allowed`；**发送前**逐块判断：`sources.access`、`sources.status`、`license` 标记 | 应用层（阶段 C 必须实现，不能只写文档） |
| 审计 | 复用 `audit_log`：注册、解析、抽取、审核四类动作各一行，含 actor/entity_id/detail | 应用层写 + 现有触发器 |
| AI 与人工分离 | 触发器保证"新建即已审"不可能；进入已审必须有签名 | **数据库层**（本次修正） |
| 密钥脱敏 | 沿用 `error_message_redacted`；新增日志过滤器（阶段 C） | 应用层 |

---

## 14. 删除治理矩阵

| 表 | 物理删除 | 允许的治理动作 |
|---|---|---|
| `sources` | ❌（`sources_no_delete`） | `deleted_at`（逻辑删除）、`status`（withdrawn/archived） |
| `knowledge_units` | ❌ | `deleted_at`、`review_state='rejected'` |
| `conclusions` / `conclusion_revisions` | ❌ | 追加修订 |
| `documents` | ❌（本次新增触发器） | `is_current=false`、`status='failed'` |
| `chunks` | ❌ | 不允许改（随文档版本自然迭代） |
| `extraction_runs` | ❌ | 终态不可回退 |
| `knowledge_evidence` | ❌ | 不可改不可删（历史证据） |
| `model_calls` / `provider_usage` | ❌ | 终态不可改 |
| `selections` / `research_reports` / `scripts` | ⚠️ **当前允许物理删除**（无 DELETE 触发器） | 建议阶段 C 一并加保护（与本次 A1 清理暴露的问题相关） |
| `disciplines` / `model_prices` | ⚠️ 允许（配置类数据） | 由迁移守卫 |

**已知缺口**：`selections`/`research_reports`/`scripts` 目前可被物理删除。
是否在 015 里补 DELETE 保护，需要你决定——补了会改变现有表的约束。

---

## 15. 风险清单

| # | 风险 | 严重度 | 说明 |
|---|---|---|---|
| 1 | 触发器语义修正改变已验收行为 | **高** | 需你批准；不修正则阶段 C 无法审核任何 AI 卡片 |
| 2 | `sources.status` 与 `deleted_at` 语义重叠 | 中 | 需在阶段 C 明确"默认列表"过滤规则，否则查询口径混乱 |
| 3 | 一次 run 一次 call 的假设 | 中 | 长文档需要按 chunk 分批调用时，需要 `run_calls` 关联表 |
| 4 | `chunks` 不可变 | 低 | 解析器升级只能新版本，不能修字；这是刻意的 |
| 5 | 回滚会丢业务数据 | 中 | 仅限"无数据窗口"回滚 |
| 6 | `selections/reports/scripts` 仍可物理删除 | 中 | 与"历史不可覆盖"原则不一致 |
| 7 | 数据库无法区分 AI 与人 | 高 | 只能靠应用层主体 + 审计；阶段 C 必须实现 |
| 8 | 中文全文检索仍不可用 | 低 | 竖切第一版用 ILIKE + 元数据过滤 |

---

## 16. 交付清单与本轮未执行声明

**新增文件**：本设计文档 + `docs/18` 的补充章节。
**未创建**：`migrations/015_research_pipeline.sql`（仅草案）、任何数据库对象、任何业务代码。
**未执行**：迁移、DDL、任何数据库写入（本轮除只读查询外无写入；实测触发器时的插入已在事务内回滚）。
**未进入**：阶段 C。

**阶段 C 的前置条件**：
1. 本设计（尤其 §7.6 触发器修正与 §14 删除治理）获批准；
2. 确认是否把 `sources/reports/scripts` 的 DELETE 保护纳入 015；
3. 确认 `extraction_runs` 与 `model_calls` 的 1:1 假设是否满足第一版。
