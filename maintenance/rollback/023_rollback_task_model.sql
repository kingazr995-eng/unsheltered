-- 023_rollback_task_model · 回滚 023（手工脚本，不是迁移）
-- 前提：020 已回滚（否则 parsing_runs.task_id 外键阻止 DROP task_runs）。

BEGIN;

DROP INDEX IF EXISTS extraction_runs_task_idx;
ALTER TABLE extraction_runs DROP COLUMN IF EXISTS task_id;

DROP INDEX IF EXISTS model_calls_task_idx;
ALTER TABLE model_calls DROP COLUMN IF EXISTS budget_reservation_id;
ALTER TABLE model_calls DROP COLUMN IF EXISTS task_id;

DROP TABLE IF EXISTS task_profiles;
DROP TABLE IF EXISTS task_runs;

COMMIT;
