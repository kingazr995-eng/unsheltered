-- 036 · Chunk embeddings (real 1024-dim multilingual model; pgvector)
BEGIN;
CREATE TABLE chunk_embeddings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    chunk_id uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    model text NOT NULL,
    model_revision text NOT NULL,
    dim integer NOT NULL CHECK (dim = 1024),
    content_sha256 char(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    embedding vector(1024) NOT NULL,
    status text NOT NULL DEFAULT 'current' CHECK (status IN ('current','stale')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chunk_id, model, content_sha256)
);
CREATE INDEX chunk_embeddings_chunk_idx ON chunk_embeddings (chunk_id);
CREATE INDEX chunk_embeddings_hnsw ON chunk_embeddings
    USING hnsw (embedding vector_cosine_ops);

CREATE OR REPLACE FUNCTION chunk_embedding_project_guard() RETURNS trigger AS $$
DECLARE
    c_source uuid;
BEGIN
    SELECT d.source_id INTO c_source FROM chunks c JOIN documents d ON d.id=c.document_id
     WHERE c.id=NEW.chunk_id;
    IF c_source IS NULL THEN
        RAISE EXCEPTION 'Chunk 不存在' USING ERRCODE='check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER chunk_embeddings_guard BEFORE INSERT ON chunk_embeddings
    FOR EACH ROW EXECUTE FUNCTION chunk_embedding_project_guard();
COMMIT;
