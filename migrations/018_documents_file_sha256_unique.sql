-- 018 · 文档文件哈希的数据库级唯一约束
--
-- 依赖：015（documents 表）
--
-- 语义（显式声明，不靠读者猜）：
--   * 普通 UNIQUE：PostgreSQL 默认把 NULL 视为互不相同 →
--     多个 file_sha256 IS NULL 的行可以共存（历史"尚未登记哈希"的行不冲突）；
--   * 非 NULL 值全局唯一（跨 source_id），同一文件内容只能登记一次；
--   * 不新增格式约束：015 已有
--     CHECK (file_sha256 IS NULL OR file_sha256 ~ '^[0-9a-f]{64}$')，
--     本迁移沿用 char(64) + 小写十六进制，保持全库一致。
--
-- 回填：无。当前 documents 为 0 行；NULL 保持 NULL，不推测、不占位。
-- 若库中已存在重复非空哈希，本迁移会失败并整体回滚——先跑预检 SQL，
-- 由人工决定保留哪一条，不要自动删改数据。

ALTER TABLE documents
    ADD CONSTRAINT documents_file_sha256_unique UNIQUE (file_sha256);

COMMENT ON CONSTRAINT documents_file_sha256_unique ON documents IS
    '同一文件内容只能登记一次；NULL 表示尚未登记哈希，可多行共存（PG 默认 NULL 互不相同）';
