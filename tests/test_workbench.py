"""G4：本地审核身份、Evidence 队列和 Brief 审批日志测试（临时库）。"""
from __future__ import annotations

import json
import os

from unsheltered.services.reviewer_identity import current_reviewer
from unsheltered.services.workbench import (
    decide_brief, decide_evidence, load_brief_reviews, queue, revise,
    show_brief, show_evidence,
)
from unsheltered.services.research_task import run_research_task
from test_b2_knowledge_brief import _seed


def test_local_reviewer_identity_is_not_arbitrary():
    identity = current_reviewer()
    assert identity["reviewer"].startswith("local:")
    assert identity["source"] == "local_os_user"
    assert identity["authenticated"] is True


def test_queue_review_revision_and_history(conn):
    seed = _seed(conn)
    items = queue(conn, limit=10)
    assert items
    eid = items[0]["evidence_id"]
    detail = show_evidence(conn, eid)
    assert detail["reviews"] == [] or detail["latest_review"] is None
    result = decide_evidence(conn, eid, "accepted", "工作台测试接受")
    assert result["latest"]["decision"] == "accepted"
    assert result["reviewer"] == current_reviewer()["reviewer"]
    queue_after = queue(conn, limit=10)
    assert eid not in {x["evidence_id"] for x in queue_after}
    rev = revise(conn, eid, detail["quote"], "工作台测试修订")
    assert rev["supersedes"] == eid
    old = show_evidence(conn, eid)
    assert old["latest_review"]["decision"] == "needs_revision"
    new = show_evidence(conn, rev["evidence_id"])
    assert new["supersedes_evidence_id"] == eid


def test_brief_approval_history(conn, tmp_path):
    _seed(conn)
    result = run_research_task(
        conn, out_root=str(tmp_path), research_id="RES-G4-TEST",
        title="G4", research_question="审批测试？",
        scope={"geography": "测试"}, time_range={"start_year": 2024, "end_year": 2024},
        dimensions=["审批"], keywords=None, unit_codes=["SRC-FACT-B2S11-01"],
    )
    assert result["brief_version_id"]
    entry = decide_brief(conn, out_root=str(tmp_path), research_id="RES-G4-TEST",
                         version=1, decision="approved", reason="测试批准")
    assert entry["reviewer"] == current_reviewer()["reviewer"]
    assert entry["decision"] == "approved"
    doc = load_brief_reviews(str(tmp_path), "RES-G4-TEST")
    assert len(doc["reviews"]) == 1
    assert show_brief(conn, "RES-G4-TEST", 1)["status"] == "generated"
