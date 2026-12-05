"""A2 formal Conflict persistence negative/positive tests."""
from __future__ import annotations

import psycopg
import pytest

from unsheltered.services import projects as proj
from unsheltered.services.conflicts import (
    ConflictError, add_conflict_evidence, create_conflict, get_conflict, list_conflicts,
    reopen_conflict, resolve_conflict,
)
from unsheltered.services.evidence_store import promote_candidate
from unsheltered.services.project_sources import bind_source
from test_evidence_store import _setup_candidate
from test_research_report import _second_source


def _project(tmp_path, name="A2"):
    return proj.create_project(name=name, research_question="A2", root=str(tmp_path))


def _evidence(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="A2-UNIT",
                                 reviewer="alice", reason="ok")
    return str(seed["sid"]), promoted["evidence_id"]


def _conflict(conn, p):
    sid, ev = _evidence(conn)
    bind_source(conn, p["project_id"], sid, actor="test")
    c = create_conflict(conn, project_id=p["project_id"], issue="口径冲突",
                        claim_a="A 值", claim_b="B 值", conflict_type="statistical_scope",
                        evidence=[{"evidence_id": ev, "side": "a"}], actor="alice")
    return c, ev


def test_create_and_get_with_evidence(conn, tmp_path):
    p = _project(tmp_path)
    c, ev = _conflict(conn, p)
    assert c["status"] == "unresolved" and c["version"] == 1
    assert c["evidence"][0]["quote"] and c["evidence"][0]["source_title"]
    assert c["evidence"][0]["locator"]
    assert len(c["history"]) == 1 and c["history"][0]["action"] == "create"
    assert get_conflict(conn, c["id"], project_id=p["project_id"])["id"] == c["id"]
    assert list_conflicts(conn, p["project_id"])[0]["id"] == c["id"]


def test_cross_project_and_unbound_evidence_rejected(conn, tmp_path):
    p1 = _project(tmp_path, "A2-1"); p2 = _project(tmp_path, "A2-2")
    sid1, ev1 = _evidence(conn)
    bind_source(conn, p2["project_id"], sid1, actor="test")
    bind_source(conn, p1["project_id"], sid1, actor="test")
    # create conflict in p1 after binding is allowed
    c = create_conflict(conn, project_id=p1["project_id"], issue="x", claim_a="a", claim_b="b",
                        conflict_type="value", actor="alice")
    _sid2, _did2, ev2 = _second_source(conn)
    with pytest.raises(ConflictError):
        add_conflict_evidence(conn, c["id"], ev2, side="b", actor="alice")
    with pytest.raises(ConflictError):
        create_conflict(conn, project_id="missing-project", issue="x", claim_a="a", claim_b="b",
                        conflict_type="value", actor="alice")


def test_duplicate_evidence_and_invalid_evidence(conn, tmp_path):
    p = _project(tmp_path)
    c, ev = _conflict(conn, p)
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            add_conflict_evidence(conn, c["id"], ev, side="a", actor="alice")
    with pytest.raises(ConflictError):
        add_conflict_evidence(conn, c["id"], "00000000-0000-0000-0000-000000000000",
                              side="b", actor="alice")


def test_resolve_reopen_and_optimistic_version(conn, tmp_path):
    p = _project(tmp_path)
    c, ev = _conflict(conn, p)
    r = resolve_conflict(conn, c["id"], status="retained", resolution="保留争议",
                         reason="口径不同", reviewer="alice", expected_version=1,
                         project_id=p["project_id"])
    assert r["status"] == "retained" and r["version"] == 2
    assert r["history"][-1]["action"] == "resolve"
    with pytest.raises(ConflictError):
        resolve_conflict(conn, c["id"], status="resolved", resolution="x",
                         reason="stale", reviewer="alice", expected_version=1)
    reopened = reopen_conflict(conn, c["id"], reason="新证据", reviewer="alice",
                               project_id=p["project_id"])
    assert reopened["status"] == "unresolved" and reopened["version"] == 3


