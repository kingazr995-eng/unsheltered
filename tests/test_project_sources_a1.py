"""A1 project-source binding negative/positive probes."""
from __future__ import annotations

import psycopg
import pytest

from unsheltered.services import projects as proj
from unsheltered.services.evidence_store import promote_candidate
from unsheltered.services.findings import FindingError, confirm_finding, create_finding, list_findings
from unsheltered.services.project_sources import (
    ProjectBindingError, assert_source, bind_source, source_ids,
)
from unsheltered.services.research_report import ReportBuildError, build_findings_report
from test_evidence_store import _setup_candidate
from test_research_report import _second_source


def _project(tmp_path, name="A1"):
    return proj.create_project(name=name, research_question="A1", root=str(tmp_path))


def _evidence(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="A1-UNIT",
                                 reviewer="alice", reason="ok")
    return seed, promoted["evidence_id"]


def test_bind_source_and_list(conn):
    p = _project(conn.info.dsn and __import__("tempfile").mkdtemp())
    seed, ev = _evidence(conn)
    bind_source(conn, p["project_id"], str(seed["sid"]))
    assert source_ids(conn, p["project_id"]) == [str(seed["sid"])]
    assert_source(conn, p["project_id"], str(seed["sid"]))
    with pytest.raises(ProjectBindingError):
        assert_source(conn, "other", str(seed["sid"]))


def test_unbound_evidence_cannot_enter_finding(conn, tmp_path):
    p = _project(tmp_path)
    seed, ev = _evidence(conn)
    with pytest.raises(FindingError):
        create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="bad", finding_type="evidence_lead", evidence_ids=[ev])
    bind_source(conn, p["project_id"], str(seed["sid"]))
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="good", finding_type="evidence_lead", evidence_ids=[ev])
    assert f["project_id"] == p["project_id"]


def test_cross_project_source_bound_elsewhere_is_rejected(conn, tmp_path):
    p1 = _project(tmp_path, "A1-1"); p2 = _project(tmp_path, "A1-2")
    seed1, ev1 = _evidence(conn)
    bind_source(conn, p2["project_id"], str(seed1["sid"]))
    with pytest.raises(FindingError):
        create_finding(conn, research_id=p1["project_id"], project_id=p1["project_id"],
                       statement="cross", finding_type="evidence_lead", evidence_ids=[ev1])
    from unsheltered.services.project_sources import unbind_source
    unbind_source(conn, p2["project_id"], str(seed1["sid"]))
    bind_source(conn, p1["project_id"], str(seed1["sid"]))
    assert create_finding(conn, research_id=p1["project_id"], project_id=p1["project_id"],
                          statement="ok", finding_type="evidence_lead", evidence_ids=[ev1])["id"]


def test_report_rejects_unbound_evidence(conn, tmp_path):
    p = _project(tmp_path)
    seed, ev = _evidence(conn)
    bind_source(conn, p["project_id"], str(seed["sid"]))
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="report", finding_type="evidence_lead", evidence_ids=[ev])
    f = confirm_finding(conn, f["id"], reviewer="alice", human_note="checked")
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="ok", finding_ids=[f["id"]], root=str(tmp_path))
    assert built["version"] == 1
    from unsheltered.services.project_sources import unbind_source
    unbind_source(conn, p["project_id"], str(seed["sid"]))
    with pytest.raises(ReportBuildError):
        build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                              title="bad", finding_ids=[f["id"]], root=str(tmp_path))


def test_db_trigger_blocks_direct_unbound_finding_evidence(conn, tmp_path):
    p = _project(tmp_path)
    seed, ev = _evidence(conn)
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            fid = conn.execute("""INSERT INTO research_findings
                (research_id,project_id,finding_type,statement,status)
                VALUES (%s,%s,'evidence_lead','direct','pending_review') RETURNING id""",
                (p["project_id"], p["project_id"])).fetchone()[0]
            conn.execute("INSERT INTO finding_evidence (finding_id,evidence_id,relation) VALUES (%s,%s,'supports')",
                         (fid, ev))


def test_findings_listing_is_project_scoped(conn, tmp_path):
    p1 = _project(tmp_path, "A1-list-1"); p2 = _project(tmp_path, "A1-list-2")
    seed, ev = _evidence(conn)
    bind_source(conn, p1["project_id"], str(seed["sid"]))
    create_finding(conn, research_id=p1["project_id"], project_id=p1["project_id"],
                   statement="p1", finding_type="evidence_lead", evidence_ids=[ev])
    assert len(list_findings(conn, project_id=p1["project_id"])) == 1
    assert list_findings(conn, project_id=p2["project_id"]) == []


def test_backfill_legacy_project_sources(conn):
    import tempfile
    from unsheltered.services.project_sources import backfill_project
    root = tempfile.mkdtemp()
    p = proj.create_project(name="backfill", research_question="b", root=root)
    seed, ev = _evidence(conn)
    p["sources"] = [{"source_id": str(seed["sid"]), "title": "legacy"}]
    proj.save_project(p, root)
    assert backfill_project(conn, p) == 1
    assert source_ids(conn, p["project_id"]) == [str(seed["sid"])]


def test_db_blocks_cross_project_relation_and_supersede(conn, tmp_path):
    p1 = _project(tmp_path, "A1-rel-1"); p2 = _project(tmp_path, "A1-rel-2")
    seed1, ev1 = _evidence(conn)
    _sid2, _did2, ev2 = _second_source(conn)
    bind_source(conn, p1["project_id"], str(seed1["sid"]))
    bind_source(conn, p2["project_id"], _sid2)
    f1 = create_finding(conn, research_id=p1["project_id"], project_id=p1["project_id"],
                        statement="one", finding_type="evidence_lead", evidence_ids=[ev1])
    f2 = create_finding(conn, research_id=p2["project_id"], project_id=p2["project_id"],
                        statement="two", finding_type="evidence_lead", evidence_ids=[ev2])
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO finding_relations (from_finding,to_finding,relation)
                            VALUES (%s,%s,'supports')""", (f1["id"], f2["id"]))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO research_findings
                (research_id,project_id,finding_type,statement,status,supersedes_finding_id)
                VALUES (%s,%s,'evidence_lead','cross','pending_review',%s)""",
                (p2["project_id"], p2["project_id"], f1["id"]))


def test_backfill_preview_dry_run_then_apply(conn, tmp_path):
    from unsheltered.services.project_sources import backfill_preview
    p = proj.create_project(name="backfill-preview", research_question="b", root=str(tmp_path))
    seed, _ev = _evidence(conn)
    p["sources"] = [{"source_id": str(seed["sid"]), "title": "legacy"}]
    proj.save_project(p, root=str(tmp_path))
    preview = backfill_preview(conn, p)
    assert preview["dry_run"] is True
    assert preview["would_bind"] == 1 and preview["already_bound"] == 0
    assert source_ids(conn, p["project_id"]) == []      # dry-run 不写库
    from unsheltered.services.project_sources import backfill_project
    assert backfill_project(conn, p) == 1
    preview2 = backfill_preview(conn, p)
    assert preview2["already_bound"] == 1 and preview2["would_bind"] == 0
