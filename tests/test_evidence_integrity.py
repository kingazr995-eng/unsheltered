"""G3-1：Evidence Integrity 回归（临时 PostgreSQL；含 027 约束）。"""
from __future__ import annotations

import uuid

import pytest

from unsheltered.services import evidence_store as es
from unsheltered.services import knowledge_review as kr
from unsheltered.services.evidence_store import (
    EvidenceStoreError, persist_candidates, promote_candidate, revise_evidence,
)
from test_b2_knowledge_brief import _seed
from test_evidence_store import _setup_candidate


def _unit(conn, source_id, code, *, kind="fact", evidence_status="single_source",
          state="ai_extracted", quote=None):
    return conn.execute(
        """INSERT INTO knowledge_units
           (code,kind,statement,source_id,locator,quote,source_quality,freshness,
            evidence_status,provenance,review_state,reviewed_by,reviewed_at)
           VALUES (%s,%s,'测试断言',%s,'p.1',%s,'primary','period',%s,'human',%s,
                   CASE WHEN %s IN ('reviewed','approved') THEN 'tester' ELSE NULL END,
                   CASE WHEN %s IN ('reviewed','approved') THEN now() ELSE NULL END)
           RETURNING id""",
        (code, kind, source_id, quote, evidence_status, state, state, state)).fetchone()[0]


def _evidence(conn, unit_id, chunk_id, quote):
    return str(conn.execute(
        """INSERT INTO knowledge_evidence
           (knowledge_unit_id,chunk_id,stance,locator,quote)
           VALUES (%s,%s,'supports','p.1',%s) RETURNING id""",
        (unit_id, chunk_id, quote)).fetchone()[0])


def _verified_span(conn, evidence_id, quote, page=1):
    import hashlib, json
    body = conn.execute("SELECT body FROM chunks WHERE id=(SELECT chunk_id FROM knowledge_evidence WHERE id=%s)",
                        (evidence_id,)).fetchone()[0]
    start = body.index(quote)
    return conn.execute(
        """INSERT INTO evidence_spans
           (evidence_id,page_start,page_end,char_start,char_end,ranges,precision,
            quote_sha256,validation_status)
           VALUES (%s,%s,%s,%s,%s,%s::jsonb,'page_char',%s,'verified') RETURNING id""",
        (evidence_id, page, page, start, start + len(quote),
         json.dumps([[start, start + len(quote)]]),
         hashlib.sha256(quote.encode()).hexdigest())).fetchone()[0]


def test_zero_evidence_cannot_review_or_approve(conn):
    seed = _seed(conn)
    unit = _unit(conn, seed["sid"], "G3-NO-EVIDENCE")
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "G3-NO-EVIDENCE", "confirm", "alice", "无证据")
    import psycopg
    with pytest.raises(psycopg.Error) as exc:
        with conn.transaction():
            conn.execute("""UPDATE knowledge_units SET review_state='reviewed',
                            reviewed_by='alice', reviewed_at=now() WHERE id=%s""", (unit,))
    assert "Evidence" in str(exc.value)


def test_verified_fact_requires_verified_span(conn):
    seed = _seed(conn)
    unit = _unit(conn, seed["sid"], "G3-VERIFIED", evidence_status="verified")
    chunk = conn.execute("SELECT id,body FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1",
                         (seed["did"],)).fetchone()
    ev = _evidence(conn, unit, chunk[0], chunk[1])
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "G3-VERIFIED", "confirm", "alice", "证据存在")
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "G3-VERIFIED", "confirm", "alice", "证据存在")
    _verified_span(conn, ev, chunk[1])
    assert kr.decide_review(conn, "G3-VERIFIED", "confirm", "alice", "有 verified span")["after"] == "reviewed"


