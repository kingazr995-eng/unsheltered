-- 014 · 幂等键作用域与请求指纹（Batch 2-A）
--
-- 为什么要改：
-- 011 里是 `idempotency_key text UNIQUE`（全局唯一字符串）。
-- 全局唯一有两个问题：
--   1. 不同业务边界（不同选题、不同调用主体）碰巧用了同一个键，会互相阻塞；
--   2. 无法表达"这个键只在某个作用域里有意义"。
--
-- 改法（前向迁移，不改历史文件）：
--   - 新增 idempotency_scope：`<actor>#<business_scope>`，调用主体 + 业务边界；
--   - 新增 request_fingerprint：请求内容的 SHA-256，用于识别"同键不同请求"；
--   - 唯一约束从 (idempotency_key) 改为 (idempotency_scope, idempotency_key)；
--   - 三个字段必须同时存在或同时为空（不允许只有一个）。

ALTER TABLE model_calls ADD COLUMN idempotency_scope text;
ALTER TABLE model_calls ADD COLUMN request_fingerprint char(64);

ALTER TABLE model_calls DROP CONSTRAINT model_calls_idempotency_key_key;

ALTER TABLE model_calls
    ADD CONSTRAINT idempotency_scoped_unique UNIQUE (idempotency_scope, idempotency_key);

-- 三者要么都有、要么都没有
ALTER TABLE model_calls ADD CONSTRAINT idempotency_fields_together CHECK (
    (idempotency_key IS NULL AND idempotency_scope IS NULL AND request_fingerprint IS NULL)
    OR (idempotency_key IS NOT NULL AND idempotency_scope IS NOT NULL
        AND request_fingerprint IS NOT NULL)
);

-- 键与作用域的格式在数据库层再兜一道（应用层也校验，两层都要有）
ALTER TABLE model_calls ADD CONSTRAINT idempotency_key_format CHECK (
    idempotency_key IS NULL OR idempotency_key ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$'
);
ALTER TABLE model_calls ADD CONSTRAINT idempotency_scope_format CHECK (
    idempotency_scope IS NULL OR idempotency_scope ~ '^[A-Za-z0-9][A-Za-z0-9._:#-]{0,199}$'
);
ALTER TABLE model_calls ADD CONSTRAINT request_fingerprint_format CHECK (
    request_fingerprint IS NULL OR request_fingerprint ~ '^[0-9a-f]{64}$'
);

-- 终态不可改的触发器要覆盖新增的身份字段：
-- 否则有人可以在结束后把 scope/指纹改掉，让同一个键"变成"另一次调用。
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
       OR NEW.idempotency_scope IS DISTINCT FROM OLD.idempotency_scope
       OR NEW.request_fingerprint IS DISTINCT FROM OLD.request_fingerprint
       OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION '不允许修改调用的身份字段（request_id/provider/model/prompt/幂等键/指纹/开始时间）'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 按作用域查历史用的索引（唯一约束已覆盖 (scope,key)，这条用于按 scope 统计）
CREATE INDEX model_calls_scope_idx ON model_calls (idempotency_scope)
    WHERE idempotency_scope IS NOT NULL;
