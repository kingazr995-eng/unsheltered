-- 026 rollback（手工脚本；不执行）
-- 前提：先导出/处理 revision 与 brief 版本；回滚会丢失 026 新增对象和数据。
BEGIN;

-- 回滚前置保护：
-- 026 新增的业务数据不能靠 DROP TABLE 静默删除。
-- 只要存在任一 026 数据，整段回滚拒绝执行；操作者必须先导出/处理。
-- 本 DO 块位于所有 DROP DDL 之前，且整体在事务内。
DO $$
DECLARE
    v_candidates integer := 0;
    v_attributes integer := 0;
    v_spans integer := 0;
    v_reviews integer := 0;
    v_briefs integer := 0;
    v_revisions integer := 0;
    v_has_supersedes boolean := false;
BEGIN
    IF to_regclass('public.extraction_candidates') IS NOT NULL THEN
        SELECT count(*) INTO v_candidates FROM extraction_candidates;
    END IF;
    IF to_regclass('public.evidence_attributes') IS NOT NULL THEN
        SELECT count(*) INTO v_attributes FROM evidence_attributes;
    END IF;
    IF to_regclass('public.evidence_spans') IS NOT NULL THEN
        SELECT count(*) INTO v_spans FROM evidence_spans;
    END IF;
    IF to_regclass('public.evidence_reviews') IS NOT NULL THEN
        SELECT count(*) INTO v_reviews FROM evidence_reviews;
    END IF;
    IF to_regclass('public.research_brief_versions') IS NOT NULL THEN
        SELECT count(*) INTO v_briefs FROM research_brief_versions;
    END IF;
    SELECT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='public' AND table_name='knowledge_evidence'
          AND column_name='supersedes_evidence_id'
    ) INTO v_has_supersedes;
    IF v_has_supersedes THEN
        SELECT count(*) INTO v_revisions
        FROM knowledge_evidence WHERE supersedes_evidence_id IS NOT NULL;
    END IF;

    IF v_candidates + v_attributes + v_spans + v_reviews + v_briefs + v_revisions > 0 THEN
        RAISE EXCEPTION
            '026 回滚拒绝：存在 026 业务数据（candidates=%, attributes=%, spans=%, reviews=%, briefs=%, revisions=%）。请先导出/处理这些数据，再回滚；不得直接删除。',
            v_candidates, v_attributes, v_spans, v_reviews, v_briefs, v_revisions
            USING ERRCODE = 'check_violation';
    END IF;
END $$;

DROP VIEW IF EXISTS v_evidence_latest_review;
DROP TABLE IF EXISTS research_brief_versions;
DROP TABLE IF EXISTS evidence_reviews;
DROP TABLE IF EXISTS evidence_spans;
DROP TABLE IF EXISTS evidence_attributes;
DROP TABLE IF EXISTS extraction_candidates;
DROP INDEX IF EXISTS knowledge_evidence_supersedes_idx;
DROP INDEX IF EXISTS evidence_unique;
ALTER TABLE knowledge_evidence DROP COLUMN IF EXISTS supersedes_evidence_id;
ALTER TABLE knowledge_evidence
    ADD CONSTRAINT evidence_unique UNIQUE (knowledge_unit_id, chunk_id, stance);
COMMIT;
