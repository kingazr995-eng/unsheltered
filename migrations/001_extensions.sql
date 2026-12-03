-- 001 · 扩展
--
-- 只需要 pgvector。
-- gen_random_uuid() 从 PostgreSQL 13 起是核心函数，不再依赖 pgcrypto
-- （早期笔记里常见的 `CREATE EXTENSION pgcrypto` 是历史习惯，留着反而多一个失败点）。
--
-- 生产镜像：pgvector/pgvector:pg16（自带 vector）
-- 测试环境：pgserver 内嵌 PG 16.2 + vector 0.6.2
CREATE EXTENSION IF NOT EXISTS vector;
