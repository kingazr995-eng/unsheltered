-- 028 · Findings 业务对象 + PostgreSQL FTS 索引
-- 依赖：015/020/026/027。只新增，不修改历史 Evidence。
-- 本迁移只在临时库验证；持久库执行需单独授权。

BEGIN;

CREATE TABLE research_findings (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    research_id        text NOT NULL CHECK (length(btrim(research_id)) > 0),
    project_id         text,
    finding_type       text NOT NULL CHECK (finding_type IN
                         ('evidence_lead','verified_fact','inference','unknown','research_hypothesis')),
    statement          text NOT NULL CHECK (length(btrim(statement)) BETWEEN 1 AND 2000),
    status             text NOT NULL DEFAULT 'pending_review'
                       CHECK (status IN ('pending_review','confirmed','rejected','needs_evidence')),
    reviewer           text,
    human_note         text,
    reasoning          text,
    uncertainty        text,
    alternative_explanation text,
    created_by         text NOT NULL DEFAULT 'system',
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    supersedes_finding_id uuid REFERENCES research_findings(id) ON DELETE RESTRICT,
    CONSTRAINT finding_no_self_supersede CHECK (supersedes_finding_id IS NULL OR supersedes_finding_id <> id),
    CONSTRAINT finding_confirmed_needs_reviewer CHECK (
        status <> 'confirmed' OR (reviewer IS NOT NULL AND length(btrim(reviewer)) > 0)
    ),
    CONSTRAINT finding_verified_needs_note CHECK (
        finding_type <> 'verified_fact' OR status <> 'confirmed'
        OR (human_note IS NOT NULL AND length(btrim(human_note)) > 0)
    )
);
CREATE INDEX research_findings_research_idx ON research_findings(research_id, created_at DESC);
CREATE INDEX research_findings_status_idx ON research_findings(status);
CREATE INDEX research_findings_project_idx ON research_findings(project_id);
CREATE INDEX research_findings_supersedes_idx ON research_findings (supersedes_finding_id);
CREATE UNIQUE INDEX finding_one_successor ON research_findings(supersedes_finding_id)
    WHERE supersedes_finding_id IS NOT NULL;

CREATE TABLE finding_evidence (
    finding_id uuid NOT NULL REFERENCES research_findings(id) ON DELETE RESTRICT,
    evidence_id uuid NOT NULL REFERENCES knowledge_evidence(id) ON DELETE RESTRICT,
    relation text NOT NULL CHECK (relation IN ('supports','refutes','context')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (finding_id, evidence_id, relation)
);
CREATE INDEX finding_evidence_evidence_idx ON finding_evidence(evidence_id);

CREATE TABLE finding_relations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    from_finding uuid NOT NULL REFERENCES research_findings(id) ON DELETE RESTRICT,
    to_finding uuid NOT NULL REFERENCES research_findings(id) ON DELETE RESTRICT,
    relation text NOT NULL CHECK (relation IN ('supports','contradicts','refines','derived_from')),
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT finding_relation_no_self CHECK (from_finding <> to_finding),
    UNIQUE (from_finding, to_finding, relation)
);
CREATE INDEX finding_relations_from_idx ON finding_relations(from_finding);
CREATE INDEX finding_relations_to_idx ON finding_relations(to_finding);

CREATE TABLE finding_revisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    finding_id uuid NOT NULL REFERENCES research_findings(id) ON DELETE RESTRICT,
    status text NOT NULL,
    statement text NOT NULL,
    reviewer text,
    human_note text,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX finding_revisions_finding_idx ON finding_revisions(finding_id, created_at);
CREATE INDEX finding_revisions_finding_simple_idx ON finding_revisions (finding_id);

