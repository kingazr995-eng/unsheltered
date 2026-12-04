-- 026 · Evidence 候选/属性/页面 Span/审核/Brief 版本
-- 依赖：015(knowledge_evidence/extraction_runs), 020(chunks/documents), 026 前无。
-- 只新增对象；不改历史 Evidence 内容。原始 Evidence 仍 append-only。

BEGIN;

-- 1) AI 候选（未审核；不等于正式 Evidence）
CREATE TABLE extraction_candidates (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_key           text NOT NULL UNIQUE CHECK (length(btrim(candidate_key)) > 0),
    extraction_run_id       uuid NOT NULL REFERENCES extraction_runs(id) ON DELETE RESTRICT,
    document_id             uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    chunk_id                uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    source_id               uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    quote                   text NOT NULL CHECK (length(btrim(quote)) > 0 AND length(quote) <= 200),
    statement               text NOT NULL CHECK (length(btrim(statement)) > 0 AND length(statement) <= 500),
    evidence_type           text NOT NULL CHECK (evidence_type IN
                              ('direct','derived','model_interpretation','uncertain')),
    temporal                jsonb NOT NULL DEFAULT '{}'::jsonb,
    subjects                text[] NOT NULL DEFAULT '{}'::text[],
    uncertainty             text NOT NULL CHECK (uncertainty IN ('none','low','medium','high')),
    validation_status       text NOT NULL CHECK (validation_status IN ('valid','rejected')),
    validation_errors       jsonb NOT NULL DEFAULT '[]'::jsonb,
    model_call_request_id   uuid REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    created_at              timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX extraction_candidates_run_idx ON extraction_candidates (extraction_run_id);
CREATE INDEX extraction_candidates_document_idx ON extraction_candidates (document_id);
CREATE INDEX extraction_candidates_chunk_idx ON extraction_candidates (chunk_id);
CREATE INDEX extraction_candidates_source_idx ON extraction_candidates (source_id);
CREATE INDEX extraction_candidates_call_idx ON extraction_candidates (model_call_request_id);
CREATE INDEX extraction_candidates_status_idx ON extraction_candidates (validation_status);

CREATE TRIGGER extraction_candidates_no_update
    BEFORE UPDATE ON extraction_candidates FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER extraction_candidates_no_delete
    BEFORE DELETE ON extraction_candidates FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER extraction_candidates_no_truncate
    BEFORE TRUNCATE ON extraction_candidates FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();

-- 2) 正式 Evidence 的候选元数据（1:1；不复制 quote/source）
CREATE TABLE evidence_attributes (
    evidence_id       uuid PRIMARY KEY REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    candidate_id      uuid UNIQUE REFERENCES extraction_candidates(id) ON DELETE RESTRICT,
    evidence_type     text NOT NULL CHECK (evidence_type IN
                        ('direct','derived','model_interpretation','uncertain')),
    temporal          jsonb NOT NULL DEFAULT '{}'::jsonb,
    subjects          text[] NOT NULL DEFAULT '{}'::text[],
    uncertainty       text NOT NULL CHECK (uncertainty IN ('none','low','medium','high')),
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX evidence_attributes_evidence_idx ON evidence_attributes (evidence_id);

CREATE TRIGGER evidence_attributes_no_update
    BEFORE UPDATE ON evidence_attributes FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER evidence_attributes_no_delete
    BEFORE DELETE ON evidence_attributes FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER evidence_attributes_no_truncate
    BEFORE TRUNCATE ON evidence_attributes FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();

-- 3) 页面级 Span（本版保存可验证的页面范围；精确 page_char 由后续解析产物补足）
CREATE TABLE evidence_spans (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    evidence_id         uuid NOT NULL REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    page_start          integer NOT NULL CHECK (page_start >= 1),
    page_end            integer NOT NULL CHECK (page_end >= page_start),
    char_start          integer CHECK (char_start IS NULL OR char_start >= 0),
    char_end            integer CHECK (char_end IS NULL OR char_end >= 0),
    ranges              jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(ranges) = 'array'),
    bbox                jsonb,
    precision           text NOT NULL CHECK (precision IN ('chunk','page_char','bbox')),
    quote_sha256        char(64) NOT NULL CHECK (quote_sha256 ~ '^[0-9a-f]{64}$'),
    normalized_sha256   char(64),
    validation_status   text NOT NULL CHECK (validation_status IN ('verified','unverified','unavailable')),
    created_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT evidence_spans_range_valid CHECK (char_end IS NULL OR char_start IS NULL OR char_end > char_start),
    CONSTRAINT evidence_spans_unique UNIQUE (evidence_id, page_start, page_end, char_start, char_end)
);
CREATE INDEX evidence_spans_evidence_idx ON evidence_spans (evidence_id);

