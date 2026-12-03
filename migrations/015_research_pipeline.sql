-- 015 · 第一条业务竖切：文档 / 片段 / 提取批次 / 调用关联 / 证据链
--
-- 依赖：003(sources, knowledge_units), 007(forbid_update/forbid_hard_delete/touch_updated_at),
--       011(model_calls, prompt_versions), 002(access_level)
--
-- 本文件按评审分两段（同一编号、同一事务）：
--   第一段 §1—§7：数据库结构（表 / 外键 / 唯一 / CHECK / 索引 / 视图 / 版本与删除策略）
--   第二段 §8—§12：触发器（审核守卫 / chunks 不可变 / 批次终态 / 删除治理）
--
-- 迁移执行器把每个文件放在一个事务里；任一语句失败即整体回滚，不留半完成状态。
--
-- v1.1 修订（2026-12-03，代码复核 M1/L1/L3）：
--   M1：AI 知识必须"以 ai_extracted 出生"。旧版只拦"出生即已审"，导致
--       provenance='ai' 以 draft 插入后可以合法走 draft→reviewed→approved，完全绕开候选态。
--   L1：运行中的批次不允许增量更新计数，改为专用报错文案（原先误报"不允许把终态改回 running"）。
--   L3：已知限制——page_start NOT NULL 只适用于分页介质（PDF/纸质）；音视频转录片段
--       需要时间轴定位，本期不支持，留待后续迁移（locator 正则已预留时间戳格式）。

-- ============================================================ 第一段：结构

-- §1 来源状态：区分「删除 / 失效 / 归档」
-- status 与 deleted_at 语义不同：前者是来源本身的可用性，后者是记录被逻辑删除。
ALTER TABLE sources ADD COLUMN status text NOT NULL DEFAULT 'active'
    CHECK (status IN ('active', 'withdrawn', 'archived'));

COMMENT ON COLUMN sources.status IS
    'active=在用；withdrawn=撤回（不再引用但历史保留）；archived=归档。与 deleted_at 不同。';

CREATE INDEX sources_status_idx ON sources (status) WHERE status <> 'active';

-- §2 文档版本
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
    language       text NOT NULL DEFAULT 'zh' CHECK (language IN ('zh', 'en', 'bo', 'other')),
    status         text NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'parsed', 'partial', 'failed')),
    parse_error    text,
    access         access_level NOT NULL DEFAULT 'internal',
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT documents_version_unique UNIQUE (source_id, version),
    CONSTRAINT documents_failed_needs_error CHECK (status <> 'failed' OR parse_error IS NOT NULL),
    CONSTRAINT documents_parsed_needs_pages CHECK (status NOT IN ('parsed', 'partial') OR page_count IS NOT NULL)
);

-- 每个来源只能有一个「当前版本」
CREATE UNIQUE INDEX documents_one_current_idx ON documents (source_id) WHERE is_current;

