-- 回滚 015_research_pipeline.sql + 017_research_pipeline_hardening.sql（补偿脚本，前向不可逆）
--
-- 位置说明：本文件在 rollbacks/ 目录，迁移执行器只扫描 migrations/ 下的 *.sql，
--           因此它**不会**被 `python -m unsheltered migrate` 自动执行，必须手工调用：
--             psql "$DSN" -f rollbacks/016_rollback_015.sql
--
-- 执行前提（两条都必须满足）：
--   1. 015 尚未产生业务数据（documents/chunks/extraction_runs/extraction_run_calls/
--      knowledge_evidence 全空）；
--   2. 你确认要回到 014 的完整状态。
--
-- ⚠️ 重要警告：本脚本第 2 步会把审核守卫恢复成 014 的旧行为——
--    "AI 生成的知识不能直接进入已审核状态"在 INSERT 与 UPDATE 上都触发，
--    结果就是**人工也无法审核通过任何 AI 卡片**（已实测）。这是 015 修掉的 bug。
--    如果 015 已经用于真实审核流程，请改用文末的"变体 B"：只回滚新表，保留审核修正。

BEGIN;

-- 0) 017 的加固对象（TRUNCATE 守卫必须先于表删除）
DROP TRIGGER IF EXISTS documents_no_truncate ON documents;
DROP TRIGGER IF EXISTS chunks_no_truncate ON chunks;
DROP TRIGGER IF EXISTS extraction_runs_no_truncate ON extraction_runs;
DROP TRIGGER IF EXISTS run_calls_no_truncate ON extraction_run_calls;
DROP TRIGGER IF EXISTS evidence_no_truncate ON knowledge_evidence;
DROP FUNCTION IF EXISTS forbid_truncate();

-- 1) 视图
DROP VIEW IF EXISTS v_affected_knowledge_by_source_status;

-- 2) 审核守卫：先删新触发器与新函数，再恢复 014 的旧触发器
DROP TRIGGER IF EXISTS knowledge_units_review_guard ON knowledge_units;
DROP FUNCTION IF EXISTS guard_knowledge_review();
-- forbid_ai_auto_approval() 在 015 中被有意保留（未删除），可直接复用
CREATE TRIGGER knowledge_units_ai_approval_guard
    BEFORE INSERT OR UPDATE ON knowledge_units
    FOR EACH ROW EXECUTE FUNCTION forbid_ai_auto_approval();

-- 3) 批次终态触发器与新函数
DROP TRIGGER IF EXISTS extraction_runs_finalize ON extraction_runs;
DROP FUNCTION IF EXISTS extraction_run_finalize_only();

-- 4) 新表（按依赖倒序；挂在表上的触发器随表一起消失）
DROP TABLE knowledge_evidence;
DROP TABLE extraction_run_calls;
DROP TABLE chunks;
DROP TABLE extraction_runs;
DROP TABLE documents;

-- 5) sources.status 与索引
DROP INDEX IF EXISTS sources_status_idx;
ALTER TABLE sources DROP COLUMN status;

-- 6) 迁移记录：必须删除，否则回滚后无法重新应用（会误判"已执行"）
DELETE FROM schema_migrations
 WHERE version IN ('015_research_pipeline.sql', '017_research_pipeline_hardening.sql');

COMMIT;

-- ============================================================================
-- 变体 B（推荐在"已进入真实审核流程"时使用）：只回滚结构与数据，保留审核修正。
-- 与主脚本的唯一差异：跳过第 2 步（不删 knowledge_units_review_guard，
-- 也不恢复 forbid_ai_auto_approval 触发器）。其余步骤相同。
--
-- BEGIN;
--   DROP TRIGGER IF EXISTS documents_no_truncate ON documents;
--   DROP TRIGGER IF EXISTS chunks_no_truncate ON chunks;
--   DROP TRIGGER IF EXISTS extraction_runs_no_truncate ON extraction_runs;
--   DROP TRIGGER IF EXISTS run_calls_no_truncate ON extraction_run_calls;
--   DROP TRIGGER IF EXISTS evidence_no_truncate ON knowledge_evidence;
--   DROP FUNCTION IF EXISTS forbid_truncate();
--   DROP VIEW IF EXISTS v_affected_knowledge_by_source_status;
--   DROP TRIGGER IF EXISTS extraction_runs_finalize ON extraction_runs;
--   DROP FUNCTION IF EXISTS extraction_run_finalize_only();
--   DROP TABLE knowledge_evidence;
--   DROP TABLE extraction_run_calls;
--   DROP TABLE chunks;
--   DROP TABLE extraction_runs;
--   DROP TABLE documents;
--   DROP INDEX IF EXISTS sources_status_idx;
--   ALTER TABLE sources DROP COLUMN status;
--   DELETE FROM schema_migrations
--    WHERE version IN ('015_research_pipeline.sql','017_research_pipeline_hardening.sql');
-- COMMIT;
-- ============================================================================
