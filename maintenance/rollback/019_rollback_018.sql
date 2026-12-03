-- 019_rollback_018 · 回滚 018（手工维护脚本）
--
-- ⚠️ 本文件**不是迁移**，不在 migrations/ 目录，不参与迁移序列：
--    普通 `python -m unsheltered migrate` 不会扫描、执行或登记它。
--    必须手工执行：
--
--        psql "$DSN" -f maintenance/rollback/019_rollback_018.sql
--
-- 回滚内容：删除 018 加的唯一约束 `documents_file_sha256_unique`。
--   * 不丢数据（DROP CONSTRAINT 只删约束与其唯一索引）；
--   * 丢失的是"数据库级唯一保证"，回退到"仅应用层查重"的状态；
--   * 迁移历史：**不删除、不伪造** schema_migrations 记录（018 记录仍在）；
--     回滚动作本身写入 audit_log(action='rollback_018')，可追溯。
--
-- 前提：无硬性前提（任何时刻都可回滚），但要清楚回滚后并发窗口重新打开。
-- 回滚后若想重新应用 018，需人工处理 018 的迁移记录（本脚本不做）。

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'documents_file_sha256_unique'
           AND conrelid = 'documents'::regclass
    ) THEN
        RAISE NOTICE '018 未应用（约束 documents_file_sha256_unique 不存在），无需回滚';
        RETURN;
    END IF;

    EXECUTE 'ALTER TABLE documents DROP CONSTRAINT documents_file_sha256_unique';

    EXECUTE $sql$
        INSERT INTO audit_log (actor, action, entity, entity_id, detail)
        VALUES ('migration-admin', 'rollback_018', 'schema_migrations', NULL,
                jsonb_build_object(
                    'script', 'maintenance/rollback/019_rollback_018.sql',
                    'at', now(),
                    'note', '手工回滚 018（删除 documents_file_sha256_unique）；schema_migrations 未改动'))
    $sql$;

    RAISE NOTICE '018 回滚完成：唯一约束已删除，数据未改动，迁移记录未改动';
END $$;
