-- 012 · 价格种子数据
--
-- 来源：DeepSeek 官方 Models & Pricing（2026-12-03 核对）
--   https://api-docs.deepseek.com/quick_start/pricing/
-- 结构：3 种 token 类型 × 2 个时段 = 6 行。
--
-- 注意：
-- 1. 价格是**估算依据**，不是账单。官方只返回 token 数，不返回金额。
-- 2. 改价不要改这份迁移：新增一个 price_version 的 6 行（effective_from 用新价格生效日）。
-- 3. 峰时判定依赖 config/holidays.yaml；节假日数据缺失时按保守策略（算峰时）。

INSERT INTO model_providers (name, protocol, base_url, note)
VALUES ('deepseek', 'openai_chat', 'https://api.deepseek.com',
        '官方 OpenAI 兼容接口；模型标识与价格见 model_prices')
ON CONFLICT (name) DO NOTHING;

INSERT INTO model_prices
    (provider, model, token_type, time_band, price_per_million, currency,
     effective_from, price_version, source_url)
VALUES
    ('deepseek', 'deepseek-flash', 'cache_hit_input',  'peak',     0.006,  'USD', DATE '2026-12-01', '2026-12-official-docs', 'https://api-docs.deepseek.com/quick_start/pricing/'),
    ('deepseek', 'deepseek-flash', 'cache_hit_input',  'off_peak', 0.003,  'USD', DATE '2026-12-01', '2026-12-official-docs', 'https://api-docs.deepseek.com/quick_start/pricing/'),
    ('deepseek', 'deepseek-flash', 'cache_miss_input', 'peak',     0.300,  'USD', DATE '2026-12-01', '2026-12-official-docs', 'https://api-docs.deepseek.com/quick_start/pricing/'),
    ('deepseek', 'deepseek-flash', 'cache_miss_input', 'off_peak', 0.150,  'USD', DATE '2026-12-01', '2026-12-official-docs', 'https://api-docs.deepseek.com/quick_start/pricing/'),
    ('deepseek', 'deepseek-flash', 'output',           'peak',     1.200,  'USD', DATE '2026-12-01', '2026-12-official-docs', 'https://api-docs.deepseek.com/quick_start/pricing/'),
    ('deepseek', 'deepseek-flash', 'output',           'off_peak', 0.600,  'USD', DATE '2026-12-01', '2026-12-official-docs', 'https://api-docs.deepseek.com/quick_start/pricing/')
ON CONFLICT DO NOTHING;
