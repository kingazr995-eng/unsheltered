"""G2-C-04：Evidence 数据库闭环测试（临时数据库）。"""
from __future__ import annotations

import json

import pytest

from unsheltered.services.evidence_store import (
    EvidenceStoreError, latest_review, persist_brief_version, persist_candidates,
    promote_candidate, record_review, revise_evidence, table_exists,
)
from test_b2_knowledge_brief import _seed


def _chunk(conn, did):
    return conn.execute("SELECT id,body FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1",
                        (did,)).fetchone()


def _setup_candidate(conn):
    seed = _seed(conn)
    _old_chunk, body = _chunk(conn, seed["did"])
    # chunks 是 append-only；新建一个 ranges 可一一映射的 chunk 来验证 page_char。
    chunk_id = conn.execute(
        """INSERT INTO chunks
           (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
           VALUES (%s,99,'paragraph',%s,0,%s,1,1,'p.99',%s::jsonb) RETURNING id""",
        (seed["did"], body, len(body), json.dumps([[0, len(body)]]))).fetchone()[0]
    run = conn.execute("""INSERT INTO extraction_runs (document_id,status,created_by)
                          VALUES (%s,'running','test') RETURNING id""", (seed["did"],)).fetchone()[0]
    result = {
        "extraction_run_id": str(run),
        "candidates": [{
            "candidate_id": "CAND-TEST-1",
            "document_id": str(seed["did"]), "chunk_id": str(chunk_id),
            "source_id": str(seed["sid"]),
            "quote": body, "statement": "测试候选事实",
            "evidence_type": "direct", "temporal": {"text": "2024"},
            "subjects": ["测试"], "uncertainty": "low",
        }],
    }
    ids = persist_candidates(conn, result)
    return seed, ids[0], str(chunk_id), body


def test_tables_exist(conn):
    for t in ("extraction_candidates", "evidence_attributes", "evidence_spans",
              "evidence_reviews", "research_brief_versions"):
        assert table_exists(conn, t)


def test_candidate_promote_review_revision(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    assert cid
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="TEST-C04-UNIT",
                                 reviewer="test-reviewer", reason="核对 chunk")
    assert promoted["status"] == "promoted"
    evid = promoted["evidence_id"]
    assert latest_review(conn, evid)["decision"] == "accepted"
    attrs = conn.execute("SELECT evidence_type,uncertainty FROM evidence_attributes WHERE evidence_id=%s",
                          (evid,)).fetchone()
    assert attrs == ("direct", "low")
    span = conn.execute("SELECT page_start,precision,validation_status FROM evidence_spans WHERE evidence_id=%s",
                        (evid,)).fetchone()
    assert span[0] >= 1 and span[1] == "page_char" and span[2] == "verified"
    with pytest.raises(EvidenceStoreError):
        record_review(conn, evid, "accepted", "", "reason")
    revised = revise_evidence(conn, evid, quote=body, reviewer="test-reviewer",
                              reason="修订引用")
    assert revised["supersedes"] == evid
    assert latest_review(conn, evid)["decision"] == "needs_revision"
    assert latest_review(conn, revised["evidence_id"]) is None
    # 两行 Evidence 都保留：原行 + 修订行
    rows = conn.execute("SELECT id,supersedes_evidence_id FROM knowledge_evidence WHERE knowledge_unit_id=%s",
                        (conn.execute("SELECT id FROM knowledge_units WHERE code='TEST-C04-UNIT'").fetchone()[0],)).fetchall()
    assert len(rows) == 2
    assert any(str(r[1]) == evid for r in rows)


def test_brief_version_snapshot(conn):
    id1 = persist_brief_version(conn, research_id="RES-C04-TEST", markdown="# v1",
                                structured={"version": 1},
                                evidence_snapshot={"evidence": ["e1"]},
                                actor="test")
    id2 = persist_brief_version(conn, research_id="RES-C04-TEST", markdown="# v2",
                                structured={"version": 2},
                                evidence_snapshot={"evidence": ["e1", "e2"]},
                                actor="test")
    assert id1 and id2 and id1 != id2
    rows = conn.execute("SELECT version,status FROM research_brief_versions WHERE research_id=%s ORDER BY version",
                        ("RES-C04-TEST",)).fetchall()
    assert rows == [(1, "generated"), (2, "generated")]


def test_failed_revision_does_not_insert_invalid_evidence(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="TEST-C04-BADREV",
                                 reviewer="test-reviewer", reason="ok")
    before_items = conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0]
    before_reviews = conn.execute("SELECT count(*) FROM evidence_reviews").fetchone()[0]
    with pytest.raises(EvidenceStoreError):
        revise_evidence(conn, promoted["evidence_id"], quote="不在原文中的引用",
                        reviewer="test-reviewer", reason="bad")
    assert conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0] == before_items
    assert conn.execute("SELECT count(*) FROM evidence_reviews").fetchone()[0] == before_reviews
