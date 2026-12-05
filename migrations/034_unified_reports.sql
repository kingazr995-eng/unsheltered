-- 034 · A3 unified Report/Version/Section/Paragraph model
BEGIN;

CREATE TABLE reports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL CHECK (length(btrim(project_id)) BETWEEN 1 AND 80),
    title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 500),
    legacy_key text,
    report_type text NOT NULL DEFAULT 'research'
        CHECK (report_type IN ('research','evidence','findings','other')),
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','in_review','published','archived')),
    current_version integer,
    created_by text NOT NULL DEFAULT 'system',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reports_project_idx ON reports (project_id, created_at DESC);
CREATE UNIQUE INDEX reports_legacy_key_unique ON reports (project_id, legacy_key)
    WHERE legacy_key IS NOT NULL;

CREATE TABLE report_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id uuid NOT NULL REFERENCES reports(id) ON DELETE RESTRICT,
    version integer NOT NULL CHECK (version > 0),
    snapshot jsonb NOT NULL,
    change_summary text NOT NULL DEFAULT '',
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    parent_version_id uuid REFERENCES report_versions(id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','final','archived')),
    UNIQUE (report_id, version),
    UNIQUE (report_id, parent_version_id)
);
CREATE INDEX report_versions_report_idx ON report_versions (report_id, version DESC);

CREATE TABLE report_sections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_version_id uuid NOT NULL REFERENCES report_versions(id) ON DELETE RESTRICT,
    ordinal integer NOT NULL CHECK (ordinal >= 1),
    title text NOT NULL,
    UNIQUE (report_version_id, ordinal)
);
CREATE INDEX report_sections_version_idx ON report_sections (report_version_id);

CREATE TABLE report_paragraphs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    section_id uuid NOT NULL REFERENCES report_sections(id) ON DELETE RESTRICT,
    ordinal integer NOT NULL CHECK (ordinal >= 1),
    body text NOT NULL,
    finding_id uuid REFERENCES research_findings(id) ON DELETE RESTRICT,
    evidence_id uuid REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    relation text CHECK (relation IN ('supports','refutes','context','claim','inference')),
    locator text,
    UNIQUE (section_id, ordinal)
);
CREATE INDEX report_paragraphs_section_idx ON report_paragraphs (section_id);
CREATE INDEX report_paragraphs_finding_idx ON report_paragraphs (finding_id);
CREATE INDEX report_paragraphs_evidence_idx ON report_paragraphs (evidence_id);

CREATE TABLE report_findings (
    report_version_id uuid NOT NULL REFERENCES report_versions(id) ON DELETE RESTRICT,
    finding_id uuid NOT NULL REFERENCES research_findings(id) ON DELETE RESTRICT,
    relation text NOT NULL DEFAULT 'supports'
        CHECK (relation IN ('supports','refutes','context','inference')),
    PRIMARY KEY (report_version_id, finding_id, relation)
);
CREATE INDEX report_findings_finding_idx ON report_findings (finding_id);

CREATE TABLE report_evidence (
    report_version_id uuid NOT NULL REFERENCES report_versions(id) ON DELETE RESTRICT,
    evidence_id uuid NOT NULL REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    finding_id uuid REFERENCES research_findings(id) ON DELETE RESTRICT,
    relation text NOT NULL DEFAULT 'supports'
        CHECK (relation IN ('supports','refutes','context')),
    PRIMARY KEY (report_version_id, evidence_id, relation)
);
CREATE INDEX report_evidence_evidence_idx ON report_evidence (evidence_id);
CREATE INDEX report_evidence_finding_idx ON report_evidence (finding_id);

CREATE TABLE report_conflicts (
    report_version_id uuid NOT NULL REFERENCES report_versions(id) ON DELETE RESTRICT,
    conflict_id uuid NOT NULL REFERENCES conflicts(id) ON DELETE RESTRICT,
    role text NOT NULL DEFAULT 'unresolved'
        CHECK (role IN ('unresolved','resolved','retained','context')),
    PRIMARY KEY (report_version_id, conflict_id)
);
CREATE INDEX report_conflicts_conflict_idx ON report_conflicts (conflict_id);

-- Cross-project guards.
CREATE OR REPLACE FUNCTION report_version_project(_version uuid) RETURNS text AS $$
    SELECT r.project_id FROM report_versions v JOIN reports r ON r.id=v.report_id WHERE v.id=_version;
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION report_ref_guard() RETURNS trigger AS $$
DECLARE
    p_project text;
    e_source uuid;
    f_project text;
    c_project text;