def test_history_immutable_and_conflict_no_delete(conn, tmp_path):
    p = _project(tmp_path)
    c, ev = _conflict(conn, p)
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("UPDATE conflict_history SET reason='tamper' WHERE conflict_id=%s", (c["id"],))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("DELETE FROM conflict_history WHERE conflict_id=%s", (c["id"],))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("DELETE FROM conflicts WHERE id=%s", (c["id"],))


def test_legacy_json_backfill_idempotent(conn, tmp_path):
    from unsheltered.services.conflicts import import_legacy_project
    p = _project(tmp_path)
    sid, ev = _evidence(conn)
    bind_source(conn, p["project_id"], sid, actor="test")
    p["conflicts"] = [{
        "id": "C-LEGACY-1", "issue": "legacy", "claim_a": "A", "claim_b": "B",
        "type": "statistical_scope", "status": "retained", "note": "范围不同",
        "resolution": "保留", "resolution_reason": "范围不同", "actor": "old",
        "evidence_a_id": ev, "history": [{"from": "unresolved", "to": "retained",
                                           "reason": "范围不同", "reviewer": "old"}],
    }]
    proj.save_project(p, str(tmp_path))
    dry = import_legacy_project(conn, p, dry_run=True)
    assert dry["created"] == 1
    assert list_conflicts(conn, p["project_id"]) == []
    first = import_legacy_project(conn, p)
    assert first["created"] == 1 and not first["failures"]
    second = import_legacy_project(conn, p)
    assert second["created"] == 0 and second["skipped"] == 1
    c = list_conflicts(conn, p["project_id"])[0]
    detail = get_conflict(conn, c["id"], project_id=p["project_id"])
    assert detail["legacy_key"] == "C-LEGACY-1"
    assert detail["status"] == "retained"
    assert detail["evidence"] and detail["history"]


def test_conflict_detail_ui_shows_both_sides_and_history(conn, tmp_path):
    from unsheltered.web import conflict_detail_page
    p = _project(tmp_path)
    c, ev = _conflict(conn, p)
    html = conflict_detail_page(conn, c["id"])
    if isinstance(html, tuple):
        html = html[0]
    assert "Claims" in html and "Evidence" in html and "History" in html
    assert c["claim_a"] in html and c["claim_b"] in html
    assert c["evidence"][0]["quote"] in html
    assert c["evidence"][0]["source_title"] in html
    assert "resolve" in html and "reopen" in html


def test_concurrent_resolution_one_winner(pg_env, tmp_path):
    import dataclasses
    import threading
    from dbtest import open_guarded
    from unsheltered import migrations
    from unsheltered.services.conflicts import ConflictError, resolve_conflict
    db = "a2_concurrent_" + __import__("uuid").uuid4().hex[:8]
    admin = __import__("psycopg").connect(
        dataclasses.replace(pg_env["settings"], pg_db="postgres").dsn, autocommit=True)
    admin.execute('CREATE DATABASE "%s"' % db); admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    migrations.apply_all(settings, verbose=False)
    base = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    try:
        p = _project(tmp_path)
        sid, ev = _evidence(base)
        bind_source(base, p["project_id"], sid, actor="test")
        c = create_conflict(base, project_id=p["project_id"], issue="并发", claim_a="A",
                            claim_b="B", conflict_type="value", actor="alice")
    finally:
        base.close()
    barrier = threading.Barrier(2); results = []
    def worker(i):
        conn = __import__("psycopg").connect(settings.dsn, autocommit=True)
        try:
            barrier.wait()
            try:
                resolve_conflict(conn, c["id"], status="retained", resolution="x",
                                 reason="thread %d" % i, reviewer="alice",
                                 expected_version=1, project_id=p["project_id"])
                results.append("ok")
            except ConflictError:
                results.append("stale")
        finally:
            conn.close()
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in ts: t.start()
    for t in ts: t.join()
    assert sorted(results) == ["ok", "stale"]
    admin = __import__("psycopg").connect(
        dataclasses.replace(pg_env["settings"], pg_db="postgres").dsn, autocommit=True)
    try:
        admin.execute('DROP DATABASE IF EXISTS "%s"' % db)
    finally:
        admin.close()
