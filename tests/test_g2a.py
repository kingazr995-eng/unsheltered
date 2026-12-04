"""G2-A 垂直切片测试：ingest → parse → persist → review → search → brief。"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import tempfile

import pytest

from unsheltered import migrations
from unsheltered.services import brief as brief_svc
from unsheltered.services import blob_audit
from uuid import UUID

from unsheltered.services import ingest as ingest_svc
from unsheltered.services import parse as parse_svc
from unsheltered.services import review as review_svc
from unsheltered.services import search as search_svc
from unsheltered import storage as storage_svc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P1 = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")


def _admin(pg_env):
    from dbtest import open_guarded
    return open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)


@pytest.fixture(scope="module")
def env(pg_env):
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "g2a_test"')
    admin.execute('CREATE DATABASE "g2a_test"')
    admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db="g2a_test")
    applied = migrations.apply_all(settings, verbose=False)
    assert "023_task_model.sql" in applied and "020_source_structure.sql" in applied
    yield {"settings": settings, "pgdata": pg_env["pgdata"], "pg_env": pg_env}
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "g2a_test"')
    admin.close()


@pytest.fixture(scope="module")
def storage(tmp_path_factory):
    return str(tmp_path_factory.mktemp("g2a-blobs"))


@pytest.fixture(scope="module")
def parsed(env, storage):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        spec = ingest_svc.SourceSpec(
            kind="paper", title="情境教学在国际中文词汇教学中的应用研究",
            authors=("迟玲",), year=2024, language="zh", doi="10.5281/zenodo.14167264",
            external_ids=(ingest_svc.ExternalId("doi", "10.5281/zenodo.14167264"),))
        result = ingest_svc.ingest(conn, storage, P1, spec, actor="test")
        parsed = parse_svc.parse_document(conn, result["source_file_id"], parser="pymupdf",
                                          actor="test")
    finally:
        conn.close()
    return {"ingest": result, "parse": parsed}


def test_tables_and_constraints(env):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        q = lambda s: conn.execute(s).fetchone()[0]
        assert q("SELECT to_regclass('public.parsing_runs')") is not None
        assert q("SELECT count(*) FROM pg_constraint WHERE conname='documents_source_file_hash_fkey'") == 1
        assert q("SELECT count(*) FROM pg_indexes WHERE indexname='documents_one_current_per_file_idx'") == 1
    finally:
        conn.close()


def test_ingest_sha_and_dedupe(env, storage):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        # 同一资料重复 ingest：用与 parsed fixture 相同的外部标识
        spec = ingest_svc.SourceSpec(
            kind="paper", title="情境教学在国际中文词汇教学中的应用研究",
            authors=("迟玲",), year=2024, doi="10.5281/zenodo.14167264",
            external_ids=(ingest_svc.ExternalId("doi", "10.5281/zenodo.14167264"),))
        first = ingest_svc.ingest(conn, storage, P1, spec, actor="test")
        second = ingest_svc.ingest(conn, storage, P1, spec, actor="test")
        assert first["source_file_id"] == second["source_file_id"]
        assert second["deduplicated"] is True
        sha = conn.execute("SELECT sha256 FROM source_files WHERE id=%s",
                           (first["source_file_id"],)).fetchone()[0]
        assert sha == ingest_svc.sha256_file(P1)[0]
    finally:
        conn.close()


def test_blob_write_verify_and_readonly(tmp_path):
    from unsheltered import storage as storage_svc
    ref = storage_svc.put_blob(P1, str(tmp_path / "blobs"))
    assert os.path.exists(ref.storage_path)
    assert os.stat(ref.storage_path).st_mode & 0o777 == 0o444
    assert storage_svc.verify_blob(ref) is True
    again = storage_svc.put_blob(P1, str(tmp_path / "blobs"))
    assert again.sha256 == ref.sha256
    with pytest.raises(storage_svc.StorageError):
        storage_svc.put_blob(str(tmp_path / "missing.pdf"), str(tmp_path / "blobs"))


def test_parse_persisted_and_ranges_roundtrip(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        output = parsed["parse"]
        doc = conn.execute(
            """SELECT d.id, d.source_file_id, d.parsing_run_id, d.file_sha256, d.version,
                      d.is_current, f.sha256
               FROM documents d JOIN source_files f ON f.id=d.source_file_id
               WHERE d.id=%s""", (output["document_id"],)).fetchone()
        assert doc and doc[1] and doc[2] and doc[5] is True
        assert doc[3] == doc[6], "documents.file_sha256 必须等于 source_files.sha256"
        chunks = conn.execute(
            "SELECT ranges, body, page_start FROM chunks WHERE document_id=%s ORDER BY ordinal",
            (output["document_id"],)).fetchall()
        assert chunks
        normalized = json.load(open(os.path.join(
            parse_svc.ARTIFACTS, output["parsing_run_id"], "normalized", "normalized.json")))
        pages = {int(p["page"]): p["text"] for p in normalized["pages"]}
        for ranges, body, page in chunks:
            text = pages[int(page)]
            sliced = "\n".join(text[int(s):int(e)] for s, e in ranges)
            assert sliced == body
    finally:
        conn.close()


def test_b1_locator_and_source_chain(env, parsed):
    """G2-B-B1：locator 必须由 page_start 派生，source→file→document→chunk 链路一致。"""
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        rows = conn.execute(
            """SELECT c.locator, c.page_start, c.page_end, d.source_id, d.source_file_id,
                      f.sha256, d.file_sha256, s.id
               FROM chunks c
               JOIN documents d ON d.id=c.document_id
               JOIN source_files f ON f.id=d.source_file_id
               JOIN sources s ON s.id=d.source_id
               WHERE d.id=%s ORDER BY c.ordinal""", (parsed["parse"]["document_id"],)).fetchall()
        assert rows
        for locator, p1, p2, source_id, file_id, file_sha, doc_sha, joined_source in rows:
            expected = "p.%d" % p1 if (p2 is None or p2 == p1) else "p.%d-%d" % (p1, p2)
            assert locator == expected
            assert source_id == joined_source
            assert file_sha == doc_sha
            assert len(file_sha) == 64
    finally:
        conn.close()


def test_reparse_new_version(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        second = parse_svc.parse_document(conn, parsed["ingest"]["source_file_id"],
                                          parser="pymupdf", actor="test", new_run=True)
        assert second["version"] == parsed["parse"]["version"] + 1
        rows = conn.execute(
            """SELECT id, version, is_current FROM documents
               WHERE source_file_id=%s ORDER BY version""",
            (parsed["ingest"]["source_file_id"],)).fetchall()
        assert sum(1 for r in rows if r[2]) == 1
        assert rows[-1][2] is True and rows[0][2] is False
    finally:
        conn.close()


def test_idempotent_same_key(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        again = parse_svc.parse_document(conn, parsed["ingest"]["source_file_id"],
                                         parser="pymupdf", actor="test")
        assert again.get("idempotent") is True
        assert again["document_id"] == parsed["parse"]["document_id"]
    finally:
        conn.close()


def test_review_generated_and_decided(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        items = review_svc.list_reviews(conn, document_id=parsed["parse"]["document_id"])
        assert items, "P1 应产生至少一个 review_item"
        before_chunks = conn.execute("SELECT count(*), sum(octet_length(body)) FROM chunks").fetchone()
        target = items[0]
        result = review_svc.decide_review(conn, target["id"], "accepted",
                                          reviewer="auditor", notes="测试复核")
        assert result["status"] == "accepted"
        after = conn.execute("SELECT status, reviewer FROM review_items WHERE id=%s",
                             (target["id"],)).fetchone()
        assert after == ("accepted", "auditor")
        audit = conn.execute("""SELECT count(*) FROM audit_log
                                WHERE action='review.decide' AND entity_id=%s""",
                             (target["id"],)).fetchone()[0]
        assert audit == 1
        assert conn.execute("SELECT count(*), sum(octet_length(body)) FROM chunks").fetchone() == before_chunks
    finally:
        conn.close()


def test_search_and_verification(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        hits = search_svc.search_chunks(conn, "情境教学", limit=5)
        assert hits
        assert all(brief_svc.verify_hit(conn, h) for h in hits)
        tampered = dict(hits[0], quote="伪造引用")
        assert brief_svc.verify_hit(conn, tampered) is False
    finally:
        conn.close()


def test_search_no_hit(env):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        assert search_svc.search_chunks(conn, "不存在的查询词XYZ", limit=5) == []
    finally:
        conn.close()


def test_two_source_files_have_independent_current(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        source_id = parsed["ingest"]["source_id"]
        sha = "b" * 64
        sf2 = conn.execute("""INSERT INTO source_files
            (source_id, sha256, size_bytes, mime, storage_path, role)
            VALUES (%s,%s,100,'application/pdf',%s,'scan') RETURNING id""",
            (source_id, sha, "blobs/" + sha)).fetchone()[0]
        conn.execute("""INSERT INTO documents
            (source_id, source_file_id, file_sha256, version, is_current,
             kind, parser, page_count, status)
            VALUES (%s,%s,%s,1,true,'pdf','pymupdf',10,'parsed')""",
            (source_id, sf2, sha))
        rows = conn.execute("""SELECT source_file_id, count(*) FROM documents
                               WHERE source_id=%s AND is_current GROUP BY source_file_id""",
                            (source_id,)).fetchall()
        assert len(rows) == 2 and all(r[1] == 1 for r in rows)
        import psycopg
        with pytest.raises(psycopg.Error):
            with conn.transaction():
                conn.execute("""INSERT INTO documents
                    (source_id, source_file_id, file_sha256, version, is_current,
                     kind, parser, page_count, status)
                    VALUES (%s,%s,%s,2,true,'pdf','pymupdf',10,'parsed')""",
                    (source_id, sf2, sha))
    finally:
        conn.close()


def test_parse_failure_leaves_no_document(env, tmp_path):
    from dbtest import open_guarded
    bad = tmp_path / "bad.txt"
    bad.write_text("这不是 PDF，解析器应失败。", encoding="utf-8")
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        spec = ingest_svc.SourceSpec(kind="report", title="坏输入测试", year=2024)
        result = ingest_svc.ingest(conn, str(tmp_path / "blobs"), str(bad), spec, actor="test")
        with pytest.raises(parse_svc.ParseError):
            parse_svc.parse_document(conn, result["source_file_id"], parser="pymupdf",
                                     actor="test")
        runs = conn.execute("""SELECT status, error_class FROM parsing_runs
                               WHERE source_file_id=%s ORDER BY created_at DESC LIMIT 1""",
                            (result["source_file_id"],)).fetchone()
        assert runs[0] == "failed" and runs[1] == "ParseFailed"
        assert conn.execute("SELECT count(*) FROM documents WHERE source_file_id=%s",
                            (result["source_file_id"],)).fetchone()[0] == 0
        task = conn.execute("""SELECT status FROM task_runs WHERE id=(
                               SELECT task_id FROM parsing_runs WHERE source_file_id=%s
                               ORDER BY created_at DESC LIMIT 1)""",
                            (result["source_file_id"],)).fetchone()
        assert task[0] == "failed"
    finally:
        conn.close()


def test_unparsed_source_file_is_not_orphan(env, storage, tmp_path):
    """D1：入库但尚未解析的 source_file，其 blob 不得被识别为孤儿。"""
    from dbtest import open_guarded
    from unsheltered.inbox import find_orphan_blobs
    from unsheltered.storage import sha256_file

    payload = tmp_path / "unparsed.pdf"
    payload.write_bytes(open(P1, "rb").read() + b"\n%unparsed")
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        spec = ingest_svc.SourceSpec(kind="report", title="未解析资料", year=2024)
        result = ingest_svc.ingest(conn, storage, str(payload), spec, actor="test")
        from unsheltered.inbox import _discard_orphan_blob
        orphans = find_orphan_blobs(conn, storage)
        assert result["storage_path"] not in orphans
        digest = sha256_file(str(payload))[0]
        assert digest not in {os.path.basename(p) for p in orphans}
        # 清理逻辑也不得删除"已入库但未解析"的 blob
        _discard_orphan_blob(conn, digest, result["storage_path"], True)
        assert os.path.exists(result["storage_path"])
    finally:
        conn.close()


def test_blob_after_rollback_is_detected_and_cleanable(env, storage, parsed, tmp_path):
    """D2：blob rename 成功但 DB 未提交 → 可被巡检识别并安全清理。"""
    from dbtest import open_guarded
    from unsheltered.inbox import _discard_orphan_blob, find_orphan_blobs
    from unsheltered.storage import sha256_file

    payload = tmp_path / "rollback.pdf"
    payload.write_bytes(open(P1, "rb").read() + b"\n%rollback")
    digest, _size = sha256_file(str(payload))
    source_id = parsed["ingest"]["source_id"]

    writer = open_guarded(env["settings"], env["pgdata"], autocommit=False)
    try:
        info = ingest_svc.attach_file(writer, source_id, str(payload), storage, actor="test")
        writer.rollback()  # 模拟 DB 提交失败：blob 已 rename，但行未提交
    finally:
        writer.close()

    checker = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        blob = info["storage_path"]
        assert os.path.exists(blob)
        assert blob in find_orphan_blobs(checker, storage)
        _discard_orphan_blob(checker, digest, blob, True)
        assert not os.path.exists(blob)
        assert blob not in find_orphan_blobs(checker, storage)
    finally:
        checker.close()


def test_concurrent_same_sha_ingest(env, storage, parsed, tmp_path):
    """D2：并发同 SHA ingest 不得重复/覆盖/报错，最终只有一行。"""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from dbtest import open_guarded

    payload = tmp_path / "concurrent.pdf"
    payload.write_bytes(open(P1, "rb").read() + b"\n%concurrent")
    source_id = parsed["ingest"]["source_id"]
    barrier = threading.Barrier(2)

    def worker():
        conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
        try:
            barrier.wait(timeout=10)
            info = ingest_svc.attach_file(conn, source_id, str(payload), storage, actor="test")
            return info["source_file_id"]
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = [f.result() for f in [pool.submit(worker) for _ in range(2)]]
    assert ids[0] == ids[1]
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        from unsheltered.storage import sha256_file
        digest = sha256_file(str(payload))[0]
        assert conn.execute("SELECT count(*) FROM source_files WHERE sha256=%s",
                            (digest,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM source_files WHERE id=%s",
                            (ids[0],)).fetchone()[0] == 1
    finally:
        conn.close()


def test_legacy_document_blob_not_orphan(env, storage):
    """D1 兼容：020 之前用 inbox 登记的 document（无 source_file_id）不算孤儿。"""
    from dbtest import open_guarded
    from unsheltered.inbox import find_orphan_blobs

    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        source_id = conn.execute("""INSERT INTO sources (kind,title,year,page_count)
                                    VALUES ('book','legacy 资料',2024,10) RETURNING id""").fetchone()[0]
        digest = "c" * 64
        conn.execute("""INSERT INTO documents
            (source_id, version, is_current, kind, parser, file_sha256, page_count, status)
            VALUES (%s,1,false,'pdf','manual',%s,10,'pending')""", (source_id, digest))
        blob = os.path.join(storage, digest[:2], digest)
        os.makedirs(os.path.dirname(blob), exist_ok=True)
        with open(blob, "wb") as fh:
            fh.write(b"legacy")
        assert blob not in find_orphan_blobs(conn, storage)
    finally:
        conn.close()


def test_verify_hit_rejects_invalid_ranges(env, parsed):
    """B1/B2：负数、越界、空/反向区间、非法类型都必须拒绝。"""
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        hit = search_svc.search_chunks(conn, "情境教学", limit=1)[0]
        assert brief_svc.verify_hit(conn, hit) is True
        bad_ranges = [
            [[-1, 5]], [[5, 5]], [[6, 5]], [[0, 10 ** 9]],
            [[0.0, 5]], [[True, 5]], [[0, "5"]], [[0]], [[None, 1]],
            [0, 5], "not-a-list", [],
        ]
        for ranges in bad_ranges:
            broken = dict(hit, ranges=ranges)
            assert brief_svc.verify_hit(conn, broken) is False, ranges
        assert brief_svc.verify_hit(conn, dict(hit, quote="伪造")) is False
        assert brief_svc.verify_hit(conn, dict(hit, page_start="1")) is False
    finally:
        conn.close()


def test_manifest_tamper_rejects_brief(env, parsed):
    """C1：规范化证据文件被篡改后，Brief 必须拒绝生成。"""
    from dbtest import open_guarded
    path = os.path.join(parse_svc.ARTIFACTS, parsed["parse"]["parsing_run_id"],
                        "normalized", "normalized.json")
    original = open(path, "rb").read()
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        run_id = parsed["parse"]["parsing_run_id"]
        try:
            with open(path, "wb") as fh:
                fh.write(original + b"\n")
            with pytest.raises(brief_svc.BriefError) as exc:
                brief_svc._normalized_pages(conn, run_id)
            assert "manifest 哈希不匹配" in str(exc.value)
        finally:
            with open(path, "wb") as fh:
                fh.write(original)
        assert brief_svc._normalized_pages(conn, run_id)
    finally:
        conn.close()


def test_blob_tamper_blocks_parse(env, storage, tmp_path, monkeypatch):
    """C2：Blob 被篡改后，解析入口必须拒绝使用（不是仅函数存在）。"""
    from dbtest import open_guarded
    payload = tmp_path / "tamper.pdf"
    payload.write_bytes(open(P1, "rb").read() + b"\n%tamper")
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        spec = ingest_svc.SourceSpec(kind="report", title="Blob 篡改测试", year=2024)
        info = ingest_svc.ingest(conn, storage, str(payload), spec, actor="test")
        blob = info["storage_path"]
        os.chmod(blob, 0o644)
        with open(blob, "wb") as fh:
            fh.write(b"tampered")
        with pytest.raises(parse_svc.ParseError) as exc:
            parse_svc.parse_document(conn, info["source_file_id"], actor="test")
        assert "Blob 完整性校验失败" in str(exc.value)
        assert conn.execute("SELECT count(*) FROM documents WHERE source_file_id=%s",
                            (info["source_file_id"],)).fetchone()[0] == 0
        run = conn.execute("""SELECT status, error_class, error_message_redacted
                              FROM parsing_runs WHERE source_file_id=%s
                              ORDER BY created_at DESC LIMIT 1""",
                           (info["source_file_id"],)).fetchone()
        assert run[0] == "failed" and run[1] == "ParseFailed"
        assert "Blob 完整性" in (run[2] or "")
        report = blob_audit.verify_all(conn, storage)
        assert report["ok"] is False
        assert any(m["source_file_id"] == info["source_file_id"] for m in report["mismatches"])
        # 巡检 CLI 实际可用且对篡改返回非 0
        from unsheltered import cli
        settings = env["settings"]
        monkeypatch.setenv("POSTGRES_SOCKET_DIR", settings.pg_socket_dir)
        monkeypatch.setenv("POSTGRES_PORT", str(settings.pg_port))
        monkeypatch.setenv("POSTGRES_DB", settings.pg_db)
        monkeypatch.setenv("POSTGRES_USER", settings.pg_user)
        monkeypatch.delenv("POSTGRES_HOST", raising=False)
        monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert cli.main(["verify-blobs", "--storage", storage]) == 1
        assert report["mismatches"][0]["expected_sha256"] in out.getvalue()
    finally:
        conn.close()


def test_retry_failed_task_same_key(env, tmp_path, monkeypatch):
    """A3：同 key 失败重试；首次失败不产生 document，重试成功后可追溯。"""
    from dbtest import open_guarded
    payload = tmp_path / "retry.pdf"
    payload.write_bytes(open(P1, "rb").read() + b"\n%retry")
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        spec = ingest_svc.SourceSpec(kind="report", title="失败重试测试", year=2024)
        info = ingest_svc.ingest(conn, str(tmp_path / "retry-blobs"), str(payload), spec, actor="test")
        original = parse_svc._run
        calls = {"n": 0}

        def flaky(cmd, cwd):
            calls["n"] += 1
            if calls["n"] == 1:
                raise parse_svc.ParseError("injected first failure")
            return original(cmd, cwd)

        monkeypatch.setattr(parse_svc, "_run", flaky)
        with pytest.raises(parse_svc.ParseError):
            parse_svc.parse_document(conn, info["source_file_id"], actor="test")
        assert conn.execute("SELECT count(*) FROM documents WHERE source_file_id=%s",
                            (info["source_file_id"],)).fetchone()[0] == 0
        first_task = conn.execute("""SELECT id, status, attempts FROM task_runs
                                     WHERE id=(SELECT task_id FROM parsing_runs
                                               WHERE source_file_id=%s ORDER BY created_at DESC LIMIT 1)""",
                                  (info["source_file_id"],)).fetchone()
        assert first_task[1] == "failed" and first_task[2] == 0
        first_run = conn.execute("""SELECT status FROM parsing_runs WHERE source_file_id=%s
                                    ORDER BY created_at DESC LIMIT 1""",
                                 (info["source_file_id"],)).fetchone()[0]
        assert first_run == "failed"

        second = parse_svc.parse_document(conn, info["source_file_id"], actor="test")
        assert second["chunk_count"] > 0
        task = conn.execute("""SELECT status, attempts FROM task_runs WHERE id=%s""",
                            (first_task[0],)).fetchone()
        assert task[0] == "succeeded" and task[1] == 1
        doc = conn.execute("""SELECT d.id, d.parsing_run_id, r.status
                              FROM documents d JOIN parsing_runs r ON r.id=d.parsing_run_id
                              WHERE d.source_file_id=%s""", (info["source_file_id"],)).fetchone()
        assert doc is not None and doc[2] == "succeeded"
        assert doc[0] == UUID(second["document_id"])
    finally:
        conn.close()


def test_tmp_write_failure_cleanup(env, storage, tmp_path, monkeypatch):
    """A1：fsync 失败 → 临时文件清理、无最终 Blob、无 DB 行。"""
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        source_id = ingest_svc.register_source(
            conn, ingest_svc.SourceSpec(kind="report", title="tmp 失败测试", year=2024), actor="test")
        payload = tmp_path / "tmpfail.pdf"
        payload.write_bytes(b"tmp-failure")

        def boom(_fd):
            raise OSError("injected fsync failure")

        monkeypatch.setattr(storage_svc.os, "fsync", boom)
        with pytest.raises(storage_svc.StorageError):
            ingest_svc.attach_file(conn, source_id, str(payload), storage, actor="test")
        monkeypatch.undo()
        assert conn.execute("SELECT count(*) FROM source_files WHERE source_id=%s",
                            (source_id,)).fetchone()[0] == 0
        leftovers = [n for _r, _d, fs in os.walk(storage) for n in fs if n.startswith(".tmp-")]
        assert leftovers == []
    finally:
        conn.close()


def test_rename_failure_cleanup(env, storage, tmp_path, monkeypatch):
    """A1：rename 失败 → 临时文件清理、无最终 Blob、无 DB 行。"""
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        source_id = ingest_svc.register_source(
            conn, ingest_svc.SourceSpec(kind="report", title="rename 失败测试", year=2024), actor="test")
        payload = tmp_path / "renamefail.pdf"
        payload.write_bytes(b"rename-failure")

        def boom(_src, _dst):
            raise OSError("injected rename failure")

        monkeypatch.setattr(storage_svc.os, "replace", boom)
        with pytest.raises(storage_svc.StorageError):
            ingest_svc.attach_file(conn, source_id, str(payload), storage, actor="test")
        monkeypatch.undo()
        assert conn.execute("SELECT count(*) FROM source_files WHERE source_id=%s",
                            (source_id,)).fetchone()[0] == 0
        leftovers = [n for _r, _d, fs in os.walk(storage) for n in fs if n.startswith(".tmp-")]
        assert leftovers == []
        import hashlib
        digest = hashlib.sha256(payload.read_bytes()).hexdigest()
        assert not os.path.exists(os.path.join(storage, digest[:2], digest))
    finally:
        conn.close()


def test_cli_end_to_end(env, tmp_path, monkeypatch):
    """CLI 子命令接入冒烟：ingest → parse → search → brief。"""
    from unsheltered import cli

    settings = env["settings"]
    monkeypatch.setenv("POSTGRES_SOCKET_DIR", settings.pg_socket_dir)
    monkeypatch.setenv("POSTGRES_PORT", str(settings.pg_port))
    monkeypatch.setenv("POSTGRES_DB", settings.pg_db)
    monkeypatch.setenv("POSTGRES_USER", settings.pg_user)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    import io, contextlib
    # 用 P1 的副本（内容不同 → 不同 sha），避免与既有 source 的文件身份冲突
    cli_pdf = tmp_path / "cli-smoke.pdf"
    cli_pdf.write_bytes(open(P1, "rb").read() + b"\n%cli-smoke")
    out = io.StringIO()
    storage = str(tmp_path / "cli-blobs")
    with contextlib.redirect_stdout(out):
        assert cli.main(["ingest", str(cli_pdf), "--kind", "paper", "--title", "CLI 冒烟资料",
                         "--doi", "10.9999/cli", "--storage", storage]) == 0
    info = json.loads(out.getvalue().strip().splitlines()[-1])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["parse", "--source-file", info["source_file_id"]]) == 0
    parsed = json.loads(out.getvalue().strip().splitlines()[-1])
    assert parsed["chunk_count"] > 0
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["search", "--query", "情境教学", "--limit", "3"]) == 0
    hits = json.loads(out.getvalue())
    assert hits
    brief_path = tmp_path / "brief.md"
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(["brief", "--query", "情境教学", "--out", str(brief_path)]) == 0
    assert "Evidence Brief" in brief_path.read_text(encoding="utf-8")


def test_brief_ok(env, parsed):
    from dbtest import open_guarded
    conn = open_guarded(env["settings"], env["pgdata"], autocommit=True)
    try:
        result = brief_svc.build_brief(conn, "情境教学", limit=8)
        assert result["verified_count"] == 3
        assert all(c["verified"] for c in result["citations"])
        text = brief_svc.render_markdown(result)
        assert "# Evidence Brief" in text and "情境教学" in text
    finally:
        conn.close()
