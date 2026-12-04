-- 026 rollback（手工脚本；不执行）
-- 前提：先导出/处理 revision 与 brief 版本；回滚会丢失 026 新增对象和数据。
BEGIN;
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
