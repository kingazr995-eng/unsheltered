-- 017 · 015 的修复迁移（M1 / TRUNCATE / L1）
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
-- 本迁移只做修复，不改表结构。回滚见 migrations/016_rollback_015.sql（默认 no-op，
-- 设 unsheltered.rollback_015=on 才执行，一并撤掉 015+017 的对象）。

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
    -- 终态再修改：保持原有语义
    IF OLD.status <> 'running' THEN
        RAISE EXCEPTION '提取批次 % 已是终态（%），不允许修改', OLD.id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- L1 修正：running 状态下更新计数，报错必须如实描述规则
    -- （原实现误报"不允许把终态改回 running"，与该场景不符）
    IF NEW.status = 'running'
       AND (NEW.candidates_emitted <> OLD.candidates_emitted
            OR NEW.candidates_kept <> OLD.candidates_kept
            OR NEW.calls_total <> OLD.calls_total
            OR NEW.calls_succeeded <> OLD.calls_succeeded) THEN
        RAISE EXCEPTION '批次状态只能由 running 一次性推进到终态，运行中不得更新计数'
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

-- 015 新增的 5 张表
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

-- 007/011 等早前受保护、但同样对 TRUNCATE 裸奔的表
-- 判定规则：凡是装了行级 DELETE 守卫的表，都必须补语句级 TRUNCATE 守卫，
-- 否则 `TRUNCATE ... CASCADE` 就是绕过保护的后门（复核已实证）。
CREATE TRIGGER sources_no_truncate
    BEFORE TRUNCATE ON sources FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER knowledge_units_no_truncate
    BEFORE TRUNCATE ON knowledge_units FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER conclusions_no_truncate
    BEFORE TRUNCATE ON conclusions FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER conclusion_revisions_no_truncate
    BEFORE TRUNCATE ON conclusion_revisions FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER model_calls_no_truncate
    BEFORE TRUNCATE ON model_calls FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER model_attempts_no_truncate
    BEFORE TRUNCATE ON model_attempts FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER provider_usage_no_truncate
    BEFORE TRUNCATE ON provider_usage FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER audit_log_no_truncate
    BEFORE TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER prompt_versions_no_truncate
    BEFORE TRUNCATE ON prompt_versions FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER validated_outputs_no_truncate
    BEFORE TRUNCATE ON validated_outputs FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER raw_response_access_log_no_truncate
    BEFORE TRUNCATE ON raw_response_access_log FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER budget_reservations_no_truncate
    BEFORE TRUNCATE ON budget_reservations FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();

-- 三张业务表：此前按"不加 DELETE 类保护"的约定保留原样，但复核要求补 TRUNCATE 守卫——
-- 只拦整表清空，不改变任何原有 DELETE 规则。
CREATE TRIGGER selections_no_truncate
    BEFORE TRUNCATE ON selections FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER research_reports_no_truncate
    BEFORE TRUNCATE ON research_reports FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
CREATE TRIGGER scripts_no_truncate
    BEFORE TRUNCATE ON scripts FOR EACH STATEMENT EXECUTE FUNCTION forbid_truncate();
