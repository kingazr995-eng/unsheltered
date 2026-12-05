"""R4：Findings → Report 快照、影响分析、冲突和论证结构。"""
from __future__ import annotations

import json
import os

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.evidence_store import promote_candidate
from unsheltered.services.findings import confirm_finding, create_finding, revise_finding
from unsheltered.services.research_report import (
    ReportBuildError, add_argument, build_findings_report, impact_analysis,
)
from test_evidence_store import _setup_candidate


def _project(tmp_path):
    return proj.create_project(name="R4 report project", research_question="证据如何支持结论？",
                               root=str(tmp_path), actor="test")


def _confirmed(conn, research_id):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="R4-FINDING-UNIT",
                                 reviewer="tester", reason="ok")
    from unsheltered.services.project_sources import bind_source
    src = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                          JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                          WHERE e.id=%s""", (promoted["evidence_id"],)).fetchone()[0]
    bind_source(conn, research_id, str(src), actor="test")
    f = create_finding(conn, research_id=research_id, project_id=research_id, statement="已确认事实",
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
    _sid2, _did2, _ev2 = _second_source(conn)
    from unsheltered.services.project_sources import bind_source
    bind_source(conn, p["project_id"], _sid2, actor="test")
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"], statement="pending",
                       finding_type="evidence_lead")
    with pytest.raises(ReportBuildError):
        build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                              title="bad", finding_ids=[f["id"]], root=str(tmp_path))


def test_conflict_resolution_history_and_argument(conn, tmp_path):
    from unsheltered.services.conflicts import create_conflict, resolve_conflict
    from unsheltered.services.project_sources import bind_source
    p = _project(tmp_path)
    sid, ev = _second_source(conn) if False else (None, None)
    # bind one real source so the project is a valid A1/A2 scope
    from test_evidence_store import _setup_candidate
    from unsheltered.services.evidence_store import promote_candidate
    seed, cid, chunk_id, body = _setup_candidate(conn)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    c = create_conflict(conn, project_id=p["project_id"], issue="口径",
                        claim_a="A", claim_b="B", conflict_type="statistical_scope",
                        actor="alice")
    resolved = resolve_conflict(conn, c["id"], status="retained",
                                resolution="口径不同，保留争议", reviewer="alice",
                                reason="范围不同", project_id=p["project_id"])
    assert resolved["status"] == "retained"
    assert resolved["history"][-1]["to_status"] == "retained"
    arg = add_argument(p["project_id"], claim="核心论点", finding_ids=[],
                       evidence_ids=[], relation="inference", root=str(tmp_path))
    assert arg["claim"] == "核心论点"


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
    from unsheltered.services.research_report import add_argument, build_findings_report
    p = _project(tmp_path)
    f1 = _confirmed(conn, p["project_id"])
    sid2, did2, ev2 = _second_source(conn)
    from unsheltered.services.project_sources import bind_source
    bind_source(conn, p["project_id"], sid2, actor="test")
    f2 = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"], statement="第二来源事实",
                        finding_type="evidence_lead", evidence_ids=[ev2])
    f2 = confirm_finding(conn, f2["id"], reviewer="alice", human_note="second checked")
    # 真实 conflict + 裁决历史
    from unsheltered.services.conflicts import create_conflict, resolve_conflict
    c = create_conflict(conn, project_id=p["project_id"], issue="2024/2025 口径",
                        claim_a="2024 数值", claim_b="2025 数值",
                        conflict_type="period", actor="alice")
    resolve_conflict(conn, c["id"], status="retained",
                     resolution="时间范围不同，保留争议", reviewer="alice",
                     reason="2024 vs 2025", project_id=p["project_id"])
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


def test_report_edit_and_structured_compare(conn, tmp_path):
    from unsheltered.services.research_report import (compare_report_versions,
                                                      edit_report_markdown)
    p = _project(tmp_path)
    f = _confirmed(conn, p["project_id"])
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="compare", finding_ids=[f["id"]], root=str(tmp_path))
    edited_md = built["markdown"].replace("## 限制", "## 限制与人工补充\n\n人工编辑段落。\n\n## 限制")
    edit_report_markdown(p["project_id"], built["version"], markdown=edited_md,
                         actor="alice", root=str(tmp_path))
    v2 = len(proj.get_project(p["project_id"], str(tmp_path))["report_versions"])
    diff = compare_report_versions(p["project_id"], built["version"], v2, root=str(tmp_path))
    assert diff["sections"]["added"] == ["限制与人工补充"]
    assert diff["paragraphs"]
    assert diff["findings"]["added"] == [] and diff["findings"]["removed"] == []


def test_argument_rejects_cross_project_finding(conn, tmp_path):
    from unsheltered.services.research_report import ReportBuildError
    p = _project(tmp_path)
    other = "OTHER-RESEARCH"
    _sid2, _did2, _ev2 = _second_source(conn)
    from unsheltered.services.project_sources import bind_source
    bind_source(conn, other, _sid2, actor="test")
    f = create_finding(conn, research_id=other, project_id=other, statement="other", finding_type="evidence_lead")
    with pytest.raises(ReportBuildError):
        add_argument(p["project_id"], claim="bad", finding_ids=[f["id"]],
                     evidence_ids=[], root=str(tmp_path), conn=conn)


def test_r4_real_two_source_ingest_parse_report_chain(conn, tmp_path):
    """两个真实 PDF 经过 ingest + parse，再走 Evidence/Finding/Report。"""
    import shutil
    from unsheltered.services.ingest import ExternalId, SourceSpec, ingest
    from unsheltered.services.parse import parse_document
    from unsheltered.services.evidence_store import persist_candidates, promote_candidate
    from unsheltered.services.research_report import build_findings_report, edit_report_markdown, compare_report_versions
    p = _project(tmp_path)
    pdf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "tests", "fixtures", "p1", "P1.pdf")
    storage = tmp_path / "storage"; storage.mkdir()
    source_ids, evidence_ids = [], []
    for i in range(2):
        path = tmp_path / ("r4-%d.pdf" % i)
        shutil.copy(pdf, path)
        with open(path, "ab") as fh:
            fh.write(("\n%% r4-%d %s" % (i, "x" * i * 10)).encode())
        spec = SourceSpec(kind="report", title="R4 real source %d" % i, year=2025,
                          language="zh", access="public",
                          external_ids=[ExternalId("other", "r4-%d" % i)])
        result = ingest(conn, str(storage), str(path), spec, actor="test")
        source_ids.append(result["source_id"])
        from unsheltered.services.project_sources import bind_source
        bind_source(conn, p["project_id"], result["source_id"], actor="test")
        doc = parse_document(conn, result["source_file_id"], parser="pymupdf", actor="test")
        did = doc["document_id"]
        chunk = conn.execute("""SELECT id,body FROM chunks WHERE document_id=%s
                                ORDER BY ordinal LIMIT 1""", (did,)).fetchone()
        run = conn.execute("""INSERT INTO extraction_runs (document_id,status,created_by)
                              VALUES (%s,'running','test') RETURNING id""", (did,)).fetchone()[0]
        cid = "R4-REAL-%d" % i
        persist_candidates(conn, {"extraction_run_id": str(run), "candidates": [{
            "candidate_id": cid, "document_id": str(did), "chunk_id": str(chunk[0]),
            "source_id": str(result["source_id"]), "quote": chunk[1],
            "statement": "真实来源 %d 的证据" % i, "evidence_type": "direct",
            "temporal": {}, "subjects": [], "uncertainty": "low"}]})
        promoted = promote_candidate(conn, cid, unit_code="R4-REAL-UNIT-%d" % i,
                                     reviewer="alice", reason="two-source E2E")
        evidence_ids.append(promoted["evidence_id"])
    assert len(set(source_ids)) == 2
    findings = []
    for i, eid in enumerate(evidence_ids):
        f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                           statement="真实来源 %d 的研究发现" % i,
                           finding_type="evidence_lead", evidence_ids=[eid])
        findings.append(confirm_finding(conn, f["id"], reviewer="alice", human_note="两来源核对"))
    from unsheltered.services.conflicts import create_conflict, resolve_conflict
    c = create_conflict(conn, project_id=p["project_id"], issue="来源口径",
                        claim_a="来源 0", claim_b="来源 1",
                        conflict_type="source_quality", actor="alice")
    resolve_conflict(conn, c["id"], status="retained", resolution="来源质量差异，保留",
                     reviewer="alice", reason="source quality", project_id=p["project_id"])
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="真实两来源报告", finding_ids=[f["id"] for f in findings],
                                  root=str(tmp_path))
    edited = edit_report_markdown(p["project_id"], built["version"],
                                  markdown=built["markdown"] + "\n\n人工审阅补充。",
                                  actor="alice", root=str(tmp_path))
    v2 = edited["report_versions"][-1]["version"]
    diff = compare_report_versions(p["project_id"], built["version"], v2, root=str(tmp_path))
    assert any(x["after"] == "人工审阅补充。" for x in diff["paragraphs"])
    # 旧快照不变
    old = proj.get_report(p["project_id"], built["version"], str(tmp_path))
    assert old["markdown"] == built["markdown"]
    # 本地 Markdown 导出内容可追溯
    assert evidence_ids[0] in built["markdown"] or evidence_ids[0] in str(
        built["structured"]["finding_snapshot"])
    assert len(built["structured"]["finding_snapshot"]) == 2


def test_concurrent_report_save_allocates_unique_versions(tmp_path):
    import threading
    p = _project(tmp_path)
    results = []
    def worker(i):
        results.append(proj.save_report(p["project_id"], markdown="# v%d" % i,
                                        structured={"i": i}, actor="test", root=str(tmp_path)))
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in ts: t.start()
    for t in ts: t.join()
    after = proj.get_project(p["project_id"], str(tmp_path))
    versions = [x["version"] for x in after["report_versions"]]
    assert versions == list(range(1, 7))
    assert len(results) == 6


def test_empty_report_edit_does_not_create_version(conn, tmp_path):
    from unsheltered.services.research_report import ReportBuildError, edit_report_markdown
    p = _project(tmp_path)
    f = _confirmed(conn, p["project_id"])
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="x", finding_ids=[f["id"]], root=str(tmp_path))
    with pytest.raises(ReportBuildError):
        edit_report_markdown(p["project_id"], built["version"], markdown="  ",
                             actor="alice", root=str(tmp_path))
    assert len(proj.get_project(p["project_id"], str(tmp_path))["report_versions"]) == 1


def _proc_report(root, pid, i):
    from unsheltered.services import projects as _p
    _p.save_report(pid, markdown="# proc %d" % i, structured={"i": i}, root=root)


def test_multiprocess_report_versions(tmp_path):
    import multiprocessing as mp
    p = proj.create_project(name="mp", research_question="mp", root=str(tmp_path))
    ctx = mp.get_context("fork")
    ps = [ctx.Process(target=_proc_report, args=(str(tmp_path), p["project_id"], i)) for i in range(4)]
    for x in ps: x.start()
    for x in ps: x.join()
    assert all(x.exitcode == 0 for x in ps)
    versions = sorted(x["version"] for x in proj.get_project(p["project_id"], str(tmp_path))["report_versions"])
    assert versions == [1, 2, 3, 4]
