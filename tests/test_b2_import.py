"""G2-B-B2-1：JSONL 校验、dry-run、事务导入测试（临时数据库）。"""
from __future__ import annotations

import dataclasses
import json
import os
import uuid

import pytest

from unsheltered import migrations
from unsheltered.services import knowledge_import as ki


def _admin(pg_env):
    from dbtest import open_guarded
    return open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)


@pytest.fixture(scope="module")
def b2env(pg_env):
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "b2_test"')
    admin.execute('CREATE DATABASE "b2_test"')
    admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db="b2_test")
    migrations.apply_all(settings, verbose=False)

    from dbtest import open_guarded
    conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    try:
        def source(title):
            return conn.execute("""INSERT INTO sources (kind,title,year,language)
                                   VALUES ('report',%s,2024,'en') RETURNING id""",
                                (title,)).fetchone()[0]
        s1, s2 = source("B2 source one"), source("B2 source two")
        sf1 = conn.execute("""INSERT INTO source_files
            (source_id,sha256,size_bytes,mime,storage_path)
            VALUES (%s,%s,10,'text/plain','/tmp/b2-a') RETURNING id""",
            (s1, "a" * 64)).fetchone()[0]
        sf2 = conn.execute("""INSERT INTO source_files
            (source_id,sha256,size_bytes,mime,storage_path)
            VALUES (%s,%s,10,'text/plain','/tmp/b2-b') RETURNING id""",
            (s2, "b" * 64)).fetchone()[0]
        def doc(sid, sfid, sha):
            return conn.execute("""INSERT INTO documents
                (source_id,source_file_id,file_sha256,version,is_current,kind,
                 parser,page_count,status,language)
                VALUES (%s,%s,%s,1,true,'manual','manual',1,'pending','en') RETURNING id""",
                (sid, sfid, sha)).fetchone()[0]
        d1, d2 = doc(s1, sf1, "a" * 64), doc(s2, sf2, "b" * 64)
        def chunk(did, ordinal, page, body):
            return conn.execute("""INSERT INTO chunks
                (document_id,ordinal,kind,body,char_start,char_end,page_start,locator)
                VALUES (%s,%s,'paragraph',%s,0,%s,%s,%s) RETURNING id""",
                (did, ordinal, body, len(body), page, "p.%d" % page)).fetchone()[0]
        c1 = chunk(d1, 0, 1, "The recommendation algorithm shapes what a user sees on the feed.")
        c2 = chunk(d1, 1, 2, "Long quote sample: " + "knowledge " * 30)
        c3 = chunk(d2, 0, 1, "Other document text about creator commercialization.")
    finally:
        conn.close()
    yield {"settings": settings, "pgdata": pg_env["pgdata"], "pg_env": pg_env,
           "s1": str(s1), "s2": str(s2), "d1": str(d1), "d2": str(d2),
           "c1": str(c1), "c2": str(c2), "c3": str(c3),
           "body1": "The recommendation algorithm shapes what a user sees on the feed.",
           "body2": "Long quote sample: " + "knowledge " * 30}
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "b2_test"')
    admin.close()


def _conn(env):
    from dbtest import open_guarded
    return open_guarded(env["settings"], env["pgdata"], autocommit=True)


def _code(prefix="SRC-FACT-"):
    return prefix + uuid.uuid4().hex[:12]


def _item(env, **overrides):
    item = {
        "item_id": str(uuid.uuid4()),
        "source_id": env["s1"],
        "document_id": env["d1"],
        "chunk_id": env["c1"],
        "code": _code(),
        "kind": "fact",
        "provenance": "imported",
        "statement": "TikTok's recommendation algorithm shapes feed content.",
        "quote": env["body1"][:50],
        "locator": "p.1",
        "source_quality": "primary",
        "freshness": "long_term",
        "evidence_status": "single_source",
        "review_state": "ai_extracted",
        "evidence": [{"chunk_id": env["c1"], "stance": "supports",
                      "quote": env["body1"][:50], "locator": "p.1"}],
    }
    item.update(overrides)
    return item


def _errors(conn, item):
    return ki.validate_items(conn, [item]).errors


