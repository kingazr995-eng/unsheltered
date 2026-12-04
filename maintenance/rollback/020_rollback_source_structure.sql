-- 020_rollback_source_structure · 回滚 020（手工脚本，不是迁移）
--
-- 顺序：先回滚 020，再回滚 023（023 的 task_runs 被 parsing_runs.task_id 引用）。
-- 语义：撤销 020 新增的表/列/约束/索引/触发器，并按数据预检恢复 018/015 的旧约束。
-- 预检失败（如同一 file_sha256 多个版本、同一 source 多个 current）→ 整体中止，
--   不留下半套约束（脚本包在一个事务里）。回滚会丢失 020 新增列的数据，需先备份。
-- 不修改 schema_migrations（迁移历史不删、不伪造）。

BEGIN;

-- 1) drop 020 新增触发器
DROP TRIGGER IF EXISTS review_items_no_delete ON review_items;
DROP TRIGGER IF EXISTS parsing_runs_no_delete ON parsing_runs;
DROP TRIGGER IF EXISTS source_files_no_delete ON source_files;
DROP TRIGGER IF EXISTS source_external_ids_no_delete ON source_external_ids;

-- 2) drop 020 新增索引（documents/chunks）
DROP INDEX IF EXISTS chunks_obj_type_idx;
DROP INDEX IF EXISTS documents_source_file_idx;
DROP INDEX IF EXISTS documents_one_current_per_file_idx;
DROP INDEX IF EXISTS documents_file_sha256_current_uidx;

-- 3) drop 020 新增约束
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_source_file_hash_fkey;
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_source_file_id_check;
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_version_per_file_unique;
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_parsing_run_unique;

-- 4) 数据预检：旧约束/旧 CHECK 能否恢复（先预检，再做任何恢复 DDL）
DO $$
DECLARE
    dup_hash integer;
    dup_version integer;
    dup_current integer;
BEGIN
    SELECT count(*) INTO dup_hash FROM (
        SELECT file_sha256 FROM documents
         WHERE file_sha256 IS NOT NULL
         GROUP BY file_sha256 HAVING count(*) > 1
    ) d;
    IF dup_hash > 0 THEN
        RAISE EXCEPTION '020 回滚中止：% 组重复 file_sha256，无法恢复 018 全局唯一约束；请先人工处理版本数据', dup_hash;
    END IF;

    SELECT count(*) INTO dup_version FROM (
        SELECT source_id, version FROM documents
         GROUP BY source_id, version HAVING count(*) > 1
    ) d;
    IF dup_version > 0 THEN
        RAISE EXCEPTION '020 回滚中止：% 组重复 (source_id, version)，无法恢复 015 版本唯一约束', dup_version;
    END IF;

    SELECT count(*) INTO dup_current FROM (
        SELECT source_id FROM documents
         WHERE is_current GROUP BY source_id HAVING count(*) > 1
    ) d;
    IF dup_current > 0 THEN
        RAISE EXCEPTION '020 回滚中止：% 个 source 存在多个 current，无法恢复 015 单 current 索引', dup_current;
    END IF;

    IF EXISTS (SELECT 1 FROM documents WHERE parser IN ('pymupdf', 'pdfplumber')) THEN
        RAISE EXCEPTION '020 回滚中止：存在 pymupdf/pdfplumber 解析版本，旧 CHECK 不允许；请先人工迁移解析器标识';
    END IF;
    IF EXISTS (SELECT 1 FROM documents WHERE status = 'needs_review') THEN
        RAISE EXCEPTION '020 回滚中止：存在 needs_review 状态，旧 CHECK 不允许；请先人工处理';
    END IF;
END $$;

-- 5) 恢复 documents.parser/status 旧 CHECK
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_parser_check;
ALTER TABLE documents ADD CONSTRAINT documents_parser_check
    CHECK (parser IN ('mineru', 'docling', 'manual'));
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_status_check;
ALTER TABLE documents ADD CONSTRAINT documents_status_check
    CHECK (status IN ('pending', 'parsed', 'partial', 'failed'));

-- 6) 恢复 018 / 015 旧约束与索引
ALTER TABLE documents
    ADD CONSTRAINT documents_file_sha256_unique UNIQUE (file_sha256);
ALTER TABLE documents
    ADD CONSTRAINT documents_version_unique UNIQUE (source_id, version);
CREATE UNIQUE INDEX documents_one_current_idx ON documents (source_id) WHERE is_current;

-- 7) drop 020 新增列（documents/chunks）
ALTER TABLE documents DROP COLUMN IF EXISTS parsing_run_id;
ALTER TABLE documents DROP COLUMN IF EXISTS source_file_id;
ALTER TABLE chunks DROP COLUMN IF EXISTS table_data;
ALTER TABLE chunks DROP COLUMN IF EXISTS structure_status;
ALTER TABLE chunks DROP COLUMN IF EXISTS ranges;
ALTER TABLE chunks DROP COLUMN IF EXISTS level;
ALTER TABLE chunks DROP COLUMN IF EXISTS obj_type;

-- 8) drop 020 新增表（依赖顺序）
DROP TABLE IF EXISTS review_items;
DROP TABLE IF EXISTS parsing_runs;
DROP TABLE IF EXISTS source_files;
DROP TABLE IF EXISTS source_external_ids;

-- 9) drop sources 新增列
ALTER TABLE sources DROP COLUMN IF EXISTS collected_at;
ALTER TABLE sources DROP COLUMN IF EXISTS published_at;

COMMIT;
