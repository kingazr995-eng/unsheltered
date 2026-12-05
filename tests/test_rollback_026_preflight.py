"""026 rollback 的前置保护静态检查。"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROLLBACK = os.path.join(ROOT, "maintenance", "rollback",
                        "026_rollback_evidence_management.sql")


def test_026_rollback_checks_all_business_data_before_ddl():
    text = open(ROLLBACK, encoding="utf-8").read()
    guard = text.index("回滚前置保护")
    first_drop = min(text.index("DROP VIEW"), text.index("DROP TABLE"))
    assert guard < first_drop
    for label in ("candidates=", "attributes=", "spans=", "reviews=",
                  "briefs=", "revisions="):
        assert label in text
    assert "回滚拒绝" in text
    assert "不得直接删除" in text
