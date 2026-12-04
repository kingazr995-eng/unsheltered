-- 020 · 资料 / 原始文件 / 解析运行 / 结构化对象 / 复核项（A 批）
--
-- 依赖：003(sources), 015(documents/chunks), 023(task_runs)
-- 顺序：023 必须先于本迁移（parsing_runs.task_id → task_runs）。
-- 约束生命周期：018 的 documents_file_sha256_unique 由本迁移替换，
--   回滚脚本按数据预检恢复；详见 docs/architecture-v2 数据模型 §9。
--
-- 预检：当前设计假定 documents 为空（0 行）。若已有数据且无法回填
--   source_file_id，本迁移必须中止，不静默放行。

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM documents) THEN
        RAISE EXCEPTION '020 预检失败：documents 已有数据；需先回填 source_file_id 再迁移';
    END IF;
END $$;

-- §1 来源补充字段（Raw 元数据）
ALTER TABLE sources ADD COLUMN published_at timestamptz;
ALTER TABLE sources ADD COLUMN collected_at timestamptz;

-- §2 外部标识（作品级去重）
CREATE TABLE source_external_ids (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id        uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    scheme           text NOT NULL
                     CHECK (scheme IN ('isbn13', 'isbn10', 'doi', 'url', 'arxiv',
                                       'news_id', 'video_id', 'other')),
    value            text NOT NULL CHECK (length(btrim(value)) > 0),
    normalized_value text NOT NULL CHECK (length(btrim(normalized_value)) > 0),
    created_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT source_external_ids_unique UNIQUE (scheme, normalized_value)
);
CREATE INDEX source_external_ids_source_idx ON source_external_ids (source_id);

-- §3 原始文件（Raw 层，内容寻址）
CREATE TABLE source_files (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id     uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    sha256        char(64) NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes    bigint NOT NULL CHECK (size_bytes > 0),
    mime          text NOT NULL CHECK (length(btrim(mime)) > 0),
    storage_path  text NOT NULL CHECK (length(btrim(storage_path)) > 0),
    role          text NOT NULL DEFAULT 'original'
                  CHECK (role IN ('original', 'scan', 'transcript', 'subtitle',
                                  'supplement', 'cover')),
    origin        jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT source_files_id_sha256_unique UNIQUE (id, sha256)
);
CREATE INDEX source_files_source_idx ON source_files (source_id);

-- §4 解析运行（每次尝试一行）
CREATE TABLE parsing_runs (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_file_id         uuid NOT NULL REFERENCES source_files(id) ON DELETE RESTRICT,
    task_id                uuid REFERENCES task_runs(id) ON DELETE RESTRICT,
    parser                 text NOT NULL
                           CHECK (parser IN ('pymupdf', 'pdfplumber', 'docling', 'mineru', 'manual')),
    parser_version         text NOT NULL CHECK (length(btrim(parser_version)) > 0),
    params                 jsonb NOT NULL DEFAULT '{}'::jsonb,
    params_sha256          char(64) NOT NULL CHECK (params_sha256 ~ '^[0-9a-f]{64}$'),
    status                 text NOT NULL DEFAULT 'queued'
                           CHECK (status IN ('queued', 'running', 'succeeded', 'partial',
                                             'failed', 'canceled')),
    evidence_manifest      jsonb NOT NULL DEFAULT '{}'::jsonb,
    warnings               jsonb NOT NULL DEFAULT '[]'::jsonb,
    error_class            text,
    error_message_redacted text,
    started_at             timestamptz,
    finished_at            timestamptz,
    created_by             text NOT NULL CHECK (length(btrim(created_by)) > 0),
    created_at             timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT parsing_runs_failed_needs_class CHECK (status <> 'failed' OR error_class IS NOT NULL),
    CONSTRAINT parsing_runs_terminal_iff_finished
        CHECK ((status IN ('queued', 'running')) = (finished_at IS NULL))
);
CREATE INDEX parsing_runs_file_idx ON parsing_runs (source_file_id, created_at DESC);
CREATE INDEX parsing_runs_status_idx ON parsing_runs (status);
CREATE INDEX parsing_runs_task_idx ON parsing_runs (task_id);

