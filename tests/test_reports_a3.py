"""A3 unified report model positive/negative tests."""
from __future__ import annotations

import psycopg
import pytest

from unsheltered.services import projects as proj
from unsheltered.services.conflicts import create_conflict
from unsheltered.services.evidence_store import promote_candidate
from unsheltered.services.findings import confirm_finding, create_finding
from unsheltered.services.project_sources import bind_source
from unsheltered.services.reports import (
    ReportError, compare_versions, create_report, create_version, get_report,
    get_version, impact_analysis, list_reports, list_versions, restore_version,
)
from test_evidence_store import _setup_candidate


def _project(tmp_path):
    return proj.create_project(name="A3", research_question="A3", root=str(tmp_path))


def _data(conn, p):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="A3-UNIT",
                                 reviewer="alice", reason="ok")
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="A3 fact", finding_type="evidence_lead",
                       evidence_ids=[promoted["evidence_id"]])
    f = confirm_finding(conn, f["id"], reviewer="alice", human_note="checked")
    return promoted["evidence_id"], f["id"]


def _sections(fid, eid):
    return [{"title": "发现", "paragraphs": [
        {"body": "这是有证据支持的结论。", "finding_id": fid, "evidence_id": eid,
         "relation": "supports", "locator": "p.1"}]},
            {"title": "限制", "paragraphs": [{"body": "适用范围有限。"}]}]


def test_create_report_version_sections_paragraphs(conn, tmp_path):
    p = _project(tmp_path); eid, fid = _data(conn, p)
    r = create_report(conn, project_id=p["project_id"], title="A3 report", actor="alice")
    v = create_version(conn, r["id"], sections=_sections(fid, eid), actor="alice",
                       change_summary="v1")
    assert v["version"] == 1
    assert len(v["sections"]) == 2
    assert v["sections"][0]["paragraphs"][0]["finding_id"] == fid
    assert v["sections"][0]["paragraphs"][0]["evidence_id"] == eid
    assert v["findings"][0]["finding_id"] == fid
    assert get_report(conn, r["id"], project_id=p["project_id"])["current_version"] == 1
    assert list_reports(conn, p["project_id"])[0]["id"] == r["id"]
    assert len(list_versions(conn, r["id"])) == 1


def test_compare_and_restore(conn, tmp_path):
    p = _project(tmp_path); eid, fid = _data(conn, p)
    r = create_report(conn, project_id=p["project_id"], title="A3", actor="alice")
    v1 = create_version(conn, r["id"], sections=_sections(fid, eid), actor="alice")
    v2 = create_version(conn, r["id"], sections=[
        {"title": "发现", "paragraphs": [{"body": "修改后的结论", "finding_id": fid,
                                          "evidence_id": eid, "relation": "supports"}]},
        {"title": "新增", "paragraphs": [{"body": "新增章节"}]}], actor="alice",
        change_summary="v2")
    diff = compare_versions(conn, v1["id"], v2["id"])
    assert "新增" in diff["sections"]["added"]
    assert "限制" in diff["sections"]["removed"]
    assert diff["paragraphs"]
    restored = restore_version(conn, v1["id"], actor="alice")
    assert restored["version"] == 3
    assert restored["snapshot"]["sections"][0]["title"] == "发现"


def test_cross_project_and_invalid_refs_rejected(conn, tmp_path):
    p = _project(tmp_path); eid, fid = _data(conn, p)
    other = _project(tmp_path / "other", "other") if False else None
    r = create_report(conn, project_id=p["project_id"], title="A3", actor="alice")
    with pytest.raises(ReportError):
        create_version(conn, r["id"], sections=[{
            "title": "bad", "paragraphs": [{"body": "x", "evidence_id": "00000000-0000-0000-0000-000000000000"}]}])
    with pytest.raises(ReportError):
        create_version(conn, r["id"], sections=[{"title": "bad", "paragraphs": [{"body": "x",
                                                                                  "finding_id": "00000000-0000-0000-0000-000000000000"}]}])
    with pytest.raises(ReportError):
        create_report(conn, project_id="missing-project", title="bad")


def test_version_immutability_and_impact(conn, tmp_path):
    p = _project(tmp_path); eid, fid = _data(conn, p)
    r = create_report(conn, project_id=p["project_id"], title="A3", actor="alice")
    v = create_version(conn, r["id"], sections=_sections(fid, eid), actor="alice")
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("UPDATE report_versions SET change_summary='tamper' WHERE id=%s", (v["id"],))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("DELETE FROM report_versions WHERE id=%s", (v["id"],))
    imp = impact_analysis(conn, v["id"])
    assert imp["affected_count"] == 0
    # mark finding rejected -> paragraph should be affected
    from unsheltered.services.findings import set_status
    set_status(conn, fid, "rejected", reviewer="alice", reason="retracted")
    imp2 = impact_analysis(conn, v["id"])
    assert imp2["stale"] is True
    assert imp2["affected"][0]["paragraph_ids"]


