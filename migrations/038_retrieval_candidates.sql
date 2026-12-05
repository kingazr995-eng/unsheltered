-- 038 · Retrieval candidates linked to existing Evidence Review candidates
BEGIN;
CREATE TABLE retrieval_candidates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    candidate_id uuid NOT NULL REFERENCES extraction_candidates(id) ON DELETE RESTRICT,
    candidate_key text NOT NULL UNIQUE,
    query text NOT NULL,
    chunk_id uuid NOT NULL REFERENCES chunks(id) ON DELETE RESTRICT,
    source_id uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    model text NOT NULL,
    model_revision text NOT NULL,
    score double precision NOT NULL,
    rank integer NOT NULL CHECK (rank > 0),
    method text NOT NULL CHECK (method IN ('vector','hybrid')),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','accepted','rejected')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, candidate_key)
);
CREATE INDEX retrieval_candidates_project_idx ON retrieval_candidates (project_id, created_at DESC);
CREATE INDEX retrieval_candidates_candidate_idx ON retrieval_candidates (candidate_id);
CREATE INDEX retrieval_candidates_chunk_idx ON retrieval_candidates (chunk_id);
CREATE INDEX retrieval_candidates_source_idx ON retrieval_candidates (source_id);
CREATE INDEX retrieval_candidates_document_idx ON retrieval_candidates (document_id);

CREATE OR REPLACE FUNCTION retrieval_candidate_guard() RETURNS trigger AS $$
DECLARE
    c_source uuid;
BEGIN
    SELECT d.source_id INTO c_source FROM chunks c JOIN documents d ON d.id=c.document_id
     WHERE c.id=NEW.chunk_id;
    IF c_source IS NULL OR c_source <> NEW.source_id THEN
        RAISE EXCEPTION 'RetrievalCandidate Chunk/Source 不一致' USING ERRCODE='check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM project_sources
                   WHERE project_id=NEW.project_id AND source_id=c_source) THEN
        RAISE EXCEPTION 'RetrievalCandidate Source 未绑定项目' USING ERRCODE='check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER retrieval_candidate_guard BEFORE INSERT OR UPDATE ON retrieval_candidates
    FOR EACH ROW EXECUTE FUNCTION retrieval_candidate_guard();
COMMIT;
