-- 029 · R4 audit hardening: verified span true offset/hash/ranges + append-only Findings.
-- Temp-only until explicitly authorized against persistent DB.
BEGIN;

CREATE OR REPLACE FUNCTION guard_evidence_span_verified() RETURNS trigger AS $$
DECLARE
    e_quote text;
    c_body text;
    c_page_start integer;
    c_page_end integer;
    d_page_count integer;
    v_sum integer;
BEGIN
    IF NEW.validation_status <> 'verified' THEN
        RETURN NEW;
    END IF;
    SELECT e.quote, c.body, c.page_start, c.page_end, d.page_count
      INTO e_quote, c_body, c_page_start, c_page_end, d_page_count
      FROM knowledge_evidence e
      JOIN chunks c ON c.id = e.chunk_id
      JOIN documents d ON d.id = c.document_id
     WHERE e.id = NEW.evidence_id;
    IF e_quote IS NULL OR length(btrim(e_quote)) = 0 THEN
        RAISE EXCEPTION 'verified span 需要 Evidence.quote' USING ERRCODE = 'check_violation';
    END IF;
    IF position(e_quote in coalesce(c_body, '')) = 0 THEN
        RAISE EXCEPTION 'verified span 的 quote 不在 Chunk 原文中' USING ERRCODE = 'check_violation';
    END IF;
    IF (length(c_body) - length(replace(c_body, e_quote, ''))) / length(e_quote) <> 1 THEN
        RAISE EXCEPTION 'verified span 的 quote 在 Chunk 中不唯一，无法精确定位'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.precision <> 'page_char' THEN
        RAISE EXCEPTION 'verified span 必须使用 page_char 精确精度' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.char_start IS NULL OR NEW.char_end IS NULL OR NEW.char_end <= NEW.char_start THEN
        RAISE EXCEPTION 'verified span 必须有有效 char_start/char_end' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.char_start < 0 OR NEW.char_end > length(c_body) THEN
        RAISE EXCEPTION 'verified span 字符范围超出 Chunk.body' USING ERRCODE = 'check_violation';
    END IF;
    IF substring(c_body FROM NEW.char_start + 1 FOR NEW.char_end - NEW.char_start) <> e_quote THEN
        RAISE EXCEPTION 'verified span 的 char_start/char_end 未精确指向 quote'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.quote_sha256 IS NULL OR NEW.quote_sha256 <> encode(sha256(convert_to(e_quote, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'verified span 的 quote_sha256 与 Evidence quote 不一致'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.ranges IS NULL OR jsonb_typeof(NEW.ranges) <> 'array'
       OR jsonb_array_length(NEW.ranges) = 0 THEN
        RAISE EXCEPTION 'verified span 必须有非空 ranges' USING ERRCODE = 'check_violation';
    END IF;
    SELECT coalesce(sum((x->>1)::int - (x->>0)::int), 0) INTO v_sum
      FROM jsonb_array_elements(NEW.ranges) AS x;
    IF v_sum <> NEW.char_end - NEW.char_start THEN
        RAISE EXCEPTION 'verified span 的 ranges 长度与 char_start/char_end 不一致'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.page_start < 1 OR NEW.page_end < NEW.page_start THEN
        RAISE EXCEPTION 'span 页码范围非法' USING ERRCODE = 'check_violation';
    END IF;
    IF d_page_count IS NULL OR NEW.page_end > d_page_count THEN
        RAISE EXCEPTION 'span 页码超出 Document.page_count' USING ERRCODE = 'check_violation';
    END IF;
    IF c_page_start <> c_page_end OR c_page_start <> NEW.page_start THEN
        RAISE EXCEPTION 'verified span 必须精确对应单页 Chunk' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS evidence_spans_verified_guard ON evidence_spans;
CREATE TRIGGER evidence_spans_verified_guard
    BEFORE INSERT OR UPDATE ON evidence_spans
    FOR EACH ROW EXECUTE FUNCTION guard_evidence_span_verified();

-- Finding append-only / no-delete / no-truncate guards.
CREATE OR REPLACE FUNCTION guard_finding_append_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Finding 不允许 DELETE' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'confirmed' THEN
        IF NEW.status NOT IN ('confirmed','rejected') THEN
            RAISE EXCEPTION 'confirmed Finding 只能变成 rejected 或创建新 revision'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.statement <> OLD.statement OR NEW.finding_type <> OLD.finding_type
           OR NEW.research_id <> OLD.research_id
           OR coalesce(NEW.project_id,'') <> coalesce(OLD.project_id,'')
           OR coalesce(NEW.supersedes_finding_id,'') <> coalesce(OLD.supersedes_finding_id,'') THEN
            RAISE EXCEPTION 'confirmed Finding 不可直接改写；必须创建新 revision'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS research_findings_append_only ON research_findings;
CREATE TRIGGER research_findings_append_only
    BEFORE UPDATE OR DELETE ON research_findings
    FOR EACH ROW EXECUTE FUNCTION guard_finding_append_only();

CREATE OR REPLACE FUNCTION forbid_finding_history_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Finding 历史/关系表只允许 INSERT，不允许 %', TG_OP
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS finding_evidence_immutable ON finding_evidence;
CREATE TRIGGER finding_evidence_immutable
    BEFORE UPDATE OR DELETE ON finding_evidence
    FOR EACH ROW EXECUTE FUNCTION forbid_finding_history_mutation();
DROP TRIGGER IF EXISTS finding_relations_immutable ON finding_relations;
CREATE TRIGGER finding_relations_immutable
    BEFORE UPDATE OR DELETE ON finding_relations
    FOR EACH ROW EXECUTE FUNCTION forbid_finding_history_mutation();
DROP TRIGGER IF EXISTS finding_revisions_immutable ON finding_revisions;
CREATE TRIGGER finding_revisions_immutable
    BEFORE UPDATE OR DELETE ON finding_revisions
    FOR EACH ROW EXECUTE FUNCTION forbid_finding_history_mutation();

CREATE OR REPLACE FUNCTION forbid_finding_truncate() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Finding 表不允许 TRUNCATE' USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS research_findings_truncate ON research_findings;
CREATE TRIGGER research_findings_truncate BEFORE TRUNCATE ON research_findings
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_finding_truncate();
DROP TRIGGER IF EXISTS finding_evidence_truncate ON finding_evidence;
CREATE TRIGGER finding_evidence_truncate BEFORE TRUNCATE ON finding_evidence
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_finding_truncate();
DROP TRIGGER IF EXISTS finding_relations_truncate ON finding_relations;
CREATE TRIGGER finding_relations_truncate BEFORE TRUNCATE ON finding_relations
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_finding_truncate();
DROP TRIGGER IF EXISTS finding_revisions_truncate ON finding_revisions;
CREATE TRIGGER finding_revisions_truncate BEFORE TRUNCATE ON finding_revisions
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_finding_truncate();

-- Relation must stay inside one research/project and cannot cross.
CREATE OR REPLACE FUNCTION guard_finding_relation() RETURNS trigger AS $$
DECLARE
    v_cycle boolean;
    a_research text;
    b_research text;
BEGIN
    IF NEW.from_finding = NEW.to_finding THEN
        RAISE EXCEPTION 'Finding 关系不能自引用' USING ERRCODE = 'check_violation';
    END IF;
    SELECT research_id INTO a_research FROM research_findings WHERE id=NEW.from_finding;
    SELECT research_id INTO b_research FROM research_findings WHERE id=NEW.to_finding;
    IF a_research IS NULL OR b_research IS NULL OR a_research <> b_research THEN
        RAISE EXCEPTION 'Finding 关系必须属于同一 research_id'
            USING ERRCODE = 'check_violation';
    END IF;
    WITH RECURSIVE chain(id, depth) AS (
        SELECT NEW.to_finding, 1
        UNION ALL
        SELECT r.to_finding, c.depth + 1
          FROM finding_relations r JOIN chain c ON r.from_finding = c.id
         WHERE c.depth < 100
    )
    SELECT EXISTS (SELECT 1 FROM chain WHERE id=NEW.from_finding) INTO v_cycle;
    IF v_cycle THEN
        RAISE EXCEPTION 'Finding 关系形成循环' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS finding_relations_guard ON finding_relations;
CREATE TRIGGER finding_relations_guard
    BEFORE INSERT ON finding_relations
    FOR EACH ROW EXECUTE FUNCTION guard_finding_relation();

-- Document.source_file must belong to the same Source.
CREATE OR REPLACE FUNCTION guard_document_source_file() RETURNS trigger AS $$
DECLARE
    sf_source uuid;
BEGIN
    IF NEW.source_file_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT source_id INTO sf_source FROM source_files WHERE id=NEW.source_file_id;
    IF sf_source IS NULL OR sf_source <> NEW.source_id THEN
        RAISE EXCEPTION 'Document 与 SourceFile 的 Source 不一致'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS documents_source_guard ON documents;
CREATE TRIGGER documents_source_guard
    BEFORE INSERT OR UPDATE ON documents
    FOR EACH ROW EXECUTE FUNCTION guard_document_source_file();

COMMIT;
