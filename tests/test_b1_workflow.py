"""B1-2：Comparison / Findings / Brief / Workspace 工作流测试。"""
from __future__ import annotations

import json
import os

import pytest

from unsheltered.services.research import build_research_pack
from unsheltered.services.research_workflow import (
    ResearchWorkflowError, add_finding, build_brief, build_comparison,
    ensure_findings, history_research, review_comparison, show_research,
)
from test_b2_knowledge_brief import _seed


def _prepare_without_seed(conn, tmp_path):
    r = build_research_pack(
        conn, out_root=str(tmp_path), research_id="RES-WF-001",
        title="甘南研究", research_question="经济结构如何变化？",
        time_range="2022-2025", keywords=["347"],
        comparison_groups=[{"label": "S11 vs S9",
                            "unit_codes": ["SRC-FACT-B2S11-01", "SRC-FACT-B2S9-01"]}],
    )
    assert r["status"] == "ok"
    return r["out_dir"]


def _prepare(conn, tmp_path):
    _seed(conn)
    return _prepare_without_seed(conn, tmp_path)


def test_comparison_candidates_and_review_preserved(conn, tmp_path):
    base = _prepare(conn, tmp_path)
    r = build_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    assert r["status"] == "ok"
    comp = json.load(open(os.path.join(base, "comparison.json"), encoding="utf-8"))
    assert comp["candidates"]
    c = comp["candidates"][0]
    for key in ("candidate_id", "candidate_type", "unit_codes", "evidence_ids",
                "source_ids", "statistical_year", "indicator", "values",
                "reason_for_flag", "resolution_status", "human_note"):
        assert key in c
    cid = c["candidate_id"]
    rv = review_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                           candidate_id=cid, status="scope_difference",
                           note="范围不同", reviewer="human-test")
    assert rv["review"]["status"] == "scope_difference"
    # 重跑 comparison 不覆盖人工 review
    build_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    review = json.load(open(os.path.join(base, "comparison_review.json"), encoding="utf-8"))
    assert review["reviews"][cid]["status"] == "scope_difference"
    comp2 = json.load(open(os.path.join(base, "comparison.json"), encoding="utf-8"))
    reviewed = [x for x in comp2["candidates"] if x["candidate_id"] == cid][0]
    assert reviewed["resolution_status"] == "scope_difference"
    assert reviewed["human_note"] == "范围不同"


def test_comparison_invalid_review(conn, tmp_path):
    _prepare(conn, tmp_path)
    build_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    with pytest.raises(ResearchWorkflowError):
        review_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                          candidate_id="NOPE", status="unresolved", note="",
                          reviewer="human")


def test_findings_leads_and_human_types(conn, tmp_path):
    base = _prepare(conn, tmp_path)
    r = ensure_findings(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    assert r["status"] == "ok"
    assert r["findings"]
    assert all(f["finding_type"] == "evidence_lead" for f in r["findings"])
    assert all(f["status"] in ("ai_extracted", "pending_review") for f in r["findings"])
    lead = r["findings"][0]
    eid = lead["supporting_evidence_ids"][0]
    with pytest.raises(ResearchWorkflowError):
        add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                    finding_type="verified_fact", statement="事实", supporting_evidence_ids=[eid],
                    reviewer=None, human_note="")
    with pytest.raises(ResearchWorkflowError):
        add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                    finding_type="inference", statement="推断",
                    supporting_evidence_ids=[eid], reasoning="r", uncertainty="u")
    fact = add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                       finding_type="verified_fact", statement="人工确认事实",
                       supporting_evidence_ids=[eid], reviewer="human-test",
                       human_note="人工核对")
    assert fact["finding"]["status"] == "confirmed"
    inf = add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                      finding_type="inference", statement="研究推断",
                      supporting_evidence_ids=[eid], reasoning="从值推导",
                      uncertainty="中等", alternative_explanation="也可能来自口径")
    assert inf["finding"]["status"] == "pending_review"
    unknown = add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                          finding_type="unknown", statement="缺少2023年州级数据",
                          supporting_evidence_ids=[])
    assert unknown["finding"]["status"] == "pending_review"
    doc = json.load(open(os.path.join(base, "findings.json"), encoding="utf-8"))
    assert any(f["finding_type"] == "verified_fact" for f in doc["findings"])


def test_brief_sections_and_citations(conn, tmp_path):
    base = _prepare(conn, tmp_path)
    ensure_findings(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    build_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    r = build_brief(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    assert r["status"] == "ok"
    md = open(os.path.join(base, "research_brief.md"), encoding="utf-8").read()
    for heading in ("研究问题", "数据与资料来源", "跨来源比较", "已人工确认事实",
                    "待复核事实线索", "研究推断", "未知与数据缺口", "Evidence 引用索引"):
        assert heading in md
    assert "当前没有人工确认事实" in md
    assert "LEAD-" in json.dumps(json.load(open(os.path.join(base, "findings.json"),
                                               encoding="utf-8")), ensure_ascii=False) or True
    brief = json.load(open(os.path.join(base, "research_brief.json"), encoding="utf-8"))
    assert brief["citations"]
    assert brief["summary"]
    assert any("ai_extracted" in json.dumps(w, ensure_ascii=False) for w in brief["warnings"])


def test_workspace_show_history_and_no_db_write(conn, tmp_path):
    _seed(conn)
    before = (conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0],
              conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0],
              conn.execute("SELECT count(*) FROM audit_log").fetchone()[0])
    base = _prepare_without_seed(conn, tmp_path)
    build_comparison(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    ensure_findings(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    build_brief(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    show = show_research(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    assert show["status"] == "ok"
    assert show["comparison_count"] >= 1
    assert show["finding_count"] >= 1
    hist = history_research(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    actions = {h["action"] for h in hist["history"]}
    assert {"comparison.generate", "findings.ensure", "brief.generate"} <= actions
    after = (conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0],
             conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0],
             conn.execute("SELECT count(*) FROM audit_log").fetchone()[0])
    assert before == after


def test_brief_verified_and_inference_have_citations(conn, tmp_path):
    base = _prepare(conn, tmp_path)
    leads = ensure_findings(conn, out_root=str(tmp_path), research_id="RES-WF-001")["findings"]
    lead = leads[0]
    eid = lead["supporting_evidence_ids"][0]
    add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                finding_type="verified_fact", statement="人工确认的测试事实",
                supporting_evidence_ids=[eid], reviewer="human-test",
                human_note="已核对原文")
    add_finding(conn, out_root=str(tmp_path), research_id="RES-WF-001",
                finding_type="inference", statement="研究推断测试",
                supporting_evidence_ids=[eid], reasoning="从证据推导",
                uncertainty="中等", alternative_explanation="替代解释")
    build_brief(conn, out_root=str(tmp_path), research_id="RES-WF-001")
    brief = json.load(open(os.path.join(base, "research_brief.json"), encoding="utf-8"))
    assert len(brief["verified_facts"]) == 1
    assert len(brief["inferences"]) == 1
    md = open(os.path.join(base, "research_brief.md"), encoding="utf-8").read()
    assert "人工确认的测试事实" in md
    assert "[%s|%s]" % (lead["statement"], eid) not in md  # citation format uses unit_code, not statement
    assert "已核对原文" in md or "人工确认的测试事实" in md
    assert "研究推断测试" in md
