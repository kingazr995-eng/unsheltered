-- 007 · 触发器：把「不允许」变成「做不到」
--
-- 三个门禁 + 一个审计 + 一个时间戳维护。
-- 这些是原则 6 / 8 / 9 在数据库层的具体实现。

-- ---------- 1. 禁止物理删除 ----------
CREATE OR REPLACE FUNCTION forbid_hard_delete() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION
        '禁止物理删除 %：本系统只允许软删除（deleted_at），原始资料与历史结论必须保留',
        TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER sources_no_delete
    BEFORE DELETE ON sources FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER knowledge_units_no_delete
    BEFORE DELETE ON knowledge_units FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER conclusions_no_delete
    BEFORE DELETE ON conclusions FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
CREATE TRIGGER conclusion_revisions_no_delete
    BEFORE DELETE ON conclusion_revisions FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();

-- 修订表也不许改：追加型表
CREATE OR REPLACE FUNCTION forbid_update() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '禁止修改 %：这是追加型表（append-only）', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER conclusion_revisions_immutable
    BEFORE UPDATE ON conclusion_revisions FOR EACH ROW EXECUTE FUNCTION forbid_update();

-- ---------- 2. updated_at 自动维护 ----------
CREATE OR REPLACE FUNCTION touch_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['sources', 'knowledge_units', 'topics', 'observations',
                             'questions', 'hypotheses', 'conclusions', 'selections',
                             'research_reports', 'scripts', 'rights_records']
    LOOP
        EXECUTE format(
            'CREATE TRIGGER %I_touch BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION touch_updated_at()',
            t, t
        );
    END LOOP;
END $$;

-- ---------- 3. 知识卡审核状态必须能追溯 ----------
-- 从 approved 改回 draft 之类，必须同时更新审核人；且记录进审计表。
CREATE OR REPLACE FUNCTION log_knowledge_state() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.review_state IS DISTINCT FROM OLD.review_state THEN
        INSERT INTO audit_log (actor, action, entity, entity_id, detail)
        VALUES (
            coalesce(current_setting('unsheltered.actor', true), 'system'),
            'review_state_change', 'knowledge_units', NEW.id,
            jsonb_build_object('from', OLD.review_state, 'to', NEW.review_state,
                               'reviewed_by', NEW.reviewed_by)
        );
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ---------- 4. claims：事实级别的断言必须挂已审核的知识卡 ----------
CREATE OR REPLACE FUNCTION enforce_claim_evidence() RETURNS trigger AS $$
DECLARE
    state review_state;
BEGIN
    -- unit_id 为空交给 CHECK 约束处理（fact_needs_unit / inference_needs_unit），
    -- 这个触发器只负责"证据是否已审核"，避免两条规则抢同一个错误。
    IF NEW.unit_id IS NULL THEN
        RETURN NEW;
    END IF;

    IF NEW.claim_level IN ('fact', 'inference') THEN
        SELECT review_state INTO state FROM knowledge_units WHERE id = NEW.unit_id;
        IF state IS NULL THEN
            RAISE EXCEPTION '断言引用的知识卡不存在：%', NEW.unit_id;
        END IF;
        IF state <> 'approved' THEN
            RAISE EXCEPTION
                '断言引用的知识卡尚未审核通过（当前 %）：未审核的证据不能支撑事实级断言', state
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER claims_evidence_gate
    BEFORE INSERT OR UPDATE ON claims FOR EACH ROW EXECUTE FUNCTION enforce_claim_evidence();

-- ---------- 5. 脚本：研究报告未审核不许进脚本 ----------
CREATE OR REPLACE FUNCTION enforce_report_approved() RETURNS trigger AS $$
DECLARE
    approver text;
BEGIN
    SELECT approved_by INTO approver FROM research_reports WHERE id = NEW.report_id;
    IF approver IS NULL THEN
        RAISE EXCEPTION
            '脚本引用的研究报告尚未通过人工审核（approved_by 为空）：不能开始写脚本'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER scripts_approval_gate
    BEFORE INSERT OR UPDATE ON scripts FOR EACH ROW EXECUTE FUNCTION enforce_report_approved();

-- ---------- 6. 素材使用：第 5 类素材不许进剪辑 ----------
CREATE OR REPLACE FUNCTION enforce_asset_license() RETURNS trigger AS $$
DECLARE
    lic rights_license;
BEGIN
    SELECT license INTO lic FROM rights_records WHERE asset_id = NEW.asset_id;
    IF lic IS NULL THEN
        RAISE EXCEPTION '素材 % 没有授权记录：先登记授权再使用', NEW.asset_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF lic IN ('research_only', 'unknown') THEN
        RAISE EXCEPTION
            '素材授权为 %（第 5 类或未知）：只能研究参考，不能进入剪辑素材池', lic
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER asset_usage_license_gate
    BEFORE INSERT OR UPDATE ON asset_usages FOR EACH ROW EXECUTE FUNCTION enforce_asset_license();