CREATE OR REPLACE FUNCTION guard_finding_integrity() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status NOT IN ('pending_review','needs_evidence') THEN
            RAISE EXCEPTION 'Finding 必须以 pending_review/needs_evidence 创建；确认需单独人工操作'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.supersedes_finding_id = NEW.id THEN
        RAISE EXCEPTION 'Finding 不能自引用修订' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.supersedes_finding_id IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM research_findings p
                       WHERE p.id=NEW.supersedes_finding_id
                         AND p.research_id=NEW.research_id) THEN
            RAISE EXCEPTION 'Finding 修订必须属于同一 research_id' USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF NEW.status = 'confirmed' THEN
        IF NEW.reviewer IS NULL OR length(btrim(NEW.reviewer)) = 0 THEN
            RAISE EXCEPTION 'Finding confirmed 必须有 reviewer' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.finding_type = 'verified_fact'
           AND (NEW.human_note IS NULL OR length(btrim(NEW.human_note)) = 0) THEN
            RAISE EXCEPTION 'verified_fact confirmed 必须有 human_note' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM finding_evidence fe
                       WHERE fe.finding_id=NEW.id AND fe.relation='supports') THEN
            RAISE EXCEPTION 'Finding confirmed 必须有至少一条 supporting Evidence'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.finding_type = 'verified_fact'
           AND NOT EXISTS (
               SELECT 1 FROM finding_evidence fe
               JOIN knowledge_evidence e ON e.id=fe.evidence_id
               JOIN evidence_spans s ON s.evidence_id=e.id
               WHERE fe.finding_id=NEW.id AND fe.relation='supports'
                 AND s.validation_status='verified') THEN
            RAISE EXCEPTION 'verified_fact 至少需要一条 verified supporting Evidence'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status='pending_review' AND NEW.status IN ('confirmed','rejected','needs_evidence'))
            OR (OLD.status='needs_evidence' AND NEW.status IN ('pending_review','confirmed','rejected'))
            OR (OLD.status='rejected' AND NEW.status IN ('pending_review','needs_evidence'))
            OR (OLD.status='confirmed' AND NEW.status='rejected')
        ) THEN
            RAISE EXCEPTION '非法 Finding 状态转换：% → %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER research_findings_guard
    BEFORE INSERT OR UPDATE ON research_findings
    FOR EACH ROW EXECUTE FUNCTION guard_finding_integrity();

CREATE OR REPLACE FUNCTION guard_finding_relation() RETURNS trigger AS $$
DECLARE
    v_cycle boolean;
BEGIN
    IF NEW.from_finding = NEW.to_finding THEN
        RAISE EXCEPTION 'Finding 关系不能自引用' USING ERRCODE = 'check_violation';
    END IF;
    WITH RECURSIVE chain(id, depth) AS (
        SELECT NEW.to_finding, 1
        UNION ALL
        SELECT r.to_finding, c.depth + 1
          FROM finding_relations r JOIN chain c ON r.from_finding = c.id
         WHERE c.depth < 100
    )
    SELECT EXISTS (SELECT 1 FROM chain WHERE id=NEW.from_finding) INTO v_cycle;
    IF v_cycle THEN
        RAISE EXCEPTION 'Finding 关系形成循环' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS finding_relations_guard ON finding_relations;
CREATE TRIGGER finding_relations_guard
    BEFORE INSERT OR UPDATE ON finding_relations
    FOR EACH ROW EXECUTE FUNCTION guard_finding_relation();

-- FTS 索引：LIKE 仍保留；FTS 是新增检索路径，不改变原文。
CREATE INDEX chunks_body_fts_idx ON chunks
    USING gin (to_tsvector('simple', coalesce(body, '')));
CREATE INDEX knowledge_units_statement_fts_idx ON knowledge_units
    USING gin (to_tsvector('simple', coalesce(statement, '')));
CREATE INDEX sources_title_fts_idx ON sources
    USING gin (to_tsvector('simple', coalesce(title, '')));
CREATE INDEX research_findings_statement_fts_idx ON research_findings
    USING gin (to_tsvector('simple', coalesce(statement, '')));

COMMIT;
