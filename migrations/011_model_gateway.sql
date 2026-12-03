-- 011 · Phase 2：模型调用基础设施
--
-- 设计要点（对应 Phase 2 审批结果）：
-- 1. model_calls 一次逻辑调用一行；model_attempts 一次物理请求一行。
-- 2. 发请求前必须先写 in_flight；终态不可改；无法确定结果的一律 outcome_unknown。
-- 3. 费用字段只有 estimated（cost_basis 只允许 'price_sheet'）。
-- 4. 原始响应加密存 bytea，30 天到期可清除密文、保留元数据。
-- 5. 预算用「预留 → 结算/释放」三步，靠单条 UPDATE 的原子性防并发超支。
-- 6. AI 产出永远不能被标成 approved（数据库兜底）。

-- ============================================================ 枚举
CREATE TYPE token_type AS ENUM ('cache_hit_input', 'cache_miss_input', 'output');
CREATE TYPE time_band  AS ENUM ('peak', 'off_peak');

CREATE TYPE call_status AS ENUM (
    'in_flight',        -- 已落库，请求已发出/即将发出
    'success',
    'failed',
    'invalid_output',   -- 有响应但校验未通过
    'budget_blocked',   -- 预算不足，未发请求
    'outcome_unknown'   -- 无法确定服务端是否处理（崩溃/网络中断/读超时）
);

CREATE TYPE attempt_status AS ENUM ('success', 'failed', 'unknown');
CREATE TYPE prompt_status AS ENUM ('draft', 'active', 'retired');
CREATE TYPE validation_status AS ENUM ('quarantine', 'rejected', 'accepted');
CREATE TYPE reservation_state AS ENUM ('held', 'consumed', 'released');