def test_valid_imported_item(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env)
        result = ki.import_items(conn, [item], batch_id="batch-valid")
        assert result["inserted"] == 1, result["failures"]
        row = conn.execute("""SELECT id,provenance,review_state,quote,locator
                              FROM knowledge_units WHERE code=%s""", (item["code"],)).fetchone()
        assert row and row[1] == "imported" and row[2] == "ai_extracted"
        assert row[3] == item["quote"] and row[4] == item["locator"]
        ev = conn.execute("""SELECT stance,quote,locator FROM knowledge_evidence
                             WHERE knowledge_unit_id=%s""", (row[0],)).fetchall()
        assert ev == [("supports", item["quote"], "p.1")]
        audit = conn.execute("""SELECT detail FROM audit_log
                                WHERE action='knowledge.extract.import'
                                  AND detail->>'batch_id'='batch-valid'""").fetchone()
        assert audit and audit[0]["inserted"] == 1
    finally:
        conn.close()


def test_valid_ai_item_context_anchor(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env, code=_code("INF-"), provenance="ai", kind="theory",
                     quote=None, locator=None,
                     evidence=[{"chunk_id": b2env["c1"], "stance": "context",
                                "quote": b2env["body1"][:50], "locator": "p.1"}])
        result = ki.import_items(conn, [item])
        assert result["inserted"] == 1
        row = conn.execute("""SELECT provenance,quote,locator FROM knowledge_units
                              WHERE code=%s""", (item["code"],)).fetchone()
        assert row == ("ai", None, "p.1")
    finally:
        conn.close()


@pytest.mark.parametrize("case", ["quote", "locator", "document", "source", "evidence"])
def test_invalid_structural_fields(b2env, case):
    conn = _conn(b2env)
    try:
        if case == "quote":
            item = _item(b2env, quote="NOT IN THE CHUNK")
            expected = "quote"
        elif case == "locator":
            item = _item(b2env, locator="p.99")
            expected = "locator"
        elif case == "document":
            item = _item(b2env, document_id=b2env["d2"])
            expected = "chunk_id"
        elif case == "source":
            item = _item(b2env, source_id=b2env["s2"])
            expected = "chunk_id"
        else:
            item = _item(b2env, evidence=[])
            expected = "evidence"
        errors = _errors(conn, item)
        assert errors, "应校验失败"
        assert any(expected == e["field"] or expected in e["field"] for e in errors), errors
    finally:
        conn.close()


def test_quote_too_long(b2env):
    conn = _conn(b2env)
    try:
        long_quote = b2env["body2"][:250]
        item = _item(b2env, quote=long_quote, locator="p.2",
                     evidence=[{"chunk_id": b2env["c2"], "stance": "supports",
                                "quote": long_quote, "locator": "p.2"}],
                     chunk_id=b2env["c2"])
        errors = _errors(conn, item)
        assert any(e["field"] == "quote" for e in errors)
    finally:
        conn.close()


def test_imported_requires_evidence(b2env):
    conn = _conn(b2env)
    try:
        errors = _errors(conn, _item(b2env, evidence=[]))
        assert any("evidence" in e["field"] for e in errors)
    finally:
        conn.close()


def test_ai_supports_forbidden(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env, code=_code("INF-"), provenance="ai", quote=None, locator=None,
                     evidence=[{"chunk_id": b2env["c1"], "stance": "supports",
                                "quote": b2env["body1"][:50], "locator": "p.1"}])
        errors = _errors(conn, item)
        assert any(e["field"] == "stance" and "supports" in e["actual"] for e in errors)
    finally:
        conn.close()


def test_ai_requires_inf_prefix(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env, provenance="ai", code=_code("SRC-"), quote=None, locator=None,
                     evidence=[{"chunk_id": b2env["c1"], "stance": "context",
                                "quote": b2env["body1"][:50], "locator": "p.1"}])
        errors = _errors(conn, item)
        assert any(e["field"] == "code" for e in errors)
    finally:
        conn.close()


def test_reviewed_state_forbidden(b2env):
    conn = _conn(b2env)
    try:
        assert _errors(conn, _item(b2env, review_state="reviewed"))
        assert _errors(conn, _item(b2env, reviewed_by="someone"))
        assert _errors(conn, _item(b2env, reviewed_at="2026-01-01T00:00:00Z"))
    finally:
        conn.close()


def test_code_duplicate_exact_skips(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env)
        assert ki.import_items(conn, [item])["inserted"] == 1
        again = ki.import_items(conn, [item])
        assert again["skipped"] == 1 and again["inserted"] == 0
        dry = ki.dry_run(conn, [item])
        assert dry["would_skip"] == 1 and dry["would_insert"] == 0
    finally:
        conn.close()


