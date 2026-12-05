"""R4 audit P1 regression probes."""
from __future__ import annotations

import psycopg
import pytest

from unsheltered.services import projects as proj
from unsheltered.services.evidence_store import latest_review, record_review
from unsheltered.services.findings import (
    FindingError, confirm_finding, create_finding, finding_detail,
)
from unsheltered.services.research_report import (
    ReportBuildError, build_findings_report, impact_analysis,
)
from test_evidence_store import _setup_candidate


def _confirmed(conn, root, tmp_path):
    p = proj.create_project(name="audit-project", research_question="审计", root=str(tmp_path))
    seed, cid, chunk_id, body = _setup_candidate(conn)
    from unsheltered.services.evidence_store import promote_candidate
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="P1-UNIT", reviewer="alice", reason="ok")
    from unsheltered.services.project_sources import bind_source
    src = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                          JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                          WHERE e.id=%s""", (promoted["evidence_id"],)).fetchone()[0]
    bind_source(conn, p["project_id"], str(src), actor="test")
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="事实", finding_type="evidence_lead",
                       evidence_ids=[promoted["evidence_id"]])
    f = confirm_finding(conn, f["id"], reviewer="alice", human_note="checked")
    return p, promoted["evidence_id"], f


def test_p1_01_rejected_evidence_cannot_confirm_or_report(conn, tmp_path):
    p, ev, f = _confirmed(conn, None, tmp_path)
    record_review(conn, ev, "rejected", "alice", "source retracted")
    assert latest_review(conn, ev)["decision"] == "rejected"
    with pytest.raises(FindingError):
        create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="new", finding_type="evidence_lead", evidence_ids=[ev])
    with pytest.raises(ReportBuildError):
        build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                              title="bad", finding_ids=[f["id"]], root=str(tmp_path))


def test_p1_03_supports_refutes_context_are_separate(conn, tmp_path):
    p, ev, f = _confirmed(conn, None, tmp_path)
    # Create two further evidence rows on another unit/chunk for refutes/context.
    unit = conn.execute("SELECT knowledge_unit_id,chunk_id FROM knowledge_evidence WHERE id=%s", (ev,)).fetchone()
    ref = conn.execute("""INSERT INTO knowledge_evidence (knowledge_unit_id,chunk_id,stance,locator,quote)
                          VALUES (%s,%s,'refutes','p.1','反证引用') RETURNING id""",
                       (unit[0], unit[1])).fetchone()[0]
    record_review(conn, str(ref), "accepted", "alice", "refute checked")
    g = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="mixed support/refute", finding_type="evidence_lead",
                       evidence_ids=[ev])
    from unsheltered.services.findings import add_evidence
    add_evidence(conn, g["id"], str(ref), "refutes")
    g = confirm_finding(conn, g["id"], reviewer="alice", human_note="both sides checked")
    report = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                   title="mixed", finding_ids=[g["id"]], root=str(tmp_path))
    md = report["markdown"]
    assert "支持证据" in md and "反驳证据" in md
    assert "反证引用" in md
    assert "存在反证" in md
    assert report["structured"]["finding_snapshot"][0]["evidence_reviews"]


def test_p1_04_conflict_full_history_in_report(conn, tmp_path):
    p, ev, f = _confirmed(conn, None, tmp_path)
    p = proj.add_conflict(p["project_id"], issue="口径", claim_a="A 值", claim_b="B 值",
                          conflict_type="statistical_scope", source_a="S1", source_b="S2",
                          root=str(tmp_path))
    from unsheltered.services.research_report import resolve_conflict
    cid = p["conflicts"][0]["id"]
    resolve_conflict(p["project_id"], cid, status="retained", resolution="口径不同",
                     reviewer="alice", reason="范围不同", root=str(tmp_path))
    report = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                   title="conflict", finding_ids=[f["id"]], root=str(tmp_path))
    md = report["markdown"]
    for token in ("A 值", "B 值", "statistical_scope", "retained", "口径不同", "alice", "范围不同"):
        assert token in md


def test_p1_05_review_change_marks_impact(conn, tmp_path):
    p, ev, f = _confirmed(conn, None, tmp_path)
    built = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                  title="impact", finding_ids=[f["id"]], root=str(tmp_path))
    record_review(conn, ev, "rejected", "alice", "retracted")
    impact = impact_analysis(conn, p["project_id"], built["version"], root=str(tmp_path))
    assert impact["affected_count"] == 1
    assert "evidence_review_changed" in impact["affected"][0]["reasons"]
    assert impact["stale"] is True


def test_p1_08_confirmed_finding_and_history_are_immutable(conn, tmp_path):
    p, ev, f = _confirmed(conn, None, tmp_path)
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("UPDATE research_findings SET statement='rewrite' WHERE id=%s", (f["id"],))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("DELETE FROM finding_evidence WHERE finding_id=%s", (f["id"],))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("DELETE FROM research_findings WHERE id=%s", (f["id"],))
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("TRUNCATE research_findings CASCADE")


def test_p1_07_verified_span_real_offsets_hash_ranges(conn, tmp_path):
    import hashlib, json
    p, ev, f = _confirmed(conn, None, tmp_path)
    row = conn.execute("""SELECT e.quote,c.body,c.page_start FROM knowledge_evidence e
                          JOIN chunks c ON c.id=e.chunk_id WHERE e.id=%s""", (ev,)).fetchone()
    quote, body, page = row
    start = body.index(quote)
    good = hashlib.sha256(quote.encode()).hexdigest()
    # wrong offset
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO evidence_spans
                (evidence_id,page_start,page_end,char_start,char_end,ranges,precision,quote_sha256,validation_status)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,'page_char',%s,'verified')""",
                (ev, page, page, start + 1, start + len(quote) + 1,
                 json.dumps([[start, start + len(quote)]]), good))
    # wrong hash
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO evidence_spans
                (evidence_id,page_start,page_end,char_start,char_end,ranges,precision,quote_sha256,validation_status)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,'page_char',%s,'verified')""",
                (ev, page, page, start, start + len(quote),
                 json.dumps([[start, start + len(quote)]]), "0" * 64))
    # wrong ranges length
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO evidence_spans
                (evidence_id,page_start,page_end,char_start,char_end,ranges,precision,quote_sha256,validation_status)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,'page_char',%s,'verified')""",
                (ev, page, page, start, start + len(quote),
                 json.dumps([[start, start + len(quote) - 1]]), good))


