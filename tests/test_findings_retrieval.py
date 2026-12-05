"""Findings 业务对象 + PostgreSQL FTS（临时库）。"""
from __future__ import annotations

import pytest

from unsheltered.services.findings import (
    FindingError, add_evidence, confirm_finding, create_finding, finding_detail,
    list_findings, relate_finding, revise_finding, set_status,
)
from test_evidence_store import _setup_candidate
from unsheltered.services.evidence_store import promote_candidate


def _bind(conn, project_id, evidence_id):
    from unsheltered.services.project_sources import bind_source
    source = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                             JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                             WHERE e.id=%s""", (evidence_id,)).fetchone()[0]
    bind_source(conn, project_id, str(source), actor="test")


def _promoted(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    p = promote_candidate(conn, "CAND-TEST-1", unit_code="FINDING-UNIT",
                          reviewer="tester", reason="ok")
    return p["evidence_id"], p["unit_id"], body


def test_finding_requires_evidence_and_reviewer(conn):
    ev, unit, body = _promoted(conn)
    _bind(conn, "RES-F", ev)
    empty = create_finding(conn, research_id="RES-F", project_id="RES-F", statement="no evidence",
                           finding_type="verified_fact")
    with pytest.raises(FindingError):
        confirm_finding(conn, empty["id"], reviewer="alice", human_note="x")
    f = create_finding(conn, research_id="RES-F", project_id="RES-F", statement="lead", finding_type="evidence_lead",
                       evidence_ids=[ev])
    assert f["status"] == "pending_review"
    with pytest.raises(FindingError):
        confirm_finding(conn, f["id"], reviewer="", human_note="x")
    confirmed = confirm_finding(conn, f["id"], reviewer="alice", human_note="checked")
    assert confirmed["status"] == "confirmed"
    assert confirmed["evidences"][0]["evidence_id"] == ev


def test_verified_fact_requires_verified_support(conn):
    ev, unit, body = _promoted(conn)
    _bind(conn, "RES-F2", ev)
    f = create_finding(conn, research_id="RES-F2", project_id="RES-F2", statement="fact", finding_type="verified_fact",
                       evidence_ids=[ev])
    with pytest.raises(FindingError):
        confirm_finding(conn, f["id"], reviewer="alice", human_note="")
    ok = confirm_finding(conn, f["id"], reviewer="alice", human_note="human checked")
    assert ok["status"] == "confirmed"


def test_finding_revision_and_relations(conn):
    ev, unit, body = _promoted(conn)
    _bind(conn, "RES-R", ev)
    f = create_finding(conn, research_id="RES-R", project_id="RES-R", statement="v1", finding_type="evidence_lead",
                       evidence_ids=[ev])
    revised = revise_finding(conn, f["id"], statement="v2", reviewer="alice",
                             reason="clarify", evidence_ids=[ev])
    assert revised["supersedes_finding_id"] == f["id"]
    assert revised["status"] == "pending_review"
    g = create_finding(conn, research_id="RES-R", project_id="RES-R", statement="related",
                       finding_type="unknown")
    rel = relate_finding(conn, f["id"], g["id"], "contradicts", note="test")
    assert rel["status"] == "ok"
    with pytest.raises(FindingError):
        relate_finding(conn, f["id"], f["id"], "supports")
    with pytest.raises(FindingError):
        set_status(conn, f["id"], "confirmed", reviewer="x", reason="bad")


def test_finding_lists_and_detail(conn):
    ev, unit, body = _promoted(conn)
    _bind(conn, "RES-L", ev)
    f = create_finding(conn, research_id="RES-L", project_id="RES-L", statement="list me",
                       finding_type="evidence_lead", evidence_ids=[ev])
    rows = list_findings(conn, research_id="RES-L")
    assert rows and rows[0]["id"] == f["id"]
    detail = finding_detail(conn, f["id"])
    assert detail["evidences"] and detail["revisions"]


def test_fts_indexes_and_search_helpers(conn):
    _seed = __import__("test_b2_knowledge_brief", fromlist=["_seed"])._seed
    _seed(conn)
    # FTS index exists; LIKE remains authoritative for this regression.
    assert conn.execute("SELECT to_regclass('public.chunks_body_fts_idx')").fetchone()[0] is not None
    assert conn.execute("SELECT to_regclass('public.knowledge_units_statement_fts_idx')").fetchone()[0] is not None


def test_search_all_returns_chunk_and_knowledge_hits(conn):
    from unsheltered.services.search import search_all
    _seed = __import__("test_b2_knowledge_brief", fromlist=["_seed"])._seed
    _seed(conn)
    out = search_all(conn, "347", limit=20)
    assert out["chunks"]
    assert any("347" in (c.get("quote") or "") for c in out["chunks"])
