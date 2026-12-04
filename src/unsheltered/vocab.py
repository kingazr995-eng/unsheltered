"""词表镜像。

数据库里的枚举在 SQL 里定义一次，这里再镜像一份，测试断言两边完全一致。
看起来是重复，其实是**故意的重复**：
- SQL 里那份是约束（写错就插不进去）
- Python 这份是给应用层与测试用的可读清单
两边不一致时，测试立刻失败 —— 这比线上插入报错便宜得多。
"""
from __future__ import annotations

SOURCE_KIND = {"book", "paper", "report", "video", "news", "data"}
KNOWLEDGE_KIND = {"concept", "theory", "fact", "case", "opinion", "method"}
CLAIM_LEVEL = {"fact", "inference", "opinion", "value"}
SOURCE_QUALITY = {"primary", "peer_reviewed", "academic_book",
                  "official_stats", "reliable_news", "commentary"}
FRESHNESS = {"long_term", "period", "short_term", "realtime"}
EVIDENCE_STATUS = {"verified", "cross_checked", "single_source", "disputed", "unverified"}
PROVENANCE = {"human", "ai", "imported"}
REVIEW_STATE = {"draft", "ai_extracted", "reviewed", "approved", "rejected", "needs_evidence"}
RELATION_KIND = {"supports", "refutes", "rival", "condition", "analogy", "causes", "derives_from"}
OBSERVATION_HOW = {"seen", "heard", "public_record"}
ACCESS_LEVEL = {"public", "internal", "private", "restricted"}
RIGHTS_LICENSE = {"original", "licensed", "public_domain", "open", "research_only", "unknown"}
CONFIDENCE_LEVEL = {"low", "medium", "high"}

# 知识卡前缀 → 知识类型（与 Obsidian 的 ID 规范一致）
PREFIX_TO_KIND = {
    "KN-CPT": "concept", "KN-THR": "theory", "KN-FCT": "fact",
    "KN-CAS": "case", "KN-OPN": "opinion", "KN-MET": "method",
}

# 与 migrations/003_core_tables.sql 里的 locator 正则**必须逐字一致**，
# 由 tests/test_schema_static.py 断言。
LOCATOR_REGEX = (
    r"^(p\.\d+(-\d+)?|ch\.\d+( §\d+(\.\d+)?)?|§\d+(\.\d+)*"
    r"|fig\.\d+|tbl\.\d+|表\d+|¶\d+|R\d+C\d+"
    r"|\d{1,2}:\d{2}(:\d{2})?(-\d{1,2}:\d{2}(:\d{2})?)?)$"
)

# 四级身份在脚本文本里的标记（与迁移 005 的 CHECK 一致）
CLAIM_MARKS = ("〔事实〕", "〔推论〕", "〔观点〕", "〔价值〕")
