-- 009 · 向量索引（pgvector）
--
-- 维度 1024：对应 bge-m3 / multilingual-e5-large 这一档多语模型。
--
-- 重要：DeepSeek 官方 API 目前只提供对话与推理模型，**不提供 embeddings 接口**。
-- 所以向量必须来自别的来源，三选一：
--   a) 本地 bge-m3（不是大语言模型，符合「不部署本地 LLM」的约束）
--   b) 其他厂商的 embedding 接口
--   c) 先用 BM25 / 全文检索，向量留空
-- Phase 4 再定。表结构先留好，不阻塞其他阶段。
--
-- HNSW 在 pgvector 0.6.x 里已可用；生产镜像 pgvector/pgvector:pg16 自带。

CREATE INDEX knowledge_units_embedding_hnsw
    ON knowledge_units USING hnsw (embedding vector_cosine_ops);

-- 全文检索（中文需要分词插件，Phase 4 处理；先用 simple 配置保证可用）
CREATE INDEX knowledge_units_statement_fts
    ON knowledge_units USING gin (to_tsvector('simple', coalesce(statement, '')));