-- §5 复核项（解析异常/低置信，独立于知识证据复核）
CREATE TABLE review_items (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    stable_id       char(16) NOT NULL UNIQUE CHECK (stable_id ~ '^[0-9a-f]{16}$'),
    document_id     uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    parsing_run_id  uuid REFERENCES parsing_runs(id) ON DELETE RESTRICT,
    page_start      integer NOT NULL CHECK (page_start >= 1),
    element_type    text NOT NULL CHECK (length(btrim(element_type)) > 0),
    source_ranges   jsonb NOT NULL DEFAULT '[]'::jsonb,
    reason          text NOT NULL CHECK (length(btrim(reason)) > 0),
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'accepted', 'rejected', 'resolved')),
    reviewer        text,
    reviewed_at     timestamptz,
    notes           text,
    text_preview    text NOT NULL CHECK (length(text_preview) <= 200),
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX review_items_status_idx ON review_items (status, created_at);
CREATE INDEX review_items_document_idx ON review_items (document_id);
CREATE INDEX review_items_parsing_run_idx ON review_items (parsing_run_id);

-- §6 documents：解析版本 + 归属文件 + 约束替换
ALTER TABLE documents
    ADD COLUMN source_file_id uuid REFERENCES source_files(id) ON DELETE RESTRICT;
ALTER TABLE documents
    ADD COLUMN parsing_run_id uuid REFERENCES parsing_runs(id) ON DELETE RESTRICT;

ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_file_sha256_unique;
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_version_unique;
DROP INDEX IF EXISTS documents_one_current_idx;

ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_parser_check;
ALTER TABLE documents ADD CONSTRAINT documents_parser_check
    CHECK (parser IN ('mineru', 'docling', 'manual', 'pymupdf', 'pdfplumber'));
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_status_check;
ALTER TABLE documents ADD CONSTRAINT documents_status_check
    CHECK (status IN ('pending', 'parsed', 'partial', 'failed', 'needs_review'));

ALTER TABLE documents
    ADD CONSTRAINT documents_parsing_run_unique UNIQUE (parsing_run_id);
ALTER TABLE documents
    ADD CONSTRAINT documents_version_per_file_unique UNIQUE (source_file_id, version);
ALTER TABLE documents
    ADD CONSTRAINT documents_source_file_id_check
    CHECK (source_file_id IS NULL OR file_sha256 IS NOT NULL);
ALTER TABLE documents
    ADD CONSTRAINT documents_source_file_hash_fkey
    FOREIGN KEY (source_file_id, file_sha256)
    REFERENCES source_files (id, sha256) ON DELETE RESTRICT;
CREATE UNIQUE INDEX documents_one_current_per_file_idx
    ON documents (source_file_id) WHERE is_current AND source_file_id IS NOT NULL;
CREATE UNIQUE INDEX documents_file_sha256_current_uidx
    ON documents (file_sha256) WHERE is_current;
CREATE INDEX documents_source_file_idx ON documents (source_file_id);

-- §7 chunks：结构化对象维度（kind 保留兼容）
ALTER TABLE chunks ADD COLUMN obj_type text NOT NULL DEFAULT 'body_text'
    CHECK (obj_type IN ('body_text', 'heading', 'table', 'footnote',
                        'header', 'footer', 'image', 'text_region'));
ALTER TABLE chunks ADD COLUMN level smallint
    CHECK (level IS NULL OR (level >= 1 AND level <= 6));
ALTER TABLE chunks ADD COLUMN ranges jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(ranges) = 'array');
ALTER TABLE chunks ADD COLUMN structure_status text NOT NULL DEFAULT 'confirmed'
    CHECK (structure_status IN ('confirmed', 'provisional', 'unresolved', 'review_required'));
ALTER TABLE chunks ADD COLUMN table_data jsonb;
CREATE INDEX chunks_obj_type_idx ON chunks (document_id, obj_type);

-- §8 Raw 不可删除守卫
CREATE TRIGGER source_external_ids_no_delete
    BEFORE DELETE ON source_external_ids FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER source_files_no_delete
    BEFORE DELETE ON source_files FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER parsing_runs_no_delete
    BEFORE DELETE ON parsing_runs FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER review_items_no_delete
    BEFORE DELETE ON review_items FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
