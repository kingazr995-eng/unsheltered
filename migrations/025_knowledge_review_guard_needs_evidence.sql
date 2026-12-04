-- 025 · 审核守卫支持 needs_evidence
--
-- 依赖：024 已提交 review_state 新值；017 的 guard_knowledge_review 函数。
-- 仅替换函数；不新增表、不修改已有知识。draft 保持原有草稿语义。
--
-- 新增合法转换：
--   ai_extracted → needs_evidence（退回补证）
--   reviewed     → needs_evidence
--   needs_evidence → reviewed（补证后确认）
--   needs_evidence → rejected（补证后仍不采纳）
--   rejected     → needs_evidence（重新打开补证）

CREATE OR REPLACE FUNCTION guard_knowledge_review() RETURNS trigger AS $$
DECLARE
    allowed boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- AI 知识只能以 ai_extracted 出生；needs_evidence 只能由审核更新进入。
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

    -- 合法状态转换白名单
    IF NEW.review_state IS DISTINCT FROM OLD.review_state THEN
        allowed :=
               (OLD.review_state = 'draft'          AND NEW.review_state IN ('ai_extracted', 'reviewed'))
            OR (OLD.review_state = 'ai_extracted'   AND NEW.review_state IN ('reviewed', 'rejected', 'draft', 'needs_evidence'))
            OR (OLD.review_state = 'reviewed'       AND NEW.review_state IN ('approved', 'rejected', 'draft', 'needs_evidence'))
            OR (OLD.review_state = 'approved'       AND NEW.review_state = 'reviewed')
            OR (OLD.review_state = 'rejected'       AND NEW.review_state IN ('draft', 'needs_evidence'))
            OR (OLD.review_state = 'needs_evidence' AND NEW.review_state IN ('reviewed', 'rejected'));
        IF NOT allowed THEN
            RAISE EXCEPTION '非法的审核状态转换：% → %', OLD.review_state, NEW.review_state
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
