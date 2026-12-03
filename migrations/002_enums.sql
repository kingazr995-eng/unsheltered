-- 002 · 枚举
-- 每一个枚举都在 Python 侧有一份镜像（src/unsheltered/vocab.py），
-- 并有测试断言两边完全一致。词表漂移是这类系统最常见的静默故障。

-- 资料来源载体
CREATE TYPE source_kind AS ENUM ('book', 'paper', 'report', 'video', 'news', 'data');

-- 六类知识（与 Obsidian 的 KN-* 前缀一一对应）
CREATE TYPE knowledge_kind AS ENUM ('concept', 'theory', 'fact', 'case', 'opinion', 'method');

-- 四级身份：事实 / 推论 / 观点 / 价值判断
CREATE TYPE claim_level AS ENUM ('fact', 'inference', 'opinion', 'value');

-- 证据三轴（不合并成一个分数）
CREATE TYPE source_quality AS ENUM (
    'primary', 'peer_reviewed', 'academic_book', 'official_stats', 'reliable_news', 'commentary'
);
CREATE TYPE freshness AS ENUM ('long_term', 'period', 'short_term', 'realtime');
CREATE TYPE evidence_status AS ENUM (
    'verified', 'cross_checked', 'single_source', 'disputed', 'unverified'
);

-- 来源与审核（原则 6：AI 生成必须审核后才能进正式库）
CREATE TYPE provenance AS ENUM ('human', 'ai', 'imported');
CREATE TYPE review_state AS ENUM ('draft', 'ai_extracted', 'reviewed', 'approved', 'rejected');

-- 卡片关系
CREATE TYPE relation_kind AS ENUM (
    'supports', 'refutes', 'rival', 'condition', 'analogy', 'causes', 'derives_from'
);

-- 个人观察的获取方式（原则 7：个人观察与外部资料分开）
CREATE TYPE observation_how AS ENUM ('seen', 'heard', 'public_record');

-- 隐私四级（原则 9 的配套）
CREATE TYPE access_level AS ENUM ('public', 'internal', 'private', 'restricted');

-- 素材授权五类
CREATE TYPE rights_license AS ENUM (
    'original', 'licensed', 'public_domain', 'open', 'research_only', 'unknown'
);

CREATE TYPE confidence_level AS ENUM ('low', 'medium', 'high');
