"""G2-C-03：研究任务编排、Evidence 审核 overlay、Brief 集成测试。"""
from __future__ import annotations

import json
import os

import pytest

from unsheltered.services.research_task import (
    create_workspace, ensure_evidence_review, run_research_task,
    set_evidence_review,
)
from test_b2_knowledge_brief import _seed


def _counts(conn):
    return tuple(conn.execute("SELECT count(*) FROM " + t).fetchone()[0]
                 for t in ("knowledge_units", "knowledge_evidence", "audit_log"))


def test_research_task_end_to_end_with_review_overlay(conn, tmp_path):
    _seed(conn)
    before = _counts(conn)
    result = run_research_task(
        conn, out_root=str(tmp_path), research_id="RES-C03-TEST",
        title="G2-C-03 测试研究任务",
        research_question="测试数据中的两段证据是否支持可比较判断？",
        scope={"geography": "测试范围", "level": "fixture"},
        time_range={"start_year": 2024, "end_year": 2024},
        dimensions=["事实", "比较", "未知"],
        keywords=None,
        unit_codes=["SRC-FACT-B2S11-01", "SRC-FACT-B2S9-01"],
        known_missing_years=[2023],
        comparison_groups=[{"label": "测试比较", "unit_codes": [
            "SRC-FACT-B2S11-01", "SRC-FACT-B2S9-01"]}],
    )
    assert result["status"] == "ok"
    assert result["test_data"] is False
    base = os.path.join(str(tmp_path), "RES-C03-TEST")
    review = json.load(open(os.path.join(base, "evidence_review.json"), encoding="utf-8"))
    assert review["reviews"]
    assert all(r["human_status"] == "pending_review" for r in review["reviews"].values())
    brief = json.load(open(os.path.join(base, "research_brief.json"), encoding="utf-8"))
    assert brief["research"]["scope"]["level"] == "fixture"
    assert brief["research"]["dimensions"] == ["事实", "比较", "未知"]
    assert brief["evidence_reviews"]
    assert brief["citations"][0]["evidence_review"]["human_status"] == "pending_review"
    assert any(f["finding_type"] == "unknown" for f in brief["unknowns"])
    assert result["workspace"]["evidence_extraction"]["real_api_called"] is False
    assert result["brief_version_id"]
    assert conn.execute("SELECT count(*) FROM research_brief_versions WHERE research_id=%s",
                        ("RES-C03-TEST",)).fetchone()[0] == 1
    assert _counts(conn) == before


def test_evidence_review_requires_reviewer_and_preserves_pending(conn, tmp_path):
    _seed(conn)
    run_research_task(
        conn, out_root=str(tmp_path), research_id="RES-C03-REVIEW",
        title="审核", research_question="测试？",
        scope={"geography": "测试"}, time_range={"start_year": 2024, "end_year": 2024},
        dimensions=["审核"], keywords=None,
        unit_codes=["SRC-FACT-B2S11-01"],
    )
    review = ensure_evidence_review(str(tmp_path), "RES-C03-REVIEW")
    eid = next(iter(review["reviews"]))
    with pytest.raises(ValueError):
        set_evidence_review(str(tmp_path), "RES-C03-REVIEW", evidence_id=eid,
                            status="accepted", reviewer="")
    updated = set_evidence_review(str(tmp_path), "RES-C03-REVIEW", evidence_id=eid,
                                  status="needs_revision", reviewer="test-reviewer",
                                  reason="需要补证")
    assert updated["human_status"] == "needs_revision"
    assert updated["reviewer"] == "test-reviewer"
    assert updated["history"][0]["before"] == "pending_review"
    assert updated["history"][0]["after"] == "needs_revision"
    # 再次 ensure 不覆盖人工状态
    ensure_evidence_review(str(tmp_path), "RES-C03-REVIEW")
    doc = json.load(open(os.path.join(str(tmp_path), "RES-C03-REVIEW", "evidence_review.json"),
                         encoding="utf-8"))
    assert doc["reviews"][eid]["human_status"] == "needs_revision"


def test_db_evidence_review_reaches_brief(conn, tmp_path):
    _seed(conn)
    result = run_research_task(
        conn, out_root=str(tmp_path), research_id="RES-C03-DBREVIEW",
        title="数据库审核联动", research_question="审核状态能否进入 Brief？",
        scope={"geography": "测试"}, time_range={"start_year": 2024, "end_year": 2024},
        dimensions=["审核"], keywords=None, unit_codes=["SRC-FACT-B2S11-01"],
    )
    eid = next(iter(json.load(open(os.path.join(str(tmp_path), "RES-C03-DBREVIEW",
                                                "evidence_review.json"),
                                  encoding="utf-8"))["reviews"]))
    from unsheltered.services.research_task import set_evidence_review
    from unsheltered.services.research_workflow import build_brief
    updated = set_evidence_review(str(tmp_path), "RES-C03-DBREVIEW", evidence_id=eid,
                                  status="needs_revision", reviewer="db-test-reviewer",
                                  reason="需要补证", conn=conn)
    assert updated["db_review_id"]
    assert conn.execute("SELECT decision FROM evidence_reviews WHERE evidence_id=%s",
                        (eid,)).fetchone()[0] == "needs_revision"
    built = build_brief(conn, out_root=str(tmp_path), research_id="RES-C03-DBREVIEW")
    assert built["status"] == "ok"
    brief = json.load(open(os.path.join(str(tmp_path), "RES-C03-DBREVIEW",
                                       "research_brief.json"), encoding="utf-8"))
    assert brief["evidence_reviews"][eid]["human_status"] == "needs_revision"
