-- 037 · Embedding model/revision isolation + project ownership
BEGIN;
ALTER TABLE chunk_embeddings ADD COLUMN project_id text;
ALTER TABLE chunk_embeddings ALTER COLUMN project_id SET NOT NULL;
ALTER TABLE chunk_embeddings DROP CONSTRAINT IF EXISTS chunk_embeddings_chunk_id_model_content_sha256_key;
ALTER TABLE chunk_embeddings ADD CONSTRAINT chunk_embeddings_project_unique
    UNIQUE (chunk_id, model, content_sha256, project_id);
CREATE INDEX chunk_embeddings_project_idx ON chunk_embeddings (project_id);
CREATE INDEX chunk_embeddings_model_idx ON chunk_embeddings (model, model_revision, status);

CREATE OR REPLACE FUNCTION chunk_embedding_guard() RETURNS trigger AS $$
DECLARE
    c_source uuid;
    bound boolean;
BEGIN
    SELECT d.source_id INTO c_source FROM chunks c JOIN documents d ON d.id=c.document_id
     WHERE c.id=NEW.chunk_id;
    IF c_source IS NULL THEN
        RAISE EXCEPTION 'Chunk 不存在' USING ERRCODE='check_violation';
    END IF;
    SELECT EXISTS (SELECT 1 FROM project_sources
                   WHERE project_id=NEW.project_id AND source_id=c_source) INTO bound;
    IF NOT bound THEN
        RAISE EXCEPTION 'Embedding Chunk Source 未绑定到项目' USING ERRCODE='check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS chunk_embeddings_guard ON chunk_embeddings;
CREATE TRIGGER chunk_embeddings_guard BEFORE INSERT OR UPDATE ON chunk_embeddings
    FOR EACH ROW EXECUTE FUNCTION chunk_embedding_guard();
COMMIT;
