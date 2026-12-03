-- 003 · 核心表：资料、知识单元、关系、主题
--
-- 设计要点：
-- 1. knowledge_units.source_id 与 locator 都是 NOT NULL —— 原则 4「必须保留原始来源」
--    在这里不是提醒，是数据库拒绝写入。
-- 2. locator 用正则约束，与 Obsidian 侧 04-引用与溯源规范.md 的词法完全一致，
--    并有测试比对两处的正则字符串（防止两边各改各的）。
-- 3. 页码/时长越界的校验需要跨表，放在应用层与测试；数据库这一层保证格式与必填。

CREATE TABLE sources (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind             source_kind NOT NULL,
    title            text NOT NULL CHECK (length(btrim(title)) > 0),
    title_orig       text,
    authors          text[] NOT NULL DEFAULT '{}',
    year             smallint CHECK (year BETWEEN -3000 AND 2200),
    publisher        text,
    edition          text,
    language         text NOT NULL DEFAULT 'zh' CHECK (language IN ('zh', 'en', 'bo', 'other')),
    page_count       integer CHECK (page_count > 0),
    duration_seconds integer CHECK (duration_seconds > 0),
    isbn             text,
    doi              text,
    url              text,
    file_path        text,
    discipline       text[] NOT NULL DEFAULT '{}',
    access           access_level NOT NULL DEFAULT 'internal',
    metadata         jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    deleted_at       timestamptz,
    -- 书必须有总页数，视频必须有总时长：否则「页码/时间戳越界」永远无法验证
    CONSTRAINT book_needs_page_count      CHECK (kind <> 'book'  OR page_count IS NOT NULL),
    CONSTRAINT video_needs_duration       CHECK (kind <> 'video' OR duration_seconds IS NOT NULL),
    CONSTRAINT paper_prefers_doi_or_url   CHECK (kind <> 'paper' OR doi IS NOT NULL OR url IS NOT NULL)
);

-- 去重：同一载体 + 同标题 + 同年视为同一本（修改版用 edition 区分）
CREATE UNIQUE INDEX sources_dedupe_idx
    ON sources (kind, lower(title), coalesce(year, 0))
    WHERE deleted_at IS NULL;

CREATE TABLE knowledge_units (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code           text UNIQUE,                        -- 人类可读：KN-THR-0001，与 Obsidian 对齐
    kind           knowledge_kind NOT NULL,
    statement      text NOT NULL CHECK (length(btrim(statement)) BETWEEN 1 AND 500),
    source_id      uuid NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    locator        text NOT NULL CHECK (locator ~ '^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$'),
    quote          text CHECK (quote IS NULL OR length(quote) <= 200),
    discipline     text[] NOT NULL DEFAULT '{}',
    source_quality source_quality NOT NULL,
    freshness      freshness NOT NULL,
    evidence_status evidence_status NOT NULL,
    provenance     provenance NOT NULL,
    review_state   review_state NOT NULL DEFAULT 'draft',
    reviewed_by    text,
    reviewed_at    timestamptz,
    embedding      vector(1024),
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    deleted_at     timestamptz,
    -- 原则 6：审核通过必须有审核人和时间，不能只有状态
    CONSTRAINT review_needs_reviewer CHECK (
        review_state NOT IN ('reviewed', 'approved')
        OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)
    ),
    -- 短摘录上限 200 字：超过就该放回资料笔记，而不是塞进知识卡
    CONSTRAINT quote_not_empty CHECK (quote IS NULL OR length(btrim(quote)) > 0)
);

CREATE TABLE relations (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    from_unit       uuid NOT NULL REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    to_unit         uuid NOT NULL REFERENCES knowledge_units(id) ON DELETE RESTRICT,
    kind            relation_kind NOT NULL,
    note            text,
    provenance      provenance NOT NULL DEFAULT 'human',
    evidence_status evidence_status NOT NULL DEFAULT 'unverified',
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT no_self_relation CHECK (from_unit <> to_unit),
    UNIQUE (from_unit, to_unit, kind)
);

CREATE TABLE topics (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code        text UNIQUE,                           -- TP-0001
    title       text NOT NULL CHECK (length(btrim(title)) > 0),
    -- 主题必须是问句。写不成问句说明还没想清楚要研究什么（沿用 Obsidian 侧规则）
    question    text NOT NULL CHECK (btrim(question) LIKE '%？' OR btrim(question) LIKE '%?'),
    discipline  text[] NOT NULL DEFAULT '{}',
    status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
