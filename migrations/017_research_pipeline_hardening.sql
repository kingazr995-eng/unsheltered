-- 017 · 015 的加固迁移
--
-- 背景：015 已在临时库验证通过，但代码复核（2026-12-03）实证了三处缺陷：
--   M1  AI 知识可以绕开 ai_extracted：provenance='ai' 以 draft 插入后，
--       可合法走 draft→reviewed→approved，从未经过候选态。
--       （015 的守卫只拦"出生即已审"）
--   T   TRUNCATE 洞：行级 delete 守卫（forbid_hard_delete）对 TRUNCATE 完全无效，
--       TRUNCATE ... CASCADE 可以一次清空整条文档→片段→证据链。
--   L1  extraction_run_finalize_only 的报错文案与场景不符：
--       运行中改计数被误报成"不允许把终态改回 running"。
--
-- 本迁移只做加固，不改表结构。回滚见 rollbacks/016_rollback_015.sql（一并回滚 015+017）。

-- ============================================================ M1：出生状态

-- 完整替换 015 的守卫函数：AI 知识只能以 ai_extracted 出生。
CREATE OR REPLACE FUNCTION guard_knowledge_review() RETURNS trigger AS $$
DECLARE
    allowed boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- M1：AI 产生的知识只能以候选态出生。否则可以先用 draft 插入，
        -- 再走 draft→reviewed→approved，完全绕开 ai_extracted。
        IF NEW.provenance = 'ai' AND NEW.review_state <> 'ai_extracted' THEN
            RAISE EXCEPTION 'AI 生成的知识必须以 ai_extracted 状态创建，不能以 % 状态出生',
                NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- 审核签名不允许被清除
    IF (OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS NULL)
       OR (OLD.reviewed_at IS NOT NULL AND NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '审核签名不允许被清除' USING ERRCODE = 'check_violation';
    END IF;

    -- 已批准且状态不变时，不允许原地改写签名
    IF OLD.review_state = 'approved' AND NEW.review_state = 'approved'
       AND (NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by
            OR NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at) THEN
        RAISE EXCEPTION '已批准记录的审核签名不可直接改写：请先退回 reviewed 再重新审核'
            USING ERRCODE = 'check_violation';
    END IF;

    -- 进入已审状态必须有签名
    IF NEW.review_state IN ('reviewed', 'approved')
       AND (NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL) THEN
        RAISE EXCEPTION '进入已审核状态必须同时写入 reviewed_by 与 reviewed_at（人工签名）'
            USING ERRCODE = 'check_violation';
    END IF;

    -- 合法状态转换白名单（不包含 draft → approved）
    IF NEW.review_state IS DISTINCT FROM OLD.review_state THEN
        allowed :=
               (OLD.review_state = 'draft'        AND NEW.review_state IN ('ai_extracted', 'reviewed'))
            OR (OLD.review_state = 'ai_extracted' AND NEW.review_state IN ('reviewed', 'rejected', 'draft'))
            OR (OLD.review_state = 'reviewed'     AND NEW.review_state IN ('approved', 'rejected', 'draft'))
            OR (OLD.review_state = 'approved'     AND NEW.review_state = 'reviewed')
            OR (OLD.review_state = 'rejected'     AND NEW.review_state = 'draft');
        IF NOT allowed THEN
            RAISE EXCEPTION '非法的审核状态转换：% → %', OLD.review_state, NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ============================================================ L1：批次文案

-- 只允许 running → 终态一次；文案如实描述规则，而不是笼统的"不允许改回 running"。
CREATE OR REPLACE FUNCTION extraction_run_finalize_only() RETURNS trigger AS $$
BEGIN
    IF OLD.status <> 'running' THEN
        RAISE EXCEPTION
            '提取批次 % 已是终态（%）：批次只能由 running 一次性推进到终态',
            OLD.id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- 计数只在收尾时一次性写入。运行中增量更新被拒绝，文案必须说明是"计数策略"，
    -- 否则排查时会误以为是终态回退问题。
    IF NEW.status = 'running'
       AND (NEW.candidates_emitted <> OLD.candidates_emitted
            OR NEW.candidates_kept <> OLD.candidates_kept
            OR NEW.calls_total <> OLD.calls_total
            OR NEW.calls_succeeded <> OLD.calls_succeeded) THEN
        RAISE EXCEPTION '运行中的批次不允许增量更新计数：计数在收尾时一次性写入（设计取舍）'
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF NEW.document_id <> OLD.document_id
       OR NEW.prompt_version_id IS DISTINCT FROM OLD.prompt_version_id
       OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION '不允许修改提取批次的身份字段' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ============================================================ TRUNCATE 洞

-- 行级 BEFORE DELETE 触发器对 TRUNCATE 无效（TRUNCATE 不触发行级触发器），
-- 必须用 FOR EACH STATEMENT 的 BEFORE TRUNCATE 才能拦住。
CREATE OR REPLACE FUNCTION forbid_truncate() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '禁止 TRUNCATE 表 %：该表是历史证据链的一部分，只能逐行处理',
        TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER documents_no_truncate
    BEFORE TRUNCATE ON documents FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER chunks_no_truncate
    BEFORE TRUNCATE ON chunks FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER extraction_runs_no_truncate
    BEFORE TRUNCATE ON extraction_runs FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER run_calls_no_truncate
    BEFORE TRUNCATE ON extraction_run_calls FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER evidence_no_truncate
    BEFORE TRUNCATE ON knowledge_evidence FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