def test_conflict_reference_and_cross_project_rejected(conn, tmp_path):
    from unsheltered.services.conflicts import create_conflict
    p = _project(tmp_path); eid, fid = _data(conn, p)
    c = create_conflict(conn, project_id=p["project_id"], issue="A3 conflict",
                        claim_a="A", claim_b="B", conflict_type="value", actor="alice")
    r = create_report(conn, project_id=p["project_id"], title="A3", actor="alice")
    v = create_version(conn, r["id"], sections=_sections(fid, eid), actor="alice",
                       conflicts=[{"conflict_id": c["id"], "role": "context"}])
    assert v["conflicts"][0]["conflict_id"] == c["id"]
    # unbound second source => report must reject it
    from test_research_report import _second_source
    _sid2, _did2, ev2 = _second_source(conn)
    with pytest.raises(ReportError):
        create_version(conn, r["id"], sections=[{"title": "x", "paragraphs": [
            {"body": "bad", "evidence_id": ev2}]}])


def test_legacy_report_json_import(conn, tmp_path):
    from unsheltered.services.reports import import_legacy_project
    p = _project(tmp_path); eid, fid = _data(conn, p)
    proj.save_report(p["project_id"], markdown="# Legacy\n\n## Findings\n\nlegacy body\n",
                     structured={"kind": "evidence_report", "status": "draft"},
                     root=str(tmp_path))
    p = proj.get_project(p["project_id"], str(tmp_path))
    dry = import_legacy_project(conn, p, dry_run=True)
    assert dry["created"] == 1
    assert list_reports(conn, p["project_id"]) == []
    got = import_legacy_project(conn, p)
    assert got["created"] == 1 and not got["failures"]
    second = import_legacy_project(conn, p)
    assert second["created"] == 0 and second["skipped"] == 1
    reports = list_reports(conn, p["project_id"])
    assert reports and reports[0]["current_version"] == 1
    # original JSON untouched
    assert proj.get_project(p["project_id"], str(tmp_path))["report_versions"]


def test_report_ui_renders_versions_and_paragraph_trace(conn, tmp_path):
    from unsheltered.web import report_models_page, report_model_detail
    p = _project(tmp_path); eid, fid = _data(conn, p)
    r = create_report(conn, project_id=p["project_id"], title="UI report", actor="alice")
    create_version(conn, r["id"], sections=_sections(fid, eid), actor="alice")
    html = report_models_page(conn, p)
    assert "UI report" in html and "Create report" in html
    detail = report_model_detail(conn, p, r["id"])
    if isinstance(detail, tuple):
        detail = detail[0]
    assert "发现" in detail and "这是有证据支持的结论" in detail
    assert fid in detail and eid in detail
    assert "Create version" in detail and "Versions" in detail


def test_generate_formal_report_from_findings_traceability(conn, tmp_path):
    from unsheltered.services.conflicts import resolve_conflict
    from unsheltered.services.reports import (
        generate_from_findings, render_version_markdown,
    )
    p = _project(tmp_path)
    eid, fid = _data(conn, p)
    c = create_conflict(conn, project_id=p["project_id"], issue="口径冲突",
                        claim_a="A 来源 100", claim_b="B 来源 120",
                        conflict_type="value", actor="alice",
                        evidence=[{"evidence_id": eid, "side": "a"}])
    resolve_conflict(conn, c["id"], status="retained", resolution="口径差异，保留",
                     reviewer="alice", reason="scope", project_id=p["project_id"])
    v = generate_from_findings(conn, project_id=p["project_id"], title="正式报告",
                               project=p, actor="alice")
    titles = [s["title"] for s in v["sections"]]
    assert titles[0] == "研究问题"
    assert any(t.startswith("发现 1：") for t in titles)
    assert "跨来源比较与冲突" in titles and "来源清单" in titles
    # 每条结论段落必须能回溯到 Finding / Evidence。
    claim_para = next(par for s in v["sections"] if s["title"].startswith("发现 1：")
                      for par in s["paragraphs"] if par["finding_id"] == fid)
    assert claim_para["relation"] == "claim"
    evidence_para = next(par for s in v["sections"] if s["title"].startswith("发现 1：")
                         for par in s["paragraphs"] if par["evidence_id"] == eid)
    assert evidence_para["finding_id"] == fid
    assert evidence_para["locator"]
    # 冲突必须以 report_conflicts 进入同一版本。
    assert any(x["conflict_id"] == c["id"] for x in v["conflicts"])
    assert v["findings"] and v["evidence"]
    md = render_version_markdown(conn, v["id"])
    assert "evidence_id=%s" % eid in md and "finding_id=%s" % fid in md
    assert "正式报告" in md
    # 影响分析：未变化 → stale False
    imp = impact_analysis(conn, v["id"])
    assert imp["stale"] is False
    # 另一个项目不能借用该 report_id 生成版本。
    other = _project(tmp_path)
    with pytest.raises(ReportError):
        generate_from_findings(conn, project_id=other["project_id"], title="x",
                               project=other, report_id=v["report_id"])


def test_generate_formal_report_rejects_pending_finding(conn, tmp_path):
    from unsheltered.services.reports import generate_from_findings
    p = _project(tmp_path)
    eid, fid = _data(conn, p)
    pending = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                             statement="未确认", finding_type="evidence_lead",
                             evidence_ids=[eid])
    with pytest.raises(ReportError):
        generate_from_findings(conn, project_id=p["project_id"], title="x",
                               finding_ids=[pending["id"]], project=p)
