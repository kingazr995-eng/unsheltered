-- 016 · 回滚 015_research_pipeline.sql 的补偿迁移
--
-- ⚠️ 这是**回滚迁移**，不是常规前向迁移。默认（无 GUC 开关时）**什么都不做**，
--    只被迁移执行器记为"已应用"，以免 `migrate` 在正常部署时把刚建好的 015 结构删掉。
--
-- 用法（只在需要回滚时）：
--     PGOPTIONS='-c unsheltered.rollback_015=on' psql "$DSN" -f migrations/016_rollback_015.sql
--   或同一会话内：
--     SET unsheltered.rollback_015 = 'on';
--     \i migrations/016_rollback_015.sql
--
-- 前置条件（脚本会自行校验，不满足则抛错中止）：
--   1. 015 已应用；
--   2. 015 尚未产生任何业务数据（documents / chunks / extraction_runs /
--      extraction_run_calls / knowledge_evidence 全空）。
--
-- ⚠️ 固有代价：回滚会重建 015 之前的旧触发器 knowledge_units_ai_approval_guard，
--    其行为是"只要 provenance='ai' 且 review_state='approved' 就拒绝（含 UPDATE）"，
--    也就是**人工也无法审核通过任何 AI 卡片**。这是 015 修掉的 bug，回滚必然带回它。
--    若 015 已经进入真实审核流程，请勿回滚；改为保留 015/017 结构与守卫。
--
-- 回滚后若想重新应用 015/017，需先清掉本记录与 015/017 的记录：
--    DELETE FROM schema_migrations
--     WHERE version IN ('015_research_pipeline.sql', '016_rollback_015.sql',
--                       '017_review_guard_fixes.sql');
--
-- 本迁移按依赖逆序删除；不触碰 sources / knowledge_units 的既有数据。

DO $$
BEGIN
    -- 默认不执行：保证正常 migrate 不会把 015 结构删掉
    IF current_setting('unsheltered.rollback_015', true) IS DISTINCT FROM 'on' THEN
        RAISE NOTICE '016_rollback_015 已记录但未执行（需 unsheltered.rollback_015=on 才回滚）';
        RETURN;
    END IF;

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

    RAISE NOTICE '015 回滚完成：结构已回到 014 状态';
END $$;
