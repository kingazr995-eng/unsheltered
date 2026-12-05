"""R4：Findings → Report 快照、影响分析、冲突和论证结构。"""
from __future__ import annotations

import json

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.evidence_store import promote_candidate
from unsheltered.services.findings import confirm_finding, create_finding, revise_finding
from unsheltered.services.research_report import (
    ReportBuildError, add_argument, build_findings_report, impact_analysis,
    resolve_conflict,
)
from test_evidence_store import _setup_candidate


def _project(tmp_path):
    return proj.create_project(name="R4 report project", research_question="证据如何支持结论？",
                               root=str(tmp_path), actor="test")


def _confirmed(conn, research_id):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="R4-FINDING-UNIT",
                                 reviewer="tester", reason="ok")
    f = create_finding(conn, research_id=research_id, statement="已确认事实",
                       finding_type="evidence_lead", evidence_ids=[promoted["evidence_id"]])
    return confirm_finding(conn, f["id"], reviewer="alice", human_note="checked")


def test_report_snapshot_stable_and_impact_detects_revision(conn, tmp_path):
    p = _project(tmp_path)
    f = _confirmed(conn, p["project_id"])
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="R4", finding_ids=[f["id"]], root=str(tmp_path))
    version = built["version"]
    old = json.load(open(proj.get_project(p["project_id"], str(tmp_path))["report_versions"][0]["json_path"], encoding="utf-8"))
    assert old["structured"]["kind"] == "findings_report"
    assert old["structured"]["snapshot_sha256"]
    assert old["structured"]["finding_snapshot"][0]["evidence"][0]["quote"]
    impact0 = impact_analysis(conn, p["project_id"], version, root=str(tmp_path))
    assert impact0["affected_count"] == 0
    revised = revise_finding(conn, f["id"], statement="修订事实", reviewer="alice",
                             reason="clarity", evidence_ids=[old["structured"]["finding_snapshot"][0]["evidence"][0]["evidence_id"]])
    assert revised["supersedes_finding_id"] == f["id"]
    # 旧报告文件不因 Finding 修订而改变
    old2 = json.load(open(proj.get_project(p["project_id"], str(tmp_path))["report_versions"][0]["json_path"], encoding="utf-8"))
    assert old2["markdown"] == old["markdown"]
    assert old2["structured"]["snapshot_sha256"] == old["structured"]["snapshot_sha256"]
    impact = impact_analysis(conn, p["project_id"], version, root=str(tmp_path))
    assert impact["affected_count"] == 1
    assert "superseded_by_new_revision" in impact["affected"][0]["reasons"]


def test_report_rejects_pending_finding(conn, tmp_path):
    p = _project(tmp_path)
    f = create_finding(conn, research_id=p["project_id"], statement="pending",
                       finding_type="evidence_lead")
    with pytest.raises(ReportBuildError):
        build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                              title="bad", finding_ids=[f["id"]], root=str(tmp_path))


def test_conflict_resolution_history_and_argument(tmp_path):
    p = _project(tmp_path)
    p = proj.add_conflict(p["project_id"], issue="口径", claim_a="A", claim_b="B",
                          conflict_type="statistical_scope", root=str(tmp_path))
    cid = p["conflicts"][0]["id"]
    resolved = resolve_conflict(p["project_id"], cid, status="retained",
                                resolution="口径不同，保留争议", reviewer="alice",
                                reason="范围不同", root=str(tmp_path))
    assert resolved["status"] == "retained"
    assert resolved["history"][0]["to"] == "retained"
    arg = add_argument(p["project_id"], claim="核心论点", finding_ids=[],
                       evidence_ids=[], relation="inference", root=str(tmp_path))
    assert arg["claim"] == "核心论点"
    assert proj.get_project(p["project_id"], str(tmp_path))["arguments"][0]["id"] == arg["id"]
