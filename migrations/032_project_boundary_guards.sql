-- 032 · A1: findings relations/substitution must stay inside one project.
BEGIN;

CREATE OR REPLACE FUNCTION guard_finding_substitution_project() RETURNS trigger AS $$
DECLARE
    old_project text;
BEGIN
    IF NEW.supersedes_finding_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT project_id INTO old_project FROM research_findings WHERE id=NEW.supersedes_finding_id;
    IF old_project IS NULL OR old_project <> NEW.project_id THEN
        RAISE EXCEPTION 'Finding 修订必须属于同一 project_id' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS research_findings_substitution_project ON research_findings;
CREATE TRIGGER research_findings_substitution_project
    BEFORE INSERT OR UPDATE ON research_findings
    FOR EACH ROW EXECUTE FUNCTION guard_finding_substitution_project();

CREATE OR REPLACE FUNCTION guard_finding_relation_project() RETURNS trigger AS $$
DECLARE
    a_project text;
    b_project text;
BEGIN
    SELECT project_id INTO a_project FROM research_findings WHERE id=NEW.from_finding;
    SELECT project_id INTO b_project FROM research_findings WHERE id=NEW.to_finding;
    IF a_project IS NULL OR b_project IS NULL OR a_project <> b_project THEN
        RAISE EXCEPTION 'Finding 关系必须属于同一 project_id' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS finding_relations_project_guard ON finding_relations;
CREATE TRIGGER finding_relations_project_guard
    BEFORE INSERT ON finding_relations
    FOR EACH ROW EXECUTE FUNCTION guard_finding_relation_project();
COMMIT;