-- §3 片段（不可变；由文档版本承载迭代）
CREATE TABLE chunks (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    ordinal         integer NOT NULL CHECK (ordinal >= 0),
    parent_chunk_id uuid REFERENCES chunks(id) ON DELETE RESTRICT,
    kind            text NOT NULL CHECK (kind IN ('chapter', 'section', 'paragraph')),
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

-- §4 提取批次（一个批次可含多次模型调用）
CREATE TABLE extraction_runs (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id            uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    prompt_version_id      uuid REFERENCES prompt_versions(id) ON DELETE RESTRICT,
    status                 text NOT NULL DEFAULT 'running'
                           CHECK (status IN ('running', 'succeeded', 'partial', 'failed')),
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
CREATE INDEX extraction_runs_prompt_idx   ON extraction_runs (prompt_version_id);
CREATE INDEX extraction_runs_running_idx  ON extraction_runs (status) WHERE status = 'running';

-- §5 批次 ↔ 调用（1:N）：一次模型调用只能属于一个批次
CREATE TABLE extraction_run_calls (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    extraction_run_id     uuid NOT NULL REFERENCES extraction_runs(id) ON DELETE RESTRICT,
    model_call_request_id uuid NOT NULL REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    call_order            integer NOT NULL CHECK (call_order >= 1),
    purpose               text NOT NULL DEFAULT 'extract'
                          CHECK (purpose IN ('extract', 'verify', 'summarize')),
    chunk_seq_start       integer CHECK (chunk_seq_start IS NULL OR chunk_seq_start >= 0),
    chunk_seq_end         integer CHECK (chunk_seq_end IS NULL OR chunk_seq_end >= 0),
    status                text NOT NULL CHECK (status IN ('succeeded', 'failed', 'unknown')),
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

-- §6 证据链（知识 ↔ 原文片段）
CREATE TABLE knowledge_evidence (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    knowledge_unit_id uuid NOT NULL REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    chunk_id          uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    stance            text NOT NULL CHECK (stance IN ('supports', 'refutes', 'context')),
    locator           text NOT NULL CHECK (locator ~ '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$'),
    quote             text CHECK (quote IS NULL OR length(quote) <= 200),
    extraction_run_id uuid REFERENCES extraction_runs(id) ON DELETE RESTRICT,
    created_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT evidence_unique UNIQUE (knowledge_unit_id, chunk_id, stance)
);

CREATE INDEX evidence_unit_idx  ON knowledge_evidence (knowledge_unit_id);
CREATE INDEX evidence_chunk_idx ON knowledge_evidence (chunk_id);
CREATE INDEX evidence_run_idx   ON knowledge_evidence (extraction_run_id);

-- §7 受影响知识视图（来源失效时供人工复核；不级联修改任何知识状态）
CREATE VIEW v_affected_knowledge_by_source_status AS
SELECT ku.id           AS knowledge_unit_id,
       ku.code         AS knowledge_unit_code,
       ku.statement    AS statement,
       ku.review_state AS review_state,
       s.id            AS source_id,
       s.title         AS source_title,
       s.status        AS source_status,
       ku.updated_at   AS knowledge_updated_at
  FROM knowledge_units ku
  JOIN sources s ON s.id = ku.source_id
 WHERE s.status <> 'active' AND ku.deleted_at IS NULL;

-- ============================================================ 第二段：触发器

-- §8 审核守卫（替换 011 的 forbid_ai_auto_approval 触发器）
-- 旧规则会拦住「人工审核 AI 卡片」，实测确认；新规则按白名单 + 签名。
-- 说明：数据库无法识别语句的执行主体，reviewed_by 只是字符串，不能证明真人。
DROP TRIGGER IF EXISTS knowledge_units_ai_approval_guard ON knowledge_units;

CREATE OR REPLACE FUNCTION guard_knowledge_review() RETURNS trigger AS $$
DECLARE
    allowed boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- AI 产生的知识只能以候选态出生：否则可以先用 draft 插入、再走
        -- draft→reviewed→approved，绕过 ai_extracted（复核 M1 指出的真实缺陷）。
        IF NEW.provenance = 'ai' AND NEW.review_state <> 'ai_extracted' THEN
            RAISE EXCEPTION 'AI 生成的知识必须以 ai_extracted 状态创建，不能以 % 状态出生',
                NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- 审核签名不允许被清除
    IF (OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS NULL)
       OR (OLD.reviewed_at IS NOT NULL AND NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '审核签名不允许被清除' USING ERRCODE = 'check_violation';
    END IF;

    -- 已批准且状态不变时，不允许原地改写签名
    IF OLD.review_state = 'approved' AND NEW.review_state = 'approved'
       AND (NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by
            OR NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at) THEN
        RAISE EXCEPTION '已批准记录的审核签名不可直接改写：请先退回 reviewed 再重新审核'
            USING ERRCODE = 'check_violation';
    END IF;

    -- 进入已审状态必须有签名
    IF NEW.review_state IN ('reviewed', 'approved')
       AND (NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '进入已审核状态必须同时写入 reviewed_by 与 reviewed_at（人工签名）'
            USING ERRCODE = 'check_violation';
    END IF;

    -- 合法状态转换白名单（不包含 draft → approved）
    IF NEW.review_state IS DISTINCT FROM OLD.review_state THEN
        allowed :=
               (OLD.review_state = 'draft'        AND NEW.review_state IN ('ai_extracted', 'reviewed'))
            OR (OLD.review_state = 'ai_extracted' AND NEW.review_state IN ('reviewed', 'rejected', 'draft'))
            OR (OLD.review_state = 'reviewed'     AND NEW.review_state IN ('approved', 'rejected', 'draft'))
            OR (OLD.review_state = 'approved'     AND NEW.review_state = 'reviewed')
            OR (OLD.review_state = 'rejected'     AND NEW.review_state = 'draft');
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

-- §9 chunks 不可变 + 不可删
CREATE TRIGGER chunks_immutable
    BEFORE UPDATE ON chunks FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER chunks_no_delete
    BEFORE DELETE ON chunks FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();

-- §10 documents / extraction_runs / run_calls / evidence 禁止物理删除
CREATE TRIGGER documents_no_delete
    BEFORE DELETE ON documents FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER extraction_runs_no_delete
    BEFORE DELETE ON extraction_runs FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER run_calls_no_delete
    BEFORE DELETE ON extraction_run_calls FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER run_calls_immutable
    BEFORE UPDATE ON extraction_run_calls FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER evidence_no_delete
    BEFORE DELETE ON knowledge_evidence FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER evidence_immutable
    BEFORE UPDATE ON knowledge_evidence FOR EACH ROW EXECUTE FUNCTION forbid_update();

-- §11 提取批次：只允许 running → 终态一次
CREATE OR REPLACE FUNCTION extraction_run_finalize_only() RETURNS trigger AS $$
BEGIN
    -- 终态既不允许再改，也不允许改回 running（两种情况都属于"修改已收尾批次"）
    IF OLD.status <> 'running' THEN
        RAISE EXCEPTION '提取批次 % 已是终态（%），不允许再修改或改回 running', OLD.id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- L1：计数只在收尾时一次性写入。运行中增量更新会被拒绝，文案必须说明是"计数策略"
    -- 而不是"终态回退"，否则排查时会误导。
    IF NEW.status = 'running'
       AND (NEW.candidates_emitted <> OLD.candidates_emitted
            OR NEW.candidates_kept <> OLD.candidates_kept
            OR NEW.calls_total <> OLD.calls_total
            OR NEW.calls_succeeded <> OLD.calls_succeeded) THEN
        RAISE EXCEPTION '运行中的批次不允许增量更新计数：计数在收尾时一次性写入（设计取舍）'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.document_id <> OLD.document_id
       OR NEW.prompt_version_id IS DISTINCT FROM OLD.prompt_version_id
       OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION '不允许修改提取批次的身份字段' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER extraction_runs_finalize
    BEFORE UPDATE ON extraction_runs FOR EACH ROW EXECUTE FUNCTION extraction_run_finalize_only();

-- §12 时间戳维护
CREATE TRIGGER documents_touch
    BEFORE UPDATE ON documents FOR EACH ROW EXECUTE FUNCTION touch_updated_at();
