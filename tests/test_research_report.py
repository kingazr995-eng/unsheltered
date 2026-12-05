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


def _second_source(conn, title="第二来源"):
    import hashlib
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
        VALUES ('report',%s,2025,'zh','public') RETURNING id""", (title,)).fetchone()[0]
    digest = hashlib.sha256((title + "file").encode()).hexdigest()
    sfid = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
        VALUES (%s,%s,100,'application/pdf','/tmp/r4-second.pdf') RETURNING id""",
        (sid, digest)).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
        VALUES (%s,%s,%s,1,true,'pdf','pymupdf',2,'parsed','zh') RETURNING id""",
        (sid, sfid, digest)).fetchone()[0]
    body = "第二来源的独立数据 2025 年口径不同"
    chunk = conn.execute("""INSERT INTO chunks
        (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
        VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb)
        RETURNING id""", (did, body, len(body), json.dumps([[0, len(body)]]))).fetchone()[0]
    unit = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,evidence_status,provenance)
        VALUES ('R4-SECOND-UNIT','fact','第二来源陈述',%s,'p.1','第二来源的独立数据', 'primary','period','single_source','human') RETURNING id""",
        (sid,)).fetchone()[0]
    ev = conn.execute("""INSERT INTO knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote) VALUES (%s,%s,'supports','p.1','第二来源的独立数据') RETURNING id""",
        (unit, chunk)).fetchone()[0]
    from unsheltered.services.evidence_store import record_review
    record_review(conn, str(ev), "accepted", "alice", "second source checked")
    return str(sid), str(did), str(ev)


def test_r4_two_source_research_chain(conn, tmp_path):
    from unsheltered.services.evidence_store import record_review
    from unsheltered.services.research_report import add_argument, build_findings_report, resolve_conflict
    p = _project(tmp_path)
    f1 = _confirmed(conn, p["project_id"])
    sid2, did2, ev2 = _second_source(conn)
    f2 = create_finding(conn, research_id=p["project_id"], statement="第二来源事实",
                        finding_type="evidence_lead", evidence_ids=[ev2])
    f2 = confirm_finding(conn, f2["id"], reviewer="alice", human_note="second checked")
    # 真实 conflict + 裁决历史
    p = proj.add_conflict(p["project_id"], issue="2024/2025 口径", claim_a="2024 数值",
                          claim_b="2025 数值", conflict_type="temporal_scope",
                          root=str(tmp_path))
    cid = p["conflicts"][0]["id"]
    resolve_conflict(p["project_id"], cid, status="retained",
                     resolution="时间范围不同，保留争议", reviewer="alice",
                     reason="2024 vs 2025", root=str(tmp_path))
    # 论证结构
    arg = add_argument(p["project_id"], claim="两来源之间存在时间口径差异",
                       finding_ids=[f1["id"], f2["id"]], evidence_ids=[], relation="inference",
                       root=str(tmp_path))
    assert arg["id"].startswith("A-")
    # 报告快照（两来源）
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="两来源研究", finding_ids=[f1["id"], f2["id"]],
                                  root=str(tmp_path))
    assert built["structured"]["finding_snapshot"]
    assert len(built["structured"]["finding_snapshot"]) == 2
    assert "未解决冲突" in built["markdown"] or "保留争议" in built["markdown"]
    # 人工编辑创建新版本，旧版不变
    old_md = built["markdown"]
    edited = proj.edit_report(p["project_id"], built["version"], markdown=old_md + "\n\n人工补充。",
                              actor="alice", root=str(tmp_path))
    v2 = edited["report_versions"][-1]["version"]
    old = proj.get_report(p["project_id"], built["version"], str(tmp_path))
    assert old["markdown"] == old_md
    assert proj.get_report(p["project_id"], v2, str(tmp_path))["markdown"].endswith("人工补充。")
    # 修订 Finding 后旧快照与影响分析
    revised = revise_finding(conn, f1["id"], statement="修订后事实", reviewer="alice",
                             reason="two-source check", evidence_ids=[f1["evidences"][0]["evidence_id"]])
    impact = impact_analysis(conn, p["project_id"], built["version"], root=str(tmp_path))
    assert impact["affected_count"] >= 1
    assert revised["supersedes_finding_id"] == f1["id"]
    assert sid2 and did2 and ev2
