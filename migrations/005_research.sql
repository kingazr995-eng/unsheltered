-- 005 · 研究与生产：选题 → 研究报告 → 断言 → 脚本
--
-- 这一层的核心是 claims 表：它是「研究报告里每一句话」与「知识卡」之间的连接点。
-- 原则 5（主张可追溯）不靠自觉，靠 fact / inference 必须有 unit_id。

CREATE TABLE selections (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code                text UNIQUE,                   -- ED-SEL-0001
    title               text NOT NULL CHECK (length(btrim(title)) > 0),
    question            text NOT NULL CHECK (btrim(question) LIKE '%？' OR btrim(question) LIKE '%?'),
    hypothesis          text NOT NULL CHECK (length(btrim(hypothesis)) > 0),
    -- 硬门禁：没有反方解释不许开工
    counter_hypothesis  text NOT NULL CHECK (length(btrim(counter_hypothesis)) > 0),
    format              text NOT NULL DEFAULT 'explainer'
                        CHECK (format IN ('explainer', 'history', 'field', 'data', 'book', 'comparison')),
    duration_target     integer NOT NULL DEFAULT 300 CHECK (duration_target BETWEEN 30 AND 3600),
    -- 选题所属学科：学科守卫触发器要求这张表也有这一列
    discipline          text[] NOT NULL DEFAULT '{}',
    topic_id            uuid REFERENCES topics(id) ON DELETE RESTRICT,
    access              access_level NOT NULL DEFAULT 'internal',
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    deleted_at          timestamptz
);

CREATE TABLE research_reports (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code           text UNIQUE,                        -- ED-RES-0001
    selection_id   uuid NOT NULL REFERENCES selections(id) ON DELETE RESTRICT,
    verdict        text NOT NULL CHECK (length(btrim(verdict)) > 0),
    confidence     confidence_level NOT NULL DEFAULT 'medium',
    contradictions text[] NOT NULL DEFAULT '{}',
    unverified     text[] NOT NULL DEFAULT '{}',
    -- 人工审核门：只能由人填（应用层禁止 AI 写这两个字段）
    approved_by    text,
    approved_at    timestamptz,
    access         access_level NOT NULL DEFAULT 'internal',
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    deleted_at     timestamptz,
    CONSTRAINT approval_pair CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
    CONSTRAINT approval_not_blank CHECK (approved_by IS NULL OR length(btrim(approved_by)) > 0)
);

CREATE TABLE claims (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id   uuid NOT NULL REFERENCES research_reports(id) ON DELETE RESTRICT,
    statement   text NOT NULL CHECK (length(btrim(statement)) > 0),
    claim_level claim_level NOT NULL,
    unit_id     uuid REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    -- 强度不能超过证据：事实与推论必须挂证据
    CONSTRAINT fact_needs_unit      CHECK (claim_level <> 'fact'      OR unit_id IS NOT NULL),
    CONSTRAINT inference_needs_unit CHECK (claim_level <> 'inference' OR unit_id IS NOT NULL),
    -- 事实级别必须经过审核的知识卡（review_state='approved'）
    -- 跨表的这半条在 007 用触发器实现
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE scripts (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code             text UNIQUE,                      -- ED-SCR-0001
    report_id        uuid NOT NULL REFERENCES research_reports(id) ON DELETE RESTRICT,
    title            text NOT NULL CHECK (length(btrim(title)) > 0),
    duration_seconds integer NOT NULL CHECK (duration_seconds BETWEEN 15 AND 3600),
    body             text NOT NULL DEFAULT '',
    status           text NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft', 'reviewed', 'approved', 'published')),
    access           access_level NOT NULL DEFAULT 'internal',
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    deleted_at       timestamptz,
    -- 已审阅的脚本正文必须带四级标记（与 Obsidian 侧 validate.py 的 E029 同规则）
    CONSTRAINT reviewed_script_has_claim_marks CHECK (
        status = 'draft' OR body LIKE '%〔事实〕%' OR body LIKE '%〔推论〕%'
        OR body LIKE '%〔观点〕%' OR body LIKE '%〔价值〕%'
    )
);