def test_cross_source_candidate_promotion_rejected(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    other_sid = conn.execute("""INSERT INTO sources (kind,title,year,language)
        VALUES ('report','G3 other',2024,'en') RETURNING id""").fetchone()[0]
    other_sf = conn.execute("""INSERT INTO source_files
        (source_id,sha256,size_bytes,mime,storage_path)
        VALUES (%s,%s,10,'text/plain','/tmp/g3-other.txt') RETURNING id""",
        (other_sid, "a" * 64)).fetchone()[0]
    other_doc = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
        VALUES (%s,%s,%s,1,true,'manual','manual',1,'pending','en') RETURNING id""",
        (other_sid, other_sf, "a" * 64)).fetchone()[0]
    other_chunk = conn.execute("""INSERT INTO chunks
        (document_id,ordinal,kind,body,char_start,char_end,page_start,locator)
        VALUES (%s,0,'paragraph','other body',0,10,1,'p.1') RETURNING id""",
        (other_doc,)).fetchone()[0]
    conn.execute("ALTER TABLE extraction_candidates DISABLE TRIGGER candidate_ownership_guard")
    try:
        run = conn.execute("""INSERT INTO extraction_runs (document_id,status,created_by)
            VALUES (%s,'running','test') RETURNING id""", (seed["did"],)).fetchone()[0]
        persist_candidates(conn, {"extraction_run_id": str(run), "candidates": [{
            "candidate_id": "CAND-G3-MISMATCH",
            "document_id": str(seed["did"]), "chunk_id": str(other_chunk),
            "source_id": str(other_sid), "quote": "other body",
            "statement": "跨来源候选", "evidence_type": "direct",
            "temporal": {}, "subjects": [], "uncertainty": "low",
        }]})
    finally:
        conn.execute("ALTER TABLE extraction_candidates ENABLE TRIGGER candidate_ownership_guard")
    with pytest.raises(EvidenceStoreError):
        promote_candidate(conn, "CAND-G3-MISMATCH", unit_code="G3-MISMATCH",
                          reviewer="tester", reason="不应通过")
    assert conn.execute("SELECT count(*) FROM knowledge_units WHERE code='G3-MISMATCH'").fetchone()[0] == 0


def test_span_wrong_quote_and_page_are_rejected(conn):
    seed = _seed(conn)
    unit = _unit(conn, seed["sid"], "G3-BAD-SPAN")
    chunk = conn.execute("SELECT id FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1",
                         (seed["did"],)).fetchone()[0]
    ev = _evidence(conn, unit, chunk, "wrong quote")
    import hashlib, json, psycopg
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO evidence_spans
                (evidence_id,page_start,page_end,char_start,char_end,ranges,precision,
                 quote_sha256,validation_status)
                VALUES (%s,1,1,0,5,'[[0,5]]'::jsonb,'page_char',%s,'verified')""",
                (ev, hashlib.sha256(b"wrong quote").hexdigest()))
    # page outside document page_count
    unit2 = _unit(conn, seed["sid"], "G3-BAD-SPAN-2")
    ev2 = _evidence(conn, unit2, chunk, "wrong quote")
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO evidence_spans
                (evidence_id,page_start,page_end,char_start,char_end,ranges,precision,
                 quote_sha256,validation_status)
                VALUES (%s,99,99,0,5,'[[0,5]]'::jsonb,'page_char',%s,'verified')""",
                (ev2, hashlib.sha256(b"wrong quote").hexdigest()))


def test_evidence_supersession_constraints(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="G3-SUP",
                                 reviewer="tester", reason="ok")
    unit_id = promoted["unit_id"]
    first = promoted["evidence_id"]
    second = conn.execute("""INSERT INTO knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote,supersedes_evidence_id)
        VALUES (%s,%s,'context','p.99',%s,%s) RETURNING id""",
        (unit_id, chunk_id, body, first)).fetchone()[0]
    import psycopg
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO knowledge_evidence
                (knowledge_unit_id,chunk_id,stance,locator,quote,supersedes_evidence_id)
                VALUES (%s,%s,'context','p.99',%s,%s)""", (unit_id, chunk_id, body, first))
    # 自引用
    fixed = uuid.uuid4()
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO knowledge_evidence
                (id,knowledge_unit_id,chunk_id,stance,locator,quote,supersedes_evidence_id)
                VALUES (%s,%s,%s,'context','p.99',%s,%s)""",
                (fixed, unit_id, chunk_id, body, fixed))
    # 跨 unit
    other_unit = _unit(conn, seed["sid"], "G3-SUP-OTHER")
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO knowledge_evidence
                (knowledge_unit_id,chunk_id,stance,locator,quote,supersedes_evidence_id)
                VALUES (%s,%s,'context','p.99',%s,%s)""",
                (other_unit, chunk_id, body, first))
    # 当前视图只保留未被替代的行
    current = conn.execute("SELECT id FROM v_evidence_current WHERE knowledge_unit_id=%s", (unit_id,)).fetchall()
    assert [str(x[0]) for x in current] == [str(second)]


def test_promote_and_revise_rollback_on_late_failure(conn, monkeypatch):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    before = {t: conn.execute("SELECT count(*) FROM %s" % t).fetchone()[0]
              for t in ("knowledge_units", "knowledge_evidence", "evidence_attributes", "evidence_reviews", "evidence_spans")}
    def boom(*a, **k): raise RuntimeError("injected span failure")
    real_insert = es._insert_span
    monkeypatch.setattr(es, "_insert_span", boom)
    with pytest.raises(RuntimeError):
        promote_candidate(conn, "CAND-TEST-1", unit_code="G3-ROLLBACK",
                          reviewer="tester", reason="ok")
    for t, n in before.items():
        assert conn.execute("SELECT count(*) FROM %s" % t).fetchone()[0] == n
    monkeypatch.setattr(es, "_insert_span", real_insert)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="G3-ROLLBACK-OK",
                                 reviewer="tester", reason="ok")
    before2 = conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0]
    with pytest.raises(RuntimeError):
        monkeypatch.setattr(es, "_insert_span", boom)
        revise_evidence(conn, promoted["evidence_id"], quote=body,
                        reviewer="tester", reason="bad")
    assert conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0] == before2


