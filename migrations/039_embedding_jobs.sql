-- 039 · Resumable, bounded embedding indexing jobs
BEGIN;
CREATE TABLE embedding_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    model text NOT NULL,
    model_revision text NOT NULL,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
    cursor_document_id uuid,
    cursor_ordinal integer,
    cursor_chunk_id uuid,
    total_chunks integer NOT NULL DEFAULT 0,
    processed integer NOT NULL DEFAULT 0,
    created integer NOT NULL DEFAULT 0,
    skipped integer NOT NULL DEFAULT 0,
    failed integer NOT NULL DEFAULT 0,
    last_error text,
    created_by text NOT NULL DEFAULT 'system',
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX embedding_jobs_project_idx ON embedding_jobs (project_id, created_at DESC);
CREATE UNIQUE INDEX embedding_jobs_one_running
    ON embedding_jobs (project_id, model, model_revision)
    WHERE status='running';

CREATE TABLE embedding_job_failures (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id uuid NOT NULL REFERENCES embedding_jobs(id) ON DELETE RESTRICT,
    chunk_id uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    error text NOT NULL,
    attempts integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX embedding_job_failures_job_idx ON embedding_job_failures (job_id, created_at);
CREATE INDEX embedding_job_failures_chunk_idx ON embedding_job_failures (chunk_id);
COMMIT;
