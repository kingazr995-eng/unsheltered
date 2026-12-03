-- 016_rollback_015 · 回滚 015_research_pipeline.sql 的维护脚本
--
-- ⚠️ 本文件**不是迁移**，不在 migrations/ 目录，也不参与任何迁移序列：
--    普通 `python -m unsheltered migrate` 不会扫描、执行或登记它。
--    必须手工执行：
--
--        psql "$DSN" -f maintenance/rollback/016_rollback_015.sql
--
-- 前置条件（脚本自行校验，不满足即抛错中止）：
--   1. 015 已应用（documents 表存在）；
--   2. 015 尚未产生任何业务数据——documents / chunks / extraction_runs /
--      extraction_run_calls / knowledge_evidence 五张表必须全空。
--
-- ⚠️ 固有代价（务必知情）：回滚会重建 015 之前的旧触发器
--    knowledge_units_ai_approval_guard，其行为是"provenance='ai' 且 review_state='approved'
--    就拒绝（含 UPDATE）"——也就是**人工也无法审核通过任何 AI 卡片**。这正是 015 修掉的 bug，
--    回滚必然把它带回来。若 015 已进入真实审核流程，请勿回滚。
--
-- 迁移历史：本脚本**不删除、不伪造** schema_migrations 记录。
--   回滚后 015 记录仍在（结构回到 014 基线），这是有意的：迁移历史只增不改。
--   因此回滚后若要重新应用 015，需要人工处理 015 记录（本脚本不做这件事）。
--   回滚操作本身记录到 audit_log（action='rollback_015'），可追溯。
--
-- 本脚本按依赖逆序删除，不触碰 sources / knowledge_units 的既有数据。

DO $$
BEGIN
    IF to_regclass('public.documents') IS NULL THEN
        RAISE NOTICE '015 未应用，无需回滚';
        RETURN;
    END IF;

    -- 前置条件：无业务数据
    IF EXISTS (SELECT 1 FROM documents)
       OR EXISTS (SELECT 1 FROM chunks)
       OR EXISTS (SELECT 1 FROM extraction_runs)
       OR EXISTS (SELECT 1 FROM extraction_run_calls)
       OR EXISTS (SELECT 1 FROM knowledge_evidence) THEN
        RAISE EXCEPTION '015 已产生业务数据，禁止回滚（仅限无业务数据窗口）'
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- 0) 记录回滚操作本身（audit_log 只追加，不改迁移历史）
    EXECUTE $sql$
        INSERT INTO audit_log (actor, action, entity, entity_id, detail)
        VALUES ('migration-admin', 'rollback_015', 'schema_migrations', NULL,
                jsonb_build_object(
                    'script', 'maintenance/rollback/016_rollback_015.sql',
                    'at', now(),
                    'note', '手工回滚 015；schema_migrations 记录保持不变'))
    $sql$;

    -- 1) 017 的 TRUNCATE 守卫依赖 forbid_truncate()，CASCADE 一并移除
    EXECUTE 'DROP FUNCTION IF EXISTS forbid_truncate() CASCADE';

    -- 2) 视图
    EXECUTE 'DROP VIEW IF EXISTS v_affected_knowledge_by_source_status';

    -- 3) 审核守卫：删新触发器与新函数，恢复 015 之前的旧触发器
    EXECUTE 'DROP TRIGGER IF EXISTS knowledge_units_review_guard ON knowledge_units';
    EXECUTE 'DROP FUNCTION IF EXISTS guard_knowledge_review()';
    EXECUTE 'CREATE TRIGGER knowledge_units_ai_approval_guard
             BEFORE INSERT OR UPDATE ON knowledge_units
             FOR EACH ROW EXECUTE FUNCTION forbid_ai_auto_approval()';

    -- 4) 批次终态触发器与新函数
    EXECUTE 'DROP TRIGGER IF EXISTS extraction_runs_finalize ON extraction_runs';
    EXECUTE 'DROP FUNCTION IF EXISTS extraction_run_finalize_only()';

    -- 5) 新表（依赖倒序）
    EXECUTE 'DROP TABLE knowledge_evidence';
    EXECUTE 'DROP TABLE extraction_run_calls';
    EXECUTE 'DROP TABLE chunks';
    EXECUTE 'DROP TABLE extraction_runs';
    EXECUTE 'DROP TABLE documents';

    -- 6) sources.status 与索引
    EXECUTE 'DROP INDEX IF EXISTS sources_status_idx';
    EXECUTE 'ALTER TABLE sources DROP COLUMN status';

    RAISE NOTICE '015 回滚完成：结构已回到 014 基线；schema_migrations 未改动';
END $$;