def test_p1_06_concurrent_report_and_argument_writes(tmp_path):
    import threading
    p = proj.create_project(name="concurrent", research_question="并发", root=str(tmp_path))
    errors = []
    def reports():
        try:
            for i in range(5):
                proj.save_report(p["project_id"], markdown="# r%d" % i,
                                 structured={"i": i}, root=str(tmp_path))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    def args():
        try:
            for i in range(5):
                from unsheltered.services.research_report import add_argument
                add_argument(p["project_id"], claim="arg %d" % i, finding_ids=[],
                             evidence_ids=[], root=str(tmp_path))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    ts = [threading.Thread(target=reports), threading.Thread(target=args)]
    for t in ts: t.start()
    for t in ts: t.join()
    assert not errors
    after = proj.get_project(p["project_id"], str(tmp_path))
    assert len(after["report_versions"]) == 5
    assert len(after["arguments"]) == 5


def test_p1_02_cross_project_evidence_rejected(conn, tmp_path):
    from test_research_report import _second_source
    p = proj.create_project(name="owner", research_question="归属", root=str(tmp_path))
    seed, cid, chunk_id, body = _setup_candidate(conn)
    from unsheltered.services.evidence_store import promote_candidate
    from unsheltered.services.project_sources import bind_source
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="P1-OWNER",
                                 reviewer="alice", reason="ok")
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    _sid2, _did2, ev2 = _second_source(conn, title="other project source")
    with pytest.raises(FindingError):
        create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="bad", finding_type="evidence_lead",
                       evidence_ids=[ev2])
    good = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                          statement="good", finding_type="evidence_lead",
                          evidence_ids=[promoted["evidence_id"]])
    assert good["id"]


def test_preflight_is_read_only_and_detects_schema(conn):
    from unsheltered.services.migration_preflight import preflight
    result = preflight(conn)
    assert result["status"] in ("ok", "blocked")
    assert "checks" in result and "safe_to_migrate" in result
    # preflight must not create or mutate rows
    before = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    preflight(conn)
    assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == before