-- ============================================================ 供应商与价格
CREATE TABLE model_providers (
    name        text PRIMARY KEY,
    protocol    text NOT NULL CHECK (protocol IN ('openai_chat')),
    base_url    text NOT NULL CHECK (base_url LIKE 'https://%'),
    enabled     boolean NOT NULL DEFAULT true,
    note        text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- 6 档价格：3 种 token 类型 × 2 个时段。带版本与来源，可回溯到官方页面。
CREATE TABLE model_prices (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provider          text NOT NULL,
    model             text NOT NULL,
    token_type        token_type NOT NULL,
    time_band         time_band NOT NULL,
    price_per_million numeric(14, 8) NOT NULL CHECK (price_per_million >= 0),
    currency          char(3) NOT NULL CHECK (currency IN ('USD', 'CNY')),
    effective_from    date NOT NULL,
    effective_to      date,
    price_version     text NOT NULL CHECK (length(btrim(price_version)) > 0),
    source_url        text NOT NULL CHECK (length(btrim(source_url)) > 0),
    created_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT price_period_valid CHECK (effective_to IS NULL OR effective_to > effective_from),
    CONSTRAINT price_unique UNIQUE (provider, model, token_type, time_band,
                                    effective_from, price_version)
);

CREATE INDEX model_prices_lookup_idx
    ON model_prices (provider, model, token_type, time_band, effective_from DESC);

-- ============================================================ Prompt Registry
CREATE TABLE prompt_keys (
    key         text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
    owner_role  text NOT NULL CHECK (owner_role IN ('researcher', 'analyst', 'editor', 'system')),
    description text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE prompt_versions (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    prompt_key   text NOT NULL REFERENCES prompt_keys(key) ON DELETE RESTRICT,
    version      integer NOT NULL CHECK (version > 0),
    body         text NOT NULL CHECK (length(btrim(body)) > 0),
    body_sha256  char(64) NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    variables    jsonb NOT NULL DEFAULT '[]'::jsonb,
    params       jsonb NOT NULL DEFAULT '{}'::jsonb,
    status       prompt_status NOT NULL DEFAULT 'draft',
    changelog    text NOT NULL CHECK (length(btrim(changelog)) > 0),
    created_by   text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    retired_at   timestamptz,
    CONSTRAINT prompt_version_unique UNIQUE (prompt_key, version),
    CONSTRAINT params_no_thinking_default CHECK (NOT (params ? 'thinking'))
);

-- 同一个 key 同时只能有一个 active
CREATE UNIQUE INDEX prompt_one_active_idx
    ON prompt_versions (prompt_key) WHERE status = 'active';

-- 正文与哈希不可变；允许 draft→active→retired 的状态流转
CREATE OR REPLACE FUNCTION prompt_versions_immutable() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '禁止删除 prompt_versions：历史版本必须保留'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.body <> OLD.body OR NEW.body_sha256 <> OLD.body_sha256
       OR NEW.version <> OLD.version OR NEW.prompt_key <> OLD.prompt_key
       OR NEW.changelog <> OLD.changelog OR NEW.variables::text <> OLD.variables::text THEN
        RAISE EXCEPTION 'prompt 版本内容不可修改：要改就新增一个版本'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER prompt_versions_immutable_trg
    BEFORE UPDATE OR DELETE ON prompt_versions FOR EACH ROW
    EXECUTE FUNCTION prompt_versions_immutable();

-- ============================================================ 调用账本
CREATE TABLE model_calls (
    request_id            uuid PRIMARY KEY,
    idempotency_key       text UNIQUE,
    trace_id              text,
    provider              text NOT NULL REFERENCES model_providers(name) ON DELETE RESTRICT,
    model                 text NOT NULL,
    prompt_version_id     uuid REFERENCES prompt_versions(id) ON DELETE RESTRICT,
    prompt_sha256         char(64) CHECK (prompt_sha256 IS NULL OR prompt_sha256 ~ '^[0-9a-f]{64}$'),
    params                jsonb NOT NULL DEFAULT '{}'::jsonb,
    input_cache_hit_tokens  integer NOT NULL DEFAULT 0 CHECK (input_cache_hit_tokens >= 0),
    input_cache_miss_tokens integer NOT NULL DEFAULT 0 CHECK (input_cache_miss_tokens >= 0),
    output_tokens           integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    total_tokens            integer NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    cost_estimated        numeric(14, 8) CHECK (cost_estimated IS NULL OR cost_estimated >= 0),
    cost_currency         char(3) CHECK (cost_currency IS NULL OR cost_currency IN ('USD', 'CNY')),
    -- 「只允许估算」：这一列的存在本身就是约束，禁止出现 actual_cost 之类的字段
    cost_basis            text NOT NULL DEFAULT 'price_sheet'
                          CHECK (cost_basis = 'price_sheet'),
    price_version         text,
    status                call_status NOT NULL,
    retry_count           integer NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    attempt_count         integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    latency_ms            integer CHECK (latency_ms IS NULL OR latency_ms >= 0),
    http_status           integer,
    error_class           text,
    error_code            text,
    error_message_redacted text,
    actor                 text NOT NULL,
    access                access_level NOT NULL DEFAULT 'internal',
    started_at            timestamptz NOT NULL DEFAULT now(),
    finished_at           timestamptz,

    -- 状态与时间的自洽
    CONSTRAINT in_flight_has_no_finish   CHECK ((status = 'in_flight') = (finished_at IS NULL)),
    -- 只有成功的调用必须有费用；失败/未知/拦截一律为空（不允许编造花费）
    CONSTRAINT cost_only_on_success      CHECK (status <> 'success' OR cost_estimated IS NOT NULL),
    CONSTRAINT cost_null_when_not_success CHECK (status = 'success' OR cost_estimated IS NULL),
    -- 未知结果必须说明原因，不允许伪装成失败
    CONSTRAINT unknown_needs_reason      CHECK (
        status <> 'outcome_unknown' OR (error_class IS NOT NULL AND length(btrim(error_class)) > 0))
);

CREATE INDEX model_calls_started_idx ON model_calls (started_at DESC);
CREATE INDEX model_calls_status_idx  ON model_calls (status) WHERE status <> 'success';
CREATE INDEX model_calls_prompt_idx  ON model_calls (prompt_version_id);

-- 终态不可改；身份字段不可改；不允许删除
CREATE OR REPLACE FUNCTION model_calls_finalize_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '禁止删除 model_calls：调用账本只允许追加'
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF OLD.status <> 'in_flight' THEN
        RAISE EXCEPTION 'model_calls % 已是终态（%），不允许修改', OLD.request_id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status = 'in_flight' THEN
        RAISE EXCEPTION '不允许把终态改回 in_flight'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.request_id <> OLD.request_id OR NEW.provider <> OLD.provider
       OR NEW.model <> OLD.model
       OR NEW.prompt_sha256 IS DISTINCT FROM OLD.prompt_sha256
       OR NEW.prompt_version_id IS DISTINCT FROM OLD.prompt_version_id
       OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
       OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION '不允许修改调用的身份字段（request_id/provider/model/prompt/幂等键/开始时间）'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER model_calls_finalize_trg
    BEFORE UPDATE OR DELETE ON model_calls FOR EACH ROW
    EXECUTE FUNCTION model_calls_finalize_only();

-- ============================================================ 物理请求
CREATE TABLE model_attempts (
    id          bigserial PRIMARY KEY,
    request_id  uuid NOT NULL REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    attempt_no  integer NOT NULL CHECK (attempt_no >= 1),
    status      attempt_status NOT NULL,
    http_status integer,
    latency_ms  integer CHECK (latency_ms IS NULL OR latency_ms >= 0),
    error_class text,
    retryable   boolean NOT NULL DEFAULT false,
    backoff_ms  integer CHECK (backoff_ms IS NULL OR backoff_ms >= 0),
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    CONSTRAINT attempt_unique UNIQUE (request_id, attempt_no),
    CONSTRAINT unknown_attempt_needs_reason CHECK (
        status <> 'unknown' OR (error_class IS NOT NULL AND length(btrim(error_class)) > 0))
);

CREATE INDEX model_attempts_request_idx ON model_attempts (request_id);

CREATE TRIGGER model_attempts_no_update
    BEFORE UPDATE ON model_attempts FOR EACH ROW
    EXECUTE FUNCTION forbid_update();

CREATE TRIGGER model_attempts_no_delete
    BEFORE DELETE ON model_attempts FOR EACH ROW
    EXECUTE FUNCTION forbid_hard_delete();

-- ============================================================ 校验结果（含加密原文）
CREATE TABLE validated_outputs (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id        uuid NOT NULL UNIQUE REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    validator_key     text NOT NULL,
    validator_version text NOT NULL,
    status            validation_status NOT NULL,
    schema_ok         boolean NOT NULL DEFAULT false,
    violations        jsonb NOT NULL DEFAULT '[]'::jsonb,
    normalized        jsonb,
    -- 原始响应：只存密文，DB 里永远看不到明文
    raw_ciphertext    bytea,
    raw_nonce         bytea CHECK (raw_nonce IS NULL OR length(raw_nonce) = 12),
    raw_key_id        text,
    raw_expires_at    timestamptz,
    raw_purged_at     timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    access            access_level NOT NULL DEFAULT 'restricted',
    CONSTRAINT raw_parts_together CHECK (
        (raw_ciphertext IS NULL AND raw_nonce IS NULL)
        OR (raw_ciphertext IS NOT NULL AND raw_nonce IS NOT NULL AND raw_key_id IS NOT NULL
            AND raw_expires_at IS NOT NULL)),
    CONSTRAINT rejected_needs_violation CHECK (
        status <> 'rejected' OR jsonb_array_length(violations) > 0)
);

CREATE INDEX validated_outputs_status_idx ON validated_outputs (status);
CREATE INDEX validated_outputs_expiry_idx ON validated_outputs (raw_expires_at)
    WHERE raw_ciphertext IS NOT NULL;

-- 只允许一种更新：清除密文（保留元数据与审计）
CREATE OR REPLACE FUNCTION validated_outputs_purge_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '禁止删除 validated_outputs：校验记录必须保留'
            USING ERRCODE = 'restrict_violation';
    END IF;

    IF NEW.request_id <> OLD.request_id OR NEW.status <> OLD.status
       OR NEW.violations::text <> OLD.violations::text
       OR NEW.normalized IS DISTINCT FROM OLD.normalized
       OR NEW.raw_ciphertext IS NOT NULL OR NEW.raw_nonce IS NOT NULL
       OR NEW.raw_purged_at IS NULL THEN
        RAISE EXCEPTION 'validated_outputs 只允许「清除原始响应密文」这一种更新'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER validated_outputs_purge_trg
    BEFORE UPDATE OR DELETE ON validated_outputs FOR EACH ROW
    EXECUTE FUNCTION validated_outputs_purge_only();

-- 谁读过原始响应：必须留痕
CREATE TABLE raw_response_access_log (
    id         bigserial PRIMARY KEY,
    request_id uuid NOT NULL REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    actor      text NOT NULL,
    action     text NOT NULL CHECK (action IN ('read', 'purge', 'delete')),
    at         timestamptz NOT NULL DEFAULT now(),
    detail     jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX raw_access_request_idx ON raw_response_access_log (request_id);
CREATE INDEX raw_access_actor_idx   ON raw_response_access_log (actor, at DESC);

CREATE TRIGGER raw_access_no_update
    BEFORE UPDATE ON raw_response_access_log FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER raw_access_no_delete
    BEFORE DELETE ON raw_response_access_log FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();

-- ============================================================ 预算：预留 / 结算 / 释放
CREATE TABLE budget_periods (
    scope         text NOT NULL,
    period_kind   text NOT NULL CHECK (period_kind IN ('day', 'month')),
    period_start  date NOT NULL,
    cap_usd       numeric(14, 8) NOT NULL CHECK (cap_usd >= 0),
    reserved_usd  numeric(14, 8) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0),
    spent_usd     numeric(14, 8) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, period_kind, period_start)
);

CREATE TABLE budget_reservations (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id  uuid REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    scope       text NOT NULL,
    period_kind text NOT NULL CHECK (period_kind IN ('day', 'month')),
    period_start date NOT NULL,
    amount_usd  numeric(14, 8) NOT NULL CHECK (amount_usd >= 0),
    actual_usd  numeric(14, 8) CHECK (actual_usd IS NULL OR actual_usd >= 0),
    state       reservation_state NOT NULL DEFAULT 'held',
    created_at  timestamptz NOT NULL DEFAULT now(),
    settled_at  timestamptz,
    released_at timestamptz,
    FOREIGN KEY (scope, period_kind, period_start)
        REFERENCES budget_periods (scope, period_kind, period_start) ON DELETE RESTRICT,
    CONSTRAINT consumed_needs_actual CHECK (state <> 'consumed' OR actual_usd IS NOT NULL)
);

CREATE INDEX budget_reservations_request_idx ON budget_reservations (request_id);

CREATE OR REPLACE FUNCTION budget_reservation_transition() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '禁止删除 budget_reservations：预留记录必须保留'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.state <> 'held' THEN
        RAISE EXCEPTION '预留 % 已结算（%），不可再改', OLD.id, OLD.state
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.state NOT IN ('consumed', 'released') THEN
        RAISE EXCEPTION '预留只能从 held 转入 consumed 或 released'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.amount_usd <> OLD.amount_usd OR NEW.request_id IS DISTINCT FROM OLD.request_id
       OR NEW.scope <> OLD.scope OR NEW.period_kind <> OLD.period_kind
       OR NEW.period_start <> OLD.period_start THEN
        RAISE EXCEPTION '预留的金额与周期不可修改'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER budget_reservation_transition_trg
    BEFORE UPDATE OR DELETE ON budget_reservations FOR EACH ROW
    EXECUTE FUNCTION budget_reservation_transition();

-- 原子预留：日限额 + 月限额一起做，任一不足则整体失败（调用方事务回滚）
CREATE OR REPLACE FUNCTION reserve_budget(
    p_scope       text,
    p_day         date,
    p_month_start date,
    p_cap_day     numeric,
    p_cap_month   numeric,
    p_amount      numeric,
    p_request     uuid DEFAULT NULL
) RETURNS TABLE (day_reservation uuid, month_reservation uuid) AS $$
DECLARE
    v_rows  integer;
    v_day   uuid;
    v_month uuid;
BEGIN
    INSERT INTO budget_periods (scope, period_kind, period_start, cap_usd)
    VALUES (p_scope, 'day', p_day, p_cap_day)
    ON CONFLICT (scope, period_kind, period_start) DO NOTHING;

    INSERT INTO budget_periods (scope, period_kind, period_start, cap_usd)
    VALUES (p_scope, 'month', p_month_start, p_cap_month)
    ON CONFLICT (scope, period_kind, period_start) DO NOTHING;

    UPDATE budget_periods
       SET reserved_usd = reserved_usd + p_amount, updated_at = now()
     WHERE scope = p_scope AND period_kind = 'day' AND period_start = p_day
       AND reserved_usd + spent_usd + p_amount <= cap_usd;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows = 0 THEN
        RAISE EXCEPTION 'budget_exceeded: 当日预算不足（% 已用 + % 预留 + % 本次 > 上限）',
            p_scope, p_amount, p_amount USING ERRCODE = 'check_violation';
    END IF;

    UPDATE budget_periods
       SET reserved_usd = reserved_usd + p_amount, updated_at = now()
     WHERE scope = p_scope AND period_kind = 'month' AND period_start = p_month_start
       AND reserved_usd + spent_usd + p_amount <= cap_usd;
    GET DIAGNOSTICS v_rows = ROW_COUNT;
    IF v_rows = 0 THEN
        RAISE EXCEPTION 'budget_exceeded: 当月预算不足'
            USING ERRCODE = 'check_violation';
    END IF;

    INSERT INTO budget_reservations (request_id, scope, period_kind, period_start, amount_usd)
    VALUES (p_request, p_scope, 'day', p_day, p_amount)
    RETURNING id INTO v_day;

    INSERT INTO budget_reservations (request_id, scope, period_kind, period_start, amount_usd)
    VALUES (p_request, p_scope, 'month', p_month_start, p_amount)
    RETURNING id INTO v_month;

    RETURN QUERY SELECT v_day, v_month;
END;
$$ LANGUAGE plpgsql;

-- 结算：把预留转成实际花费（估算值）
CREATE OR REPLACE FUNCTION settle_budget(p_reservation uuid, p_actual numeric)
RETURNS void AS $$
DECLARE
    r budget_reservations;
BEGIN
    SELECT * INTO r FROM budget_reservations WHERE id = p_reservation FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION '预留不存在：%', p_reservation USING ERRCODE = 'no_data_found';
    END IF;
    IF r.state <> 'held' THEN
        RAISE EXCEPTION '预留 % 状态为 %，不能重复结算', p_reservation, r.state
            USING ERRCODE = 'restrict_violation';
    END IF;

    UPDATE budget_periods
       SET reserved_usd = reserved_usd - r.amount_usd,
           spent_usd    = spent_usd + p_actual,
           updated_at   = now()
     WHERE scope = r.scope AND period_kind = r.period_kind AND period_start = r.period_start;

    UPDATE budget_reservations
       SET state = 'consumed', actual_usd = p_actual, settled_at = now()
     WHERE id = p_reservation;
END;
$$ LANGUAGE plpgsql;

-- 释放：请求没发出去或彻底失败，把钱还回去
CREATE OR REPLACE FUNCTION release_budget(p_reservation uuid)
RETURNS void AS $$
DECLARE
    r budget_reservations;
BEGIN
    SELECT * INTO r FROM budget_reservations WHERE id = p_reservation FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION '预留不存在：%', p_reservation USING ERRCODE = 'no_data_found';
    END IF;
    IF r.state <> 'held' THEN
        RAISE EXCEPTION '预留 % 状态为 %，不能重复释放', p_reservation, r.state
            USING ERRCODE = 'restrict_violation';
    END IF;

    UPDATE budget_periods
       SET reserved_usd = reserved_usd - r.amount_usd, updated_at = now()
     WHERE scope = r.scope AND period_kind = r.period_kind AND period_start = r.period_start;

    UPDATE budget_reservations
       SET state = 'released', released_at = now()
     WHERE id = p_reservation;
END;
$$ LANGUAGE plpgsql;

-- ============================================================ 原始响应清理
CREATE OR REPLACE FUNCTION purge_expired_raw(p_actor text DEFAULT 'system')
RETURNS integer AS $$
DECLARE
    v_count integer := 0;
    r record;
BEGIN
    FOR r IN
        SELECT id, request_id FROM validated_outputs
         WHERE raw_ciphertext IS NOT NULL AND raw_expires_at <= now()
    LOOP
        UPDATE validated_outputs
           SET raw_ciphertext = NULL, raw_nonce = NULL, raw_purged_at = now()
         WHERE id = r.id;

        INSERT INTO raw_response_access_log (request_id, actor, action, detail)
        VALUES (r.request_id, p_actor, 'purge', jsonb_build_object('reason', 'expired'));
        v_count := v_count + 1;
    END LOOP;
    RETURN v_count;
END;
$$ LANGUAGE plpgsql;

-- ============================================================ AI 产出永不自动审核
CREATE OR REPLACE FUNCTION forbid_ai_auto_approval() RETURNS trigger AS $$
BEGIN
    IF NEW.provenance = 'ai' AND NEW.review_state = 'approved' THEN
        RAISE EXCEPTION 'AI 生成的知识不能直接进入已审核状态：必须由人审核（reviewed_by）'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER knowledge_units_ai_approval_guard
    BEFORE INSERT OR UPDATE ON knowledge_units FOR EACH ROW
    EXECUTE FUNCTION forbid_ai_auto_approval();
