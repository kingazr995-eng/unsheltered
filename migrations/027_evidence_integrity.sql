-- 027 · Evidence Integrity
--
-- 不修改历史 Evidence 内容；只新增约束/触发器/视图，并替换审核守卫函数。
-- 依赖：015(knowledge_evidence), 017/025(review guard), 020(chunks/documents), 026(spans/attributes).
-- 注意：本迁移尚未在持久数据库执行；只在临时库验证。

BEGIN;

-- ---------------------------------------------------------------------------
-- A. 审核状态必须有真实 Evidence；verified fact 必须有 verified span
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION guard_knowledge_review() RETURNS trigger AS $$
DECLARE
    allowed boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.provenance = 'ai' AND NEW.review_state <> 'ai_extracted' THEN
            RAISE EXCEPTION 'AI 生成的知识必须以 ai_extracted 状态创建，不能以 % 状态出生',
                NEW.review_state USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.review_state IN ('reviewed', 'approved')
           AND (NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL) THEN
            RAISE EXCEPTION '进入已审核状态必须同时写入 reviewed_by 与 reviewed_at（人工签名）'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.review_state IN ('reviewed', 'approved')
           AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e
                           WHERE e.knowledge_unit_id = NEW.id
                             AND e.quote IS NOT NULL AND length(btrim(e.quote)) > 0) THEN
            RAISE EXCEPTION '进入 % 状态必须至少有一条带 quote 的 Evidence', NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF (OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS NULL)
       OR (OLD.reviewed_at IS NOT NULL AND NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '审核签名不允许被清除' USING ERRCODE = 'check_violation';
    END IF;

    IF OLD.review_state = 'approved' AND NEW.review_state = 'approved'
       AND (NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by
            OR NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at) THEN
        RAISE EXCEPTION '已批准记录的审核签名不可直接改写：请先退回 reviewed 再重新审核'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.review_state IN ('reviewed', 'approved')
       AND (NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '进入已审核状态必须同时写入 reviewed_by 与 reviewed_at（人工签名）'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.review_state IS DISTINCT FROM OLD.review_state THEN
        allowed :=
               (OLD.review_state = 'draft'          AND NEW.review_state IN ('ai_extracted', 'reviewed'))
            OR (OLD.review_state = 'ai_extracted'   AND NEW.review_state IN ('reviewed', 'rejected', 'draft', 'needs_evidence'))
            OR (OLD.review_state = 'reviewed'       AND NEW.review_state IN ('approved', 'rejected', 'draft', 'needs_evidence'))
            OR (OLD.review_state = 'approved'       AND NEW.review_state = 'reviewed')
            OR (OLD.review_state = 'rejected'       AND NEW.review_state IN ('draft', 'needs_evidence'))
            OR (OLD.review_state = 'needs_evidence' AND NEW.review_state IN ('reviewed', 'rejected'));
        IF NOT allowed THEN
            RAISE EXCEPTION '非法的审核状态转换：% → %', OLD.review_state, NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    -- 任何进入 reviewed/approved 的更新都必须有真实 Evidence。
    IF NEW.review_state IN ('reviewed', 'approved')
       AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e
                       WHERE e.knowledge_unit_id = NEW.id
                         AND e.quote IS NOT NULL AND length(btrim(e.quote)) > 0) THEN
        RAISE EXCEPTION '进入 % 状态必须至少有一条带 quote 的 Evidence', NEW.review_state
            USING ERRCODE = 'check_violation';
    END IF;

    -- verified_fact（kind=fact + evidence_status=verified）必须有 verified span。
    IF NEW.review_state IN ('reviewed', 'approved')
       AND NEW.kind = 'fact' AND NEW.evidence_status = 'verified'
       AND NOT EXISTS (
           SELECT 1 FROM knowledge_evidence e
           JOIN evidence_spans s ON s.evidence_id = e.id
           WHERE e.knowledge_unit_id = NEW.id
             AND s.validation_status = 'verified'
       ) THEN
        RAISE EXCEPTION 'verified fact 至少需要一条 verified Evidence Span'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS knowledge_units_review_guard ON knowledge_units;
CREATE TRIGGER knowledge_units_review_guard
    BEFORE INSERT OR UPDATE ON knowledge_units
    FOR EACH ROW EXECUTE FUNCTION guard_knowledge_review();

-- ---------------------------------------------------------------------------
-- B. Span：只有真实 round-trip 才能 verified；页码必须在 Document 范围内
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION guard_evidence_span_verified() RETURNS trigger AS $$
DECLARE
    e_quote text;
    c_body text;
    c_page_start integer;
    c_page_end integer;
    d_page_count integer;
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


-- ---------------------------------------------------------------------------
-- B0. Chunk/Document/Source 归属一致性（DB 层防跨来源）
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION guard_evidence_ownership() RETURNS trigger AS $$
DECLARE
    unit_source uuid;
    chunk_doc uuid;
    doc_source uuid;
BEGIN
    SELECT u.source_id INTO unit_source FROM knowledge_units u WHERE u.id = NEW.knowledge_unit_id;
    SELECT c.document_id, d.source_id INTO chunk_doc, doc_source
      FROM chunks c JOIN documents d ON d.id = c.document_id
     WHERE c.id = NEW.chunk_id;
    IF unit_source IS NULL OR chunk_doc IS NULL OR doc_source IS NULL THEN
        RAISE EXCEPTION 'Evidence 关联的 Unit/Chunk/Document/Source 不完整'
            USING ERRCODE = 'check_violation';
    END IF;
    IF unit_source <> doc_source THEN
        RAISE EXCEPTION 'Evidence 的 knowledge_unit Source 与 chunk 所属 Source 不一致'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS evidence_ownership_guard ON knowledge_evidence;
CREATE TRIGGER evidence_ownership_guard
    BEFORE INSERT OR UPDATE ON knowledge_evidence
    FOR EACH ROW EXECUTE FUNCTION guard_evidence_ownership();

CREATE OR REPLACE FUNCTION guard_candidate_ownership() RETURNS trigger AS $$
DECLARE
    chunk_doc uuid;
    doc_source uuid;
BEGIN
    SELECT c.document_id, d.source_id INTO chunk_doc, doc_source
      FROM chunks c JOIN documents d ON d.id = c.document_id
     WHERE c.id = NEW.chunk_id;
    IF chunk_doc IS NULL OR chunk_doc <> NEW.document_id OR doc_source <> NEW.source_id THEN
        RAISE EXCEPTION 'candidate 的 document/source/chunk 归属不一致'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS candidate_ownership_guard ON extraction_candidates;
CREATE TRIGGER candidate_ownership_guard
    BEFORE INSERT OR UPDATE ON extraction_candidates
    FOR EACH ROW EXECUTE FUNCTION guard_candidate_ownership();

-- ---------------------------------------------------------------------------
-- C. Evidence 替代链：一个前驱最多一个后继、不可自引用/跨 unit/循环
-- ---------------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS evidence_one_successor
    ON knowledge_evidence(supersedes_evidence_id)
    WHERE supersedes_evidence_id IS NOT NULL;

CREATE OR REPLACE FUNCTION guard_evidence_supersession() RETURNS trigger AS $$
DECLARE
    pred_unit uuid;
    v_cycle boolean;
BEGIN
    IF NEW.supersedes_evidence_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF NEW.supersedes_evidence_id = NEW.id THEN
        RAISE EXCEPTION 'Evidence 不能自引用替代' USING ERRCODE = 'check_violation';
    END IF;
    SELECT knowledge_unit_id INTO pred_unit
      FROM knowledge_evidence WHERE id = NEW.supersedes_evidence_id;
    IF pred_unit IS NULL THEN
        RAISE EXCEPTION '替代前驱不存在' USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF pred_unit <> NEW.knowledge_unit_id THEN
        RAISE EXCEPTION 'Evidence 替代必须属于同一 knowledge_unit'
            USING ERRCODE = 'check_violation';
    END IF;
    WITH RECURSIVE chain(id, supersedes_evidence_id, depth) AS (
        SELECT id, supersedes_evidence_id, 1
          FROM knowledge_evidence WHERE id = NEW.supersedes_evidence_id
        UNION ALL
        SELECT e.id, e.supersedes_evidence_id, chain.depth + 1
          FROM knowledge_evidence e JOIN chain ON e.id = chain.supersedes_evidence_id
         WHERE chain.depth < 100
    )
    SELECT EXISTS (SELECT 1 FROM chain WHERE id = NEW.id) INTO v_cycle;
    IF v_cycle THEN
        RAISE EXCEPTION 'Evidence 替代链形成循环' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS evidence_supersession_guard ON knowledge_evidence;
CREATE TRIGGER evidence_supersession_guard
    BEFORE INSERT OR UPDATE ON knowledge_evidence
    FOR EACH ROW EXECUTE FUNCTION guard_evidence_supersession();

CREATE OR REPLACE VIEW v_evidence_current AS
SELECT e.*
FROM knowledge_evidence e
WHERE NOT EXISTS (
    SELECT 1 FROM knowledge_evidence s WHERE s.supersedes_evidence_id = e.id
);

COMMIT;
