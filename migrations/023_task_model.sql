-- 023 · 任务与模型任务表（A 批 schema，必须先于 020）
--
-- 顺序：本迁移创建 task_runs；020 的 parsing_runs.task_id 外键依赖它。
-- 因此 migrations/APPLY_ORDER 把本文件排在 020 之前。
--
-- 本迁移只建 schema，不写业务数据。

CREATE TABLE task_runs (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_type              text NOT NULL
                           CHECK (task_type IN ('ingest', 'parse', 'extract', 'index',
                                                'research', 'produce', 'backup', 'reindex', 'verify')),
    status                 text NOT NULL DEFAULT 'queued'
                           CHECK (status IN ('queued', 'running', 'succeeded', 'partial',
                                             'failed', 'canceled', 'needs_review')),
    idempotency_key        text NOT NULL UNIQUE
                           CHECK (length(btrim(idempotency_key)) > 0),
    input                  jsonb NOT NULL DEFAULT '{}'::jsonb,
    output                 jsonb,
    parent_task_id         uuid REFERENCES task_runs(id) ON DELETE RESTRICT,
    attempts               integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts           integer NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    error_class            text,
    error_message_redacted text,
    cost_usd               numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    created_by             text NOT NULL CHECK (length(btrim(created_by)) > 0),
    created_at             timestamptz NOT NULL DEFAULT now(),
    started_at             timestamptz,
    finished_at            timestamptz,
    heartbeat_at           timestamptz,
    CONSTRAINT task_runs_attempts_le_max CHECK (attempts <= max_attempts),
    CONSTRAINT task_runs_failed_needs_class CHECK (status <> 'failed' OR error_class IS NOT NULL),
    CONSTRAINT task_runs_terminal_iff_finished
        CHECK ((status IN ('queued', 'running')) = (finished_at IS NULL))
);

COMMENT ON TABLE task_runs IS
    '任务状态机（DB 队列）：queued/running/终态；幂等键唯一；A 批只用 parse 类型。';

CREATE INDEX task_runs_status_created_idx ON task_runs (status, created_at);
CREATE INDEX task_runs_type_status_idx ON task_runs (task_type, status);
CREATE INDEX task_runs_parent_idx ON task_runs (parent_task_id);

CREATE TABLE task_profiles (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_type      text NOT NULL
                   CHECK (task_type IN ('ingest', 'parse', 'extract', 'index',
                                        'research', 'produce', 'backup', 'reindex', 'verify')),
    provider       text NOT NULL CHECK (length(btrim(provider)) > 0),
    model          text NOT NULL CHECK (length(btrim(model)) > 0),
    params         jsonb NOT NULL DEFAULT '{}'::jsonb,
    prompt_key     text,
    max_cost_usd   numeric(12, 6) CHECK (max_cost_usd IS NULL OR max_cost_usd >= 0),
    timeout_ms     integer CHECK (timeout_ms IS NULL OR timeout_ms > 0),
    active         boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE task_profiles IS
    '任务→供应商/模型/参数/预算配置；A 批不写入模型配置，仅建表。';

CREATE UNIQUE INDEX task_profiles_active_unique
    ON task_profiles (task_type, provider, model) WHERE active;

CREATE TRIGGER task_profiles_touch
    BEFORE UPDATE ON task_profiles FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- 任务与既有调用/抽取记录的关联
ALTER TABLE model_calls
    ADD COLUMN task_id uuid REFERENCES task_runs(id) ON DELETE RESTRICT;
ALTER TABLE model_calls
    ADD COLUMN budget_reservation_id uuid REFERENCES budget_reservations(id) ON DELETE RESTRICT;
CREATE INDEX model_calls_task_idx ON model_calls (task_id);

ALTER TABLE extraction_runs
    ADD COLUMN task_id uuid REFERENCES task_runs(id) ON DELETE RESTRICT;
CREATE INDEX extraction_runs_task_idx ON extraction_runs (task_id);
