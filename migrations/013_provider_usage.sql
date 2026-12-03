-- 013 · 供应商用量与费用（Batch 1.1）
--
-- 背景：Batch 1 的真实冒烟暴露了一个建模缺口 ——
-- 「HTTP 200 但内容不可用」的调用，供应商确实消耗了 token、也确实计了费，
-- 但 model_calls 侧的 cost_null_when_not_success 约束禁止在失败行上记费用，
-- 结果是「约一半真实花费在账本里不可见」。
--
-- 解决方式：**不动 Phase 1 的约束**，新增一张并行的表，记录「供应商那一侧发生了什么」。
--
--   model_calls   = 业务调用结果（success / failed / outcome_unknown）
--   provider_usage = 供应商实际处理结果 + 可确认的 token + 可估算的费用
--
-- 两者通过 (request_id, attempt_no) 关联，一次物理请求最多一行。

CREATE TABLE provider_usage (
    id                   bigserial PRIMARY KEY,
    request_id           uuid NOT NULL REFERENCES model_calls(request_id) ON DELETE RESTRICT,
    attempt_no           integer NOT NULL CHECK (attempt_no >= 1),

    -- 供应商处理状态：这是「供应商那一侧」的事实，与业务成败无关
    usage_source         text NOT NULL CHECK (usage_source IN (
                             'provider_response',   -- 拿到响应且含可验证 usage
                             'provider_no_usage',   -- 拿到 200，但没有 usage（不得伪造）
                             'http_error',          -- 拿到非 200 响应（通常无 usage）
                             'no_response'          -- 没有拿到响应（连接失败/超时/中断）
                         )),

    -- 可确认的 token 用量：只在 provider_response 时存在
    input_cache_hit_tokens  integer CHECK (input_cache_hit_tokens IS NULL OR input_cache_hit_tokens >= 0),
    input_cache_miss_tokens integer CHECK (input_cache_miss_tokens IS NULL OR input_cache_miss_tokens >= 0),
    output_tokens           integer CHECK (output_tokens IS NULL OR output_tokens >= 0),
    total_tokens            integer CHECK (total_tokens IS NULL OR total_tokens >= 0),

    -- 可估算的供应商费用：与 model_calls.cost_estimated 相互独立
    cost_estimated       numeric(14, 8) CHECK (cost_estimated IS NULL OR cost_estimated >= 0),
    cost_currency        char(3) CHECK (cost_currency IS NULL OR cost_currency IN ('USD', 'CNY')),
    cost_basis           text NOT NULL DEFAULT 'price_sheet' CHECK (cost_basis = 'price_sheet'),
    price_version        text,
    time_band            text CHECK (time_band IS NULL OR time_band IN ('peak', 'off_peak')),

    -- 响应完整性
    finish_reason        text,
    truncated            boolean NOT NULL DEFAULT false,

    -- 模型身份：请求侧与响应侧分开记录，不一致要能查出来
    request_model        text NOT NULL CHECK (length(btrim(request_model)) > 0),
    response_model       text,
    response_model_state text NOT NULL CHECK (response_model_state IN ('matched', 'mismatch', 'missing')),

    -- 实际生效的 thinking 配置（下发时的值；本轮只记录，不做全局默认）
    thinking_effective   jsonb,

    created_at           timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT provider_usage_attempt_unique UNIQUE (request_id, attempt_no),

    -- 有可验证 usage 才允许有 token 与费用；否则一律 NULL（不得伪造）
    CONSTRAINT usage_complete_iff_provider_response CHECK (
        (usage_source = 'provider_response')
        = (input_cache_hit_tokens IS NOT NULL AND input_cache_miss_tokens IS NOT NULL
           AND output_tokens IS NOT NULL AND total_tokens IS NOT NULL
           AND cost_estimated IS NOT NULL)
    ),

    -- 截断状态必须与 finish_reason 自洽
    CONSTRAINT truncated_iff_length CHECK (truncated = (finish_reason = 'length')),

    -- 模型身份的三种状态必须与字段自洽
    CONSTRAINT model_state_consistent CHECK (
        (response_model_state = 'missing'  AND response_model IS NULL)
     OR (response_model_state = 'matched'  AND response_model IS NOT NULL
         AND response_model = request_model)
     OR (response_model_state = 'mismatch' AND response_model IS NOT NULL
         AND response_model <> request_model)
    )
);

-- request_id 的查询由 UNIQUE (request_id, attempt_no) 的前缀索引覆盖
-- 这一条用于回答「有多少花费没有对应业务成果」
CREATE INDEX provider_usage_cost_idx ON provider_usage (created_at DESC)
    WHERE cost_estimated IS NOT NULL;

-- 追加型：这是「当时供应商返回了什么」的事实记录，不可改、不可删
CREATE TRIGGER provider_usage_no_update
    BEFORE UPDATE ON provider_usage FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER provider_usage_no_delete
    BEFORE DELETE ON provider_usage FOR EACH ROW EXECUTE FUNCTION forbid_hard_delete();