def test_code_duplicate_conflict(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env)
        assert ki.import_items(conn, [item])["inserted"] == 1
        changed = dict(item, statement="A different statement")
        dry = ki.dry_run(conn, [changed])
        assert dry["conflicts"] == 1
        result = ki.import_items(conn, [changed])
        assert result["conflicts"] == 1 and result["inserted"] == 0
    finally:
        conn.close()


def test_evidence_failure_rolls_back_item(b2env):
    conn = _conn(b2env)
    try:
        item = _item(b2env, evidence=[
            {"chunk_id": b2env["c1"], "stance": "supports",
             "quote": b2env["body1"][:50], "locator": "p.1"},
            {"chunk_id": b2env["c1"], "stance": "supports",
             "quote": b2env["body1"][:50], "locator": "p.1"},
        ])
        result = ki.import_items(conn, [item])
        assert result["failed"] == 1 and result["inserted"] == 0
        assert conn.execute("SELECT count(*) FROM knowledge_units WHERE code=%s",
                            (item["code"],)).fetchone()[0] == 0
        assert conn.execute("""SELECT count(*) FROM knowledge_evidence e
                               JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                               WHERE u.code=%s""", (item["code"],)).fetchone()[0] == 0
    finally:
        conn.close()


def test_one_failure_others_continue(b2env):
    conn = _conn(b2env)
    try:
        bad = _item(b2env, evidence=[
            {"chunk_id": b2env["c1"], "stance": "supports", "quote": b2env["body1"][:50], "locator": "p.1"},
            {"chunk_id": b2env["c1"], "stance": "supports", "quote": b2env["body1"][:50], "locator": "p.1"},
        ])
        good = _item(b2env)
        result = ki.import_items(conn, [bad, good])
        assert result["failed"] == 1 and result["inserted"] == 1
        assert conn.execute("SELECT count(*) FROM knowledge_units WHERE code=%s",
                            (good["code"],)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM knowledge_units WHERE code=%s",
                            (bad["code"],)).fetchone()[0] == 0
    finally:
        conn.close()


def test_repeat_batch_skips(b2env):
    conn = _conn(b2env)
    try:
        items = [_item(b2env), _item(b2env)]
        first = ki.import_items(conn, items)
        second = ki.import_items(conn, items)
        assert first["inserted"] == 2 and second["skipped"] == 2 and second["inserted"] == 0
    finally:
        conn.close()


def test_prevalidation_failure_zero_writes(b2env):
    conn = _conn(b2env)
    try:
        before_units = conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0]
        before_audit = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
        bad = _item(b2env, quote="NOT A SUBSTRING")
        good = _item(b2env)
        with pytest.raises(ki.ImportValidationError) as exc:
            ki.import_items(conn, [bad, good])
        assert exc.value.errors
        assert conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0] == before_units
        assert conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == before_audit
        assert conn.execute("SELECT count(*) FROM knowledge_units WHERE code=%s",
                            (good["code"],)).fetchone()[0] == 0
    finally:
        conn.close()


def test_outer_rollback_leaves_no_audit(b2env):
    from dbtest import open_guarded
    code = _code()
    before_conn = _conn(b2env)
    before_audit = before_conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    before_conn.close()
    conn = open_guarded(b2env["settings"], b2env["pgdata"], autocommit=False)
    try:
        item = _item(b2env, code=code)
        try:
            with conn.transaction():
                result = ki.import_items(conn, [item])
                assert result["inserted"] == 1
                raise RuntimeError("outer rollback")
        except RuntimeError:
            pass
    finally:
        conn.close()
    check = _conn(b2env)
    try:
        assert check.execute("SELECT count(*) FROM knowledge_units WHERE code=%s",
                             (code,)).fetchone()[0] == 0
        assert check.execute("SELECT count(*) FROM audit_log").fetchone()[0] == before_audit
    finally:
        check.close()


def test_dry_run_no_writes(b2env):
    conn = _conn(b2env)
    try:
        before_units = conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0]
        before_audit = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
        item = _item(b2env)
        result = ki.dry_run(conn, [item])
        assert result["dry_run"] is True and result["would_insert"] == 1
        assert conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0] == before_units
        assert conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == before_audit
    finally:
        conn.close()
