-- 004 · 个人知识核心：观察 → 问题 → 假设 → 结论
--
-- 原则 7：个人观察、假设、结论必须与外部资料区分。
-- 实现方式是**独立的表**，不是一张表加个 flag —— flag 会被忘掉，表不会。

CREATE TABLE observations (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code       text UNIQUE,                            -- OBS-0001
    title      text NOT NULL CHECK (length(btrim(title)) > 0),
    seen_at    date NOT NULL,
    place      text NOT NULL CHECK (length(btrim(place)) > 0),
    how        observation_how NOT NULL,
    statement  text NOT NULL CHECK (length(btrim(statement)) > 0),
    note       text,
    access     access_level NOT NULL DEFAULT 'internal',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz
);

CREATE TABLE questions (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code       text UNIQUE,                            -- QST-0001
    title      text NOT NULL CHECK (length(btrim(title)) > 0),
    question   text NOT NULL CHECK (btrim(question) LIKE '%？' OR btrim(question) LIKE '%?'),
    raised_by  uuid REFERENCES observations(id) ON DELETE RESTRICT,
    needs      text,
    status     text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'researching', 'answered', 'abandoned')),
    access     access_level NOT NULL DEFAULT 'internal',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz
);

CREATE TABLE hypotheses (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code               text UNIQUE,                    -- HYP-0001
    title              text NOT NULL CHECK (length(btrim(title)) > 0),
    statement          text NOT NULL CHECK (length(btrim(statement)) > 0),
    -- 反方义务：写不出对立解释的假设，不许入库（与 Obsidian 选题卡同一硬门禁）
    counter_statement  text NOT NULL CHECK (length(btrim(counter_statement)) > 0),
    question_id        uuid REFERENCES questions(id) ON DELETE RESTRICT,
    status             text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'testing', 'supported', 'refuted', 'inconclusive')),
    access             access_level NOT NULL DEFAULT 'internal',
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    deleted_at         timestamptz
);

CREATE TABLE conclusions (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code         text UNIQUE,                          -- CON-0001
    hypothesis_id uuid REFERENCES hypotheses(id) ON DELETE RESTRICT,
    statement    text NOT NULL CHECK (length(btrim(statement)) > 0),
    confidence   confidence_level NOT NULL DEFAULT 'medium',
    access       access_level NOT NULL DEFAULT 'internal',
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    deleted_at   timestamptz
);

-- 结论 ↔ 证据：带立场。原则 5「主张可追溯」在这里落地。
CREATE TABLE conclusion_evidence (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conclusion_id uuid NOT NULL REFERENCES conclusions(id) ON DELETE RESTRICT,
    unit_id       uuid NOT NULL REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    stance        text NOT NULL CHECK (stance IN ('supports', 'refutes')),
    note          text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conclusion_id, unit_id, stance)
);

-- 结论修订：原则 9「不允许覆盖历史结论」。
-- 每次修改写一行新版本，旧版本永久保留。
CREATE TABLE conclusion_revisions (
    id            bigserial PRIMARY KEY,
    conclusion_id uuid NOT NULL REFERENCES conclusions(id) ON DELETE RESTRICT,
    revision_no   integer NOT NULL CHECK (revision_no > 0),
    statement     text NOT NULL,
    confidence    confidence_level NOT NULL,
    reason        text NOT NULL CHECK (length(btrim(reason)) > 0),
    changed_by    text NOT NULL,
    changed_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conclusion_id, revision_no)
);