BEGIN
    p_project := report_version_project(NEW.report_version_id);
    IF p_project IS NULL THEN
        RAISE EXCEPTION 'ReportVersion 不存在' USING ERRCODE='check_violation';
    END IF;
    IF TG_TABLE_NAME IN ('report_evidence') THEN
        SELECT u.source_id INTO e_source FROM knowledge_evidence e
          JOIN knowledge_units u ON u.id=e.knowledge_unit_id WHERE e.id=NEW.evidence_id;
        IF e_source IS NULL OR NOT EXISTS (SELECT 1 FROM project_sources
              WHERE project_id=p_project AND source_id=e_source) THEN
            RAISE EXCEPTION 'Report Evidence 跨项目或未绑定' USING ERRCODE='check_violation';
        END IF;
    END IF;
    IF TG_TABLE_NAME IN ('report_findings') THEN
        SELECT project_id INTO f_project FROM research_findings WHERE id=NEW.finding_id;
        IF f_project IS NULL OR f_project <> p_project THEN
            RAISE EXCEPTION 'Report Finding 跨项目' USING ERRCODE='check_violation';
        END IF;
    END IF;
    IF TG_TABLE_NAME IN ('report_conflicts') THEN
        SELECT project_id INTO c_project FROM conflicts WHERE id=NEW.conflict_id;
        IF c_project IS NULL OR c_project <> p_project THEN
            RAISE EXCEPTION 'Report Conflict 跨项目' USING ERRCODE='check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER report_findings_project_guard BEFORE INSERT ON report_findings
    FOR EACH ROW EXECUTE FUNCTION report_ref_guard();
CREATE TRIGGER report_evidence_project_guard BEFORE INSERT ON report_evidence
    FOR EACH ROW EXECUTE FUNCTION report_ref_guard();
CREATE TRIGGER report_conflicts_project_guard BEFORE INSERT ON report_conflicts
    FOR EACH ROW EXECUTE FUNCTION report_ref_guard();

CREATE OR REPLACE FUNCTION report_paragraph_guard() RETURNS trigger AS $$
DECLARE
    p_project text;
    f_project text;
    e_source uuid;
BEGIN
    SELECT r.project_id INTO p_project FROM report_sections s
      JOIN report_versions v ON v.id=s.report_version_id
      JOIN reports r ON r.id=v.report_id WHERE s.id=NEW.section_id;
    IF p_project IS NULL THEN
        RAISE EXCEPTION 'ReportSection 不存在' USING ERRCODE='check_violation';
    END IF;
    IF NEW.finding_id IS NOT NULL THEN
        SELECT project_id INTO f_project FROM research_findings WHERE id=NEW.finding_id;
        IF f_project IS NULL OR f_project <> p_project THEN
            RAISE EXCEPTION 'Paragraph Finding 跨项目' USING ERRCODE='check_violation';
        END IF;
    END IF;
    IF NEW.evidence_id IS NOT NULL THEN
        SELECT u.source_id INTO e_source FROM knowledge_evidence e
          JOIN knowledge_units u ON u.id=e.knowledge_unit_id WHERE e.id=NEW.evidence_id;
        IF e_source IS NULL OR NOT EXISTS (SELECT 1 FROM project_sources
              WHERE project_id=p_project AND source_id=e_source) THEN
            RAISE EXCEPTION 'Paragraph Evidence 跨项目或未绑定' USING ERRCODE='check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER report_paragraph_project_guard BEFORE INSERT ON report_paragraphs
    FOR EACH ROW EXECUTE FUNCTION report_paragraph_guard();

CREATE OR REPLACE FUNCTION immutable_report_version() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ReportVersion 及其结构不可修改/删除，只能创建新版本'
        USING ERRCODE='check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER report_versions_immutable BEFORE UPDATE OR DELETE ON report_versions
    FOR EACH ROW EXECUTE FUNCTION immutable_report_version();
CREATE TRIGGER report_versions_no_truncate BEFORE TRUNCATE ON report_versions
    FOR EACH STATEMENT EXECUTE FUNCTION immutable_report_version();
CREATE TRIGGER report_sections_immutable BEFORE UPDATE OR DELETE ON report_sections
    FOR EACH ROW EXECUTE FUNCTION immutable_report_version();
CREATE TRIGGER report_paragraphs_immutable BEFORE UPDATE OR DELETE ON report_paragraphs
    FOR EACH ROW EXECUTE FUNCTION immutable_report_version();
CREATE TRIGGER report_findings_immutable BEFORE UPDATE OR DELETE ON report_findings
    FOR EACH ROW EXECUTE FUNCTION immutable_report_version();
CREATE TRIGGER report_evidence_immutable BEFORE UPDATE OR DELETE ON report_evidence
    FOR EACH ROW EXECUTE FUNCTION immutable_report_version();
CREATE TRIGGER report_conflicts_immutable BEFORE UPDATE OR DELETE ON report_conflicts
    FOR EACH ROW EXECUTE FUNCTION immutable_report_version();
COMMIT;