CREATE TRIGGER evidence_spans_no_update
    BEFORE UPDATE ON evidence_spans FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER evidence_spans_no_delete
    BEFORE DELETE ON evidence_spans FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER evidence_spans_no_truncate
    BEFORE TRUNCATE ON evidence_spans FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();

-- 4) Evidence 级人工审核事件（追加式；不修改 Evidence）
CREATE TABLE evidence_reviews (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    review_seq            bigserial NOT NULL,
    evidence_id           uuid NOT NULL REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    decision              text NOT NULL CHECK (decision IN ('accepted','rejected','needs_revision')),
    reviewer              text NOT NULL CHECK (length(btrim(reviewer)) > 0),
    reason                text NOT NULL CHECK (length(btrim(reason)) > 0),
    replacement_evidence_id uuid REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    created_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX evidence_reviews_evidence_idx ON evidence_reviews (evidence_id, created_at DESC);
CREATE INDEX evidence_reviews_replacement_idx ON evidence_reviews (replacement_evidence_id);

CREATE TRIGGER evidence_reviews_no_update
    BEFORE UPDATE ON evidence_reviews FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER evidence_reviews_no_delete
    BEFORE DELETE ON evidence_reviews FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER evidence_reviews_no_truncate
    BEFORE TRUNCATE ON evidence_reviews FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();

CREATE VIEW v_evidence_latest_review AS
SELECT DISTINCT ON (r.evidence_id)
       r.evidence_id, r.decision, r.reviewer, r.reason,
       r.replacement_evidence_id, r.created_at
FROM evidence_reviews r
ORDER BY r.evidence_id, r.created_at DESC, r.review_seq DESC;

-- 5) Evidence 修订：新增一行，不覆盖原行；原唯一约束改为“每个 unit/chunk/stance 只有一个原始证据”
ALTER TABLE knowledge_evidence
    ADD COLUMN supersedes_evidence_id uuid REFERENCES knowledge_evidence(id) ON DELETE RESTRICT;
ALTER TABLE knowledge_evidence DROP CONSTRAINT IF EXISTS evidence_unique;
CREATE UNIQUE INDEX evidence_unique
    ON knowledge_evidence(knowledge_unit_id, chunk_id, stance)
    WHERE supersedes_evidence_id IS NULL;
CREATE INDEX knowledge_evidence_supersedes_idx ON knowledge_evidence (supersedes_evidence_id);

-- 6) Brief 版本快照（不可变内容；审批状态/审核记录后续扩展）
CREATE TABLE research_brief_versions (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    research_id         text NOT NULL CHECK (length(btrim(research_id)) > 0),
    version             integer NOT NULL CHECK (version > 0),
    status              text NOT NULL DEFAULT 'generated'
                        CHECK (status IN ('generated','approved','superseded','rejected')),
    markdown            text NOT NULL,
    structured_json     jsonb NOT NULL,
    evidence_snapshot   jsonb NOT NULL,
    created_by          text NOT NULL CHECK (length(btrim(created_by)) > 0),
    created_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT research_brief_version_unique UNIQUE (research_id, version)
);
CREATE INDEX research_brief_versions_research_idx ON research_brief_versions (research_id, version DESC);

CREATE TRIGGER research_brief_versions_no_update
    BEFORE UPDATE ON research_brief_versions FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER research_brief_versions_no_delete
    BEFORE DELETE ON research_brief_versions FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER research_brief_versions_no_truncate
    BEFORE TRUNCATE ON research_brief_versions FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();

COMMIT;
