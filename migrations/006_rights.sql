-- 006 · 素材与授权
--
-- 原则：research_only / unknown 的素材不许出现在脚本里。
-- 应用层会拦一次，数据库这是第二道 —— 因为这类错误**不可逆**（视频发出去了）。

CREATE TABLE assets (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code       text UNIQUE,                            -- AST-0001
    title      text NOT NULL CHECK (length(btrim(title)) > 0),
    kind       text NOT NULL CHECK (kind IN ('photo', 'footage', 'audio', 'map', 'chart', 'text')),
    file_path  text,
    created_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz
);

CREATE TABLE rights_records (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id        uuid NOT NULL UNIQUE REFERENCES assets(id) ON DELETE RESTRICT,
    license         rights_license NOT NULL,
    commercial      boolean NOT NULL DEFAULT false,
    modify_allowed  boolean NOT NULL DEFAULT false,
    attribution     text,
    proof_path      text,                              -- 授权证明存哪
    expiry          date,
    notes           text,
    access          access_level NOT NULL DEFAULT 'internal',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    -- 已获授权 / 开放许可必须有证明文件路径，否则等于没有授权
    CONSTRAINT proof_required_for_licensed CHECK (
        license NOT IN ('licensed', 'open') OR (proof_path IS NOT NULL AND length(btrim(proof_path)) > 0)
    )
);

CREATE TABLE asset_usages (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id   uuid NOT NULL REFERENCES assets(id) ON DELETE RESTRICT,
    script_id  uuid NOT NULL REFERENCES scripts(id) ON DELETE RESTRICT,
    position   text,                                   -- 用在哪一段/第几秒
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (asset_id, script_id)
);