def test_migration_027_objects_exist(conn):
    assert conn.execute("SELECT count(*) FROM schema_migrations WHERE version='027_evidence_integrity.sql'").fetchone()[0] == 1
    assert conn.execute("SELECT to_regclass('public.v_evidence_current')").fetchone()[0] is not None
    assert conn.execute("""SELECT count(*) FROM pg_indexes
        WHERE tablename='knowledge_evidence' AND indexname='evidence_one_successor'""").fetchone()[0] == 1
    for trigger in ("evidence_ownership_guard", "candidate_ownership_guard",
                    "evidence_spans_verified_guard", "evidence_supersession_guard"):
        assert conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname=%s", (trigger,)).fetchone()[0] >= 1


def test_verified_fact_finding_requires_supporting_evidence(conn, tmp_path):
    from unsheltered.services.research import build_research_pack
    from unsheltered.services.research_workflow import ResearchWorkflowError, add_finding
    _seed(conn)
    pack = build_research_pack(conn, out_root=str(tmp_path), research_id="RES-G3-FIND",
                               title="G3", research_question="证据完整性？",
                               time_range="2024-2024", keywords=["347"])
    base = pack["out_dir"]
    with pytest.raises(ResearchWorkflowError):
        add_finding(conn, out_root=str(tmp_path), research_id="RES-G3-FIND",
                    finding_type="verified_fact", statement="无证据事实",
                    supporting_evidence_ids=[], reviewer="tester",
                    human_note="不应通过")


def test_supersession_concurrent_single_successor(pg_env):
    import dataclasses
    import psycopg
    import threading
    import uuid
    from unsheltered import migrations
    from dbtest import open_guarded
    db = "g3_concurrent_" + uuid.uuid4().hex[:8]
    admin = psycopg.connect(dataclasses.replace(pg_env["settings"], pg_db="postgres").dsn,
                            autocommit=True)
    admin.execute('CREATE DATABASE "%s"' % db)
    admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    migrations.apply_all(settings, verbose=False)
    base_conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    try:
        seed, cid, chunk_id, body = _setup_candidate(base_conn)
        promoted = promote_candidate(base_conn, "CAND-TEST-1", unit_code="G3-CONCURRENT",
                                     reviewer="tester", reason="ok")
        unit_id = promoted["unit_id"]
        base_ev = promoted["evidence_id"]
    finally:
        base_conn.close()
    barrier = threading.Barrier(2)
    outcomes = []
    def worker(stance):
        c = psycopg.connect(settings.dsn, autocommit=True)
        try:
            barrier.wait()
            try:
                c.execute("""INSERT INTO knowledge_evidence
                    (knowledge_unit_id,chunk_id,stance,locator,quote,supersedes_evidence_id)
                    VALUES (%s,%s,%s,'p.99',%s,%s)""",
                    (unit_id, chunk_id, stance, body, base_ev))
                outcomes.append("ok")
            except psycopg.Error:
                outcomes.append("blocked")
        finally:
            c.close()
    ts = [threading.Thread(target=worker, args=(s,)) for s in ("context", "refutes")]
    for t in ts: t.start()
    for t in ts: t.join()
    assert sorted(outcomes) == ["blocked", "ok"]
    admin = psycopg.connect(dataclasses.replace(pg_env["settings"], pg_db="postgres").dsn,
                            autocommit=True)
    try:
        admin.execute('DROP DATABASE IF EXISTS "%s"' % db)
    finally:
        admin.close()


def test_empty_quote_span_rejected(conn):
    seed = _seed(conn)
    unit = _unit(conn, seed["sid"], "G3-EMPTY-QUOTE")
    chunk = conn.execute("SELECT id FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1",
                         (seed["did"],)).fetchone()[0]
    with pytest.raises(EvidenceStoreError):
        es._insert_span(conn, str(uuid.uuid4()),
                        (chunk, "正文", "p.1", 1, 1, 0, 4, [], seed["sid"],
                         seed["did"], 8), "")


def test_evidence_supersession_cycle_rejected(conn):
    seed, cid, chunk_id, body = _setup_candidate(conn)
    promoted = promote_candidate(conn, "CAND-TEST-1", unit_code="G3-CYCLE",
                                 reviewer="tester", reason="ok")
    unit_id = promoted["unit_id"]
    first = promoted["evidence_id"]
    second = conn.execute("""INSERT INTO knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote,supersedes_evidence_id)
        VALUES (%s,%s,'context','p.99',%s,%s) RETURNING id""",
        (unit_id, chunk_id, body, first)).fetchone()[0]
    import psycopg
    # 模拟迁移前/异常写入，临时绕过 append-only 守卫，验证替代链触发器仍能拒绝环。
    conn.execute("ALTER TABLE knowledge_evidence DISABLE TRIGGER evidence_immutable")
    try:
        with pytest.raises(psycopg.Error):
            with conn.transaction():
                conn.execute("UPDATE knowledge_evidence SET supersedes_evidence_id=%s WHERE id=%s",
                             (second, first))
    finally:
        conn.execute("ALTER TABLE knowledge_evidence ENABLE TRIGGER evidence_immutable")
