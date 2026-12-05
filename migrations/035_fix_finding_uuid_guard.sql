-- 035 · fix UUID comparison in confirmed Finding append-only guard
BEGIN;
CREATE OR REPLACE FUNCTION guard_finding_append_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Finding 不允许 DELETE' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'confirmed' THEN
        IF NEW.status NOT IN ('confirmed','rejected') THEN
            RAISE EXCEPTION 'confirmed Finding 只能变成 rejected 或创建新 revision'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.statement <> OLD.statement OR NEW.finding_type <> OLD.finding_type
           OR NEW.research_id <> OLD.research_id
           OR coalesce(NEW.project_id,'') <> coalesce(OLD.project_id,'')
           OR coalesce(NEW.supersedes_finding_id::text,'') <> coalesce(OLD.supersedes_finding_id::text,'') THEN
            RAISE EXCEPTION 'confirmed Finding 不可直接改写；必须创建新 revision'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
COMMIT;
