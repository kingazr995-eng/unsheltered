-- 008 · 审计表与索引
--
-- audit_log 是只追加表：任何人都不能改、不能删。
-- 它记录的是「谁在什么时候做了什么」，不是业务数据本身。

CREATE TABLE audit_log (
    id         bigserial PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    actor      text NOT NULL,                          -- 人 / ai-agent 名称 / system
    action     text NOT NULL,
    entity     text NOT NULL,
    entity_id  uuid,
    detail     jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TRIGGER audit_log_no_update
    BEFORE UPDATE ON audit_log FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER audit_log_no_delete
    BEFORE DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();

-- 审核状态变更留痕（触发器函数在 007 定义）
CREATE TRIGGER knowledge_units_state_log
    AFTER UPDATE ON knowledge_units FOR EACH ROW EXECUTE FUNCTION log_knowledge_state();

-- ---------- 索引 ----------
-- 外键列必须有索引：没有索引的 FK 会让「删除保护」变成全表扫描
CREATE INDEX knowledge_units_source_idx     ON knowledge_units (source_id);
CREATE INDEX relations_from_idx             ON relations (from_unit);
CREATE INDEX relations_to_idx               ON relations (to_unit);
CREATE INDEX questions_raised_by_idx        ON questions (raised_by);
CREATE INDEX hypotheses_question_idx        ON hypotheses (question_id);
CREATE INDEX conclusions_hypothesis_idx     ON conclusions (hypothesis_id);
CREATE INDEX conclusion_evidence_conc_idx   ON conclusion_evidence (conclusion_id);
CREATE INDEX conclusion_evidence_unit_idx   ON conclusion_evidence (unit_id);
CREATE INDEX conclusion_revisions_conc_idx  ON conclusion_revisions (conclusion_id);
CREATE INDEX selections_topic_idx           ON selections (topic_id);
CREATE INDEX reports_selection_idx          ON research_reports (selection_id);
CREATE INDEX claims_report_idx              ON claims (report_id);
CREATE INDEX claims_unit_idx                ON claims (unit_id);
CREATE INDEX scripts_report_idx             ON scripts (report_id);
CREATE INDEX asset_usages_asset_idx         ON asset_usages (asset_id);
CREATE INDEX asset_usages_script_idx        ON asset_usages (script_id);

-- 学科数组与状态：GIN / 部分索引，为 Phase 4 的检索做准备
CREATE INDEX knowledge_units_discipline_gin ON knowledge_units USING gin (discipline);
CREATE INDEX knowledge_units_pending_idx    ON knowledge_units (review_state)
    WHERE review_state IN ('draft', 'ai_extracted');
CREATE INDEX sources_discipline_gin         ON sources USING gin (discipline);

-- 软删除视图：默认查询只看未删除的
CREATE VIEW active_knowledge_units AS
    SELECT * FROM knowledge_units WHERE deleted_at IS NULL;
