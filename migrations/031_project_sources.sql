-- 031 · Formal Project-Source binding (A1)
-- Project metadata remains project-scoped JSON; this table is the database
-- security boundary for source/evidence/finding ownership.
BEGIN;

CREATE TABLE project_sources (
    project_id  text NOT NULL CHECK (length(btrim(project_id)) BETWEEN 1 AND 80),
    source_id   uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    bound_at    timestamptz NOT NULL DEFAULT now(),
    bound_by    text NOT NULL DEFAULT 'system',
    PRIMARY KEY (project_id, source_id)
);
CREATE INDEX project_sources_source_idx ON project_sources (source_id);
CREATE INDEX project_sources_project_idx ON project_sources (project_id);

-- Findings must always carry a project; existing rows with NULL are legacy and
-- are not silently assigned. New writes are checked in service + trigger below.
CREATE OR REPLACE FUNCTION guard_finding_project_required() RETURNS trigger AS $$
BEGIN
    IF NEW.project_id IS NULL OR length(btrim(NEW.project_id)) = 0 THEN
        RAISE EXCEPTION 'Finding 必须有 project_id' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS research_findings_project_required ON research_findings;
CREATE TRIGGER research_findings_project_required
    BEFORE INSERT OR UPDATE ON research_findings
    FOR EACH ROW EXECUTE FUNCTION guard_finding_project_required();

-- A finding may only link evidence whose source is bound to the finding project.
CREATE OR REPLACE FUNCTION guard_finding_evidence_project() RETURNS trigger AS $$
DECLARE
    f_project text;
    e_source uuid;
BEGIN
    SELECT project_id INTO f_project FROM research_findings WHERE id=NEW.finding_id;
    SELECT u.source_id INTO e_source FROM knowledge_evidence e
      JOIN knowledge_units u ON u.id=e.knowledge_unit_id WHERE e.id=NEW.evidence_id;
    IF f_project IS NULL OR e_source IS NULL THEN
        RAISE EXCEPTION 'Finding 或 Evidence 归属不完整' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM project_sources
                   WHERE project_id=f_project AND source_id=e_source) THEN
        RAISE EXCEPTION 'Evidence Source 未绑定到 Finding 项目'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS finding_evidence_project_guard ON finding_evidence;
CREATE TRIGGER finding_evidence_project_guard
    BEFORE INSERT ON finding_evidence
    FOR EACH ROW EXECUTE FUNCTION guard_finding_evidence_project();

COMMIT;
