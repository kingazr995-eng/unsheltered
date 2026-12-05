-- 033 · A2: formal Conflict / ConflictEvidence / ConflictHistory
BEGIN;

CREATE TABLE conflicts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL CHECK (length(btrim(project_id)) BETWEEN 1 AND 80),
    legacy_key text,
    issue text NOT NULL CHECK (length(btrim(issue)) BETWEEN 1 AND 500),
    description text,
    claim_a text NOT NULL,
    claim_b text NOT NULL,
    conflict_type text NOT NULL DEFAULT 'definition'
        CHECK (conflict_type IN ('definition','period','unit','geography','source_quality',
                                 'causal_interpretation','statistical_scope','value','other')),
    status text NOT NULL DEFAULT 'unresolved'
        CHECK (status IN ('unresolved','retained','resolved','needs_investigation')),
    resolution text,
    resolution_reason text,
    resolved_by text,
    resolved_at timestamptz,
    created_by text NOT NULL DEFAULT 'system',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    UNIQUE (project_id, legacy_key)
);
CREATE INDEX conflicts_project_idx ON conflicts (project_id, created_at DESC);
CREATE INDEX conflicts_status_idx ON conflicts (status);

CREATE TABLE conflict_evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conflict_id uuid NOT NULL REFERENCES conflicts(id) ON DELETE RESTRICT,
    evidence_id uuid NOT NULL REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    finding_id uuid REFERENCES research_findings(id) ON DELETE RESTRICT,
    source_id uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    side text NOT NULL CHECK (side IN ('a','b','support','refute','context')),
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conflict_id, evidence_id, side)
);
CREATE INDEX conflict_evidence_conflict_idx ON conflict_evidence (conflict_id);
CREATE INDEX conflict_evidence_evidence_idx ON conflict_evidence (evidence_id);
CREATE INDEX conflict_evidence_finding_idx ON conflict_evidence (finding_id);
CREATE INDEX conflict_evidence_source_idx ON conflict_evidence (source_id);

CREATE TABLE conflict_history (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conflict_id uuid NOT NULL REFERENCES conflicts(id) ON DELETE RESTRICT,
    action text NOT NULL CHECK (action IN ('create','add_evidence','remove_evidence',
                                           'resolve','reopen','status','version')),
    from_status text,
    to_status text,
    resolution text,
    reason text,
    reviewer text,
    actor text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX conflict_history_conflict_idx ON conflict_history (conflict_id, created_at);

CREATE OR REPLACE FUNCTION conflict_evidence_guard() RETURNS trigger AS $$
DECLARE
    c_project text;
    e_source uuid;
    f_project text;
BEGIN
    SELECT project_id INTO c_project FROM conflicts WHERE id=NEW.conflict_id;
    SELECT u.source_id INTO e_source FROM knowledge_evidence e
      JOIN knowledge_units u ON u.id=e.knowledge_unit_id WHERE e.id=NEW.evidence_id;
    IF c_project IS NULL OR e_source IS NULL THEN
        RAISE EXCEPTION 'Conflict/Evidence 归属不完整' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.source_id <> e_source THEN
        RAISE EXCEPTION 'ConflictEvidence.source_id 与 Evidence 来源不一致'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM project_sources
                   WHERE project_id=c_project AND source_id=e_source) THEN
        RAISE EXCEPTION 'Evidence Source 未绑定到 Conflict 项目'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.finding_id IS NOT NULL THEN
        SELECT project_id INTO f_project FROM research_findings WHERE id=NEW.finding_id;
        IF f_project IS NULL OR f_project <> c_project THEN
            RAISE EXCEPTION 'ConflictEvidence Finding 不属于同一项目'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER conflict_evidence_project_guard
    BEFORE INSERT OR UPDATE ON conflict_evidence
    FOR EACH ROW EXECUTE FUNCTION conflict_evidence_guard();

CREATE OR REPLACE FUNCTION conflict_history_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ConflictHistory 只允许 INSERT，不允许 %', TG_OP
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER conflict_history_no_mutation
    BEFORE UPDATE OR DELETE ON conflict_history
    FOR EACH ROW EXECUTE FUNCTION conflict_history_immutable();
CREATE TRIGGER conflict_history_no_truncate
    BEFORE TRUNCATE ON conflict_history
    FOR EACH STATEMENT EXECUTE FUNCTION conflict_history_immutable();

CREATE OR REPLACE FUNCTION conflict_status_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Conflict 不允许 DELETE' USING ERRCODE='check_violation';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status='unresolved' AND NEW.status IN ('retained','resolved','needs_investigation'))
        OR (OLD.status='needs_investigation' AND NEW.status IN ('unresolved','retained','resolved'))
        OR (OLD.status IN ('retained','resolved') AND NEW.status='unresolved')
        OR (OLD.status='retained' AND NEW.status='resolved')
    ) THEN
        RAISE EXCEPTION '非法 Conflict 状态转换：% → %', OLD.status, NEW.status
            USING ERRCODE='check_violation';
    END IF;
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER conflicts_status_guard
    BEFORE UPDATE OR DELETE ON conflicts
    FOR EACH ROW EXECUTE FUNCTION conflict_status_guard();
CREATE TRIGGER conflicts_no_truncate
    BEFORE TRUNCATE ON conflicts
    FOR EACH STATEMENT EXECUTE FUNCTION conflict_history_immutable();
COMMIT;
