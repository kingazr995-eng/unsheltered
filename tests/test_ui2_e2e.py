"""UI-2: isolated end-to-end web workflow + backup/restore drill.

No persistent database, no real model API, no external upload.
"""
from __future__ import annotations

import dataclasses
import http.client
import json
import os
import secrets
import threading
import urllib.parse
import uuid
from http.server import ThreadingHTTPServer

import pytest

from unsheltered import migrations
from unsheltered.services import backup as backup_svc
from unsheltered.services import parse as parse_svc
from unsheltered import web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")
PG_BIN = os.path.join(ROOT, ".venv", "lib", "python3.9", "site-packages",
                      "pgserver", "pginstall", "bin")


class Client:
    def __init__(self, port):
        self.port = port
        self.token = None

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = dict(headers or {})
        if host:
            h["Host"] = host
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        data = resp.read()
        out = {"status": resp.status, "location": resp.getheader("Location"),
               "body": data, "headers": dict(resp.getheaders())}
        conn.close()
        return out

    def get(self, path):
        return self.request("GET", path)

    def post_form(self, path, data, token=True):
        if token and self.token:
            data = dict(data, csrf_token=self.token)
        body = urllib.parse.urlencode(data).encode()
        return self.request("POST", path, body,
                            {"Content-Type": "application/x-www-form-urlencoded"})

    def upload(self, path, file_path, title):
        boundary = "----ui2" + uuid.uuid4().hex
        parts = []
        for name, value in (("title", title), ("kind", "report"), ("language", "zh"),
                            ("parse", "1"), ("csrf_token", self.token or "")):
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" %
                          (boundary, name, value)).encode())
        with open(file_path, "rb") as fh:
            payload = fh.read()
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                      "Content-Type: application/pdf\r\n\r\n" % (boundary, os.path.basename(file_path))).encode())
        parts.append(payload); parts.append(b"\r\n")
        parts.append(("--%s--\r\n" % boundary).encode())
        body = b"".join(parts)
        return self.request("POST", path, body,
                            {"Content-Type": "multipart/form-data; boundary=%s" % boundary})


@pytest.fixture(scope="module")
def e2e(pg_env, tmp_path_factory):
    from dbtest import open_guarded
    db = "ui2_e2e_" + uuid.uuid4().hex[:8]
    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute('CREATE DATABASE "%s"' % db)
    admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    applied = migrations.apply_all(settings, verbose=False)
    assert applied
    root = tmp_path_factory.mktemp("ui2-e2e")
    projects = str(root / "projects"); storage = str(root / "storage"); artifacts = str(root / "artifacts")
    for p in (projects, storage, artifacts):
        os.makedirs(p, exist_ok=True)
    old = (web.PROJECTS_ROOT, web.STORAGE_ROOT, web.load_settings, web.CSRF_TOKEN, web.ALLOWED_HOSTS)
    web.PROJECTS_ROOT, web.STORAGE_ROOT = projects, storage
    web.load_settings = lambda: settings
    web.CSRF_TOKEN = secrets.token_urlsafe(24)
    old_art = parse_svc.ARTIFACTS
    parse_svc.ARTIFACTS = artifacts
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    port = server.server_address[1]
    web.ALLOWED_HOSTS = {"127.0.0.1:%d" % port, "localhost:%d" % port}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"settings": settings, "projects": projects, "storage": storage,
               "artifacts": artifacts, "port": port, "db": db,
               "pgdata": pg_env["pgdata"], "pg_bin": PG_BIN}
    finally:
        server.shutdown(); server.server_close()
        parse_svc.ARTIFACTS = old_art
        web.PROJECTS_ROOT, web.STORAGE_ROOT, web.load_settings, web.CSRF_TOKEN, web.ALLOWED_HOSTS = old
        admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
        admin.execute('DROP DATABASE IF EXISTS "%s"' % db)
        admin.close()


def _db(env):
    import psycopg
    return psycopg.connect(env["settings"].dsn, autocommit=True)


def test_csrf_host_and_full_web_workflow(e2e):
    c = Client(e2e["port"])
    assert c.get("/api/health")["status"] == 200
    # CSRF token is required for state changes
    assert c.post_form("/projects", {"name": "bad", "research_question": "bad"}, token=False)["status"] == 403
    # Host allowlist rejects DNS-rebinding style Host
    assert c.get("/api/health",)["status"] == 200
    bad_host = c.request("GET", "/api/health", host="evil.example")
    assert bad_host["status"] == 421
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    bad_origin = c.request("POST", "/projects",
                           urllib.parse.urlencode({"name": "x", "research_question": "y",
                                                   "csrf_token": c.token}).encode(),
                           {"Content-Type": "application/x-www-form-urlencoded",
                            "Origin": "http://evil.example"})
    assert bad_origin["status"] == 403
    create = c.post_form("/projects", {"name": "UI2 E2E", "research_question": "测试完整研究流程？"})
    assert create["status"] == 303
    pid = create["location"].split("/p/")[1]
    up = c.upload("/p/%s/sources" % pid, PDF, "P1 测试资料")
    assert up["status"] == 303, up["body"].decode()
    conn = _db(e2e)
    try:
        doc = conn.execute("""SELECT d.id FROM documents d JOIN sources s ON s.id=d.source_id
                              WHERE s.title='P1 测试资料' ORDER BY d.created_at DESC LIMIT 1""").fetchone()
        assert doc
        chunk = conn.execute("SELECT id,body,locator FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1", (doc[0],)).fetchone()
        assert chunk and chunk[1]
        chunk2 = conn.execute("SELECT id,body,locator FROM chunks WHERE document_id=%s ORDER BY ordinal OFFSET 1 LIMIT 1", (doc[0],)).fetchone()
        assert chunk2 and chunk2[1]
        assert c.get("/p/%s/doc/%s?chunk=%s" % (pid, doc[0], chunk[0]))["status"] == 200
        assert chunk[1][:40] in c.get("/p/%s/doc/%s?chunk=%s" % (pid, doc[0], chunk[0]))["body"].decode()
        q1 = chunk[1][:80].strip(); q2 = chunk2[1][:80].strip()
        resp = c.post_form("/p/%s/manual" % pid, {"document_id": doc[0], "chunk_id": chunk[0],
                                                  "quote": q1, "statement": "E1", "claim_type": "author_claim",
                                                  "source_quality": "primary", "freshness": "period"})
        assert resp["status"] == 303, resp["body"].decode()
        before = conn.execute("SELECT count(*) FROM knowledge_units WHERE source_id=(SELECT source_id FROM documents WHERE id=%s)", (doc[0],)).fetchone()[0]
        # duplicate form submission does not create another unit
        resp = c.post_form("/p/%s/manual" % pid, {"document_id": doc[0], "chunk_id": chunk[0],
                                                  "quote": q1, "statement": "E1", "claim_type": "author_claim",
                                                  "source_quality": "primary", "freshness": "period"})
        assert resp["status"] == 303, resp["body"].decode()
        after = conn.execute("SELECT count(*) FROM knowledge_units WHERE source_id=(SELECT source_id FROM documents WHERE id=%s)", (doc[0],)).fetchone()[0]
        assert before == after
        assert c.post_form("/p/%s/manual" % pid, {"document_id": doc[0], "chunk_id": chunk[0],
                                                  "quote": "THIS IS NOT IN THE CHUNK", "statement": "bad",
                                                  "claim_type": "author_claim", "source_quality": "primary",
                                                  "freshness": "period"})["status"] == 400
        assert conn.execute("SELECT count(*) FROM knowledge_units WHERE source_id=(SELECT source_id FROM documents WHERE id=%s)", (doc[0],)).fetchone()[0] == after
        assert c.post_form("/p/%s/manual" % pid, {"document_id": doc[0], "chunk_id": chunk2[0],
                                                  "quote": q2, "statement": "E2", "claim_type": "author_claim",
                                                  "source_quality": "primary", "freshness": "period"})["status"] == 303
        ev = conn.execute("""SELECT e.id,u.code,e.quote,u.statement FROM knowledge_units u JOIN knowledge_evidence e
                             ON e.knowledge_unit_id=u.id WHERE u.source_id=(SELECT source_id FROM documents WHERE id=%s)
                             ORDER BY e.created_at,e.id""", (doc[0],)).fetchall()
        assert len(ev) == 2
        e1 = next(r[0] for r in ev if r[3] == "E1")
        e2 = next(r[0] for r in ev if r[3] == "E2")
        assert c.post_form("/p/%s/review" % pid, {"evidence_id": e1, "decision": "accepted", "reason": "ok"})["status"] == 303
        # repeat decision is idempotent (no second review row)
        assert c.post_form("/p/%s/review" % pid, {"evidence_id": e1, "decision": "accepted", "reason": "ok"})["status"] == 303
        assert conn.execute("SELECT count(*) FROM evidence_reviews WHERE evidence_id=%s AND reason='ok'", (e1,)).fetchone()[0] == 1
        assert c.post_form("/p/%s/review" % pid, {"evidence_id": e2, "decision": "needs_revision", "reason": "revise"})["status"] == 303
        assert c.post_form("/p/%s/report" % pid, {})["status"] == 303
        report1 = open(os.path.join(e2e["projects"], pid, "reports", "v1.md"), encoding="utf-8").read()
        accepted1 = report1.split("## 已接受证据")[1].split("## 待审核证据")[0]
        assert q1 in accepted1, (repr(q1), accepted1)
        assert q2 not in accepted1
        # revision -> new evidence
        assert c.post_form("/p/%s/revise" % pid, {"evidence_id": e2, "quote": q2, "reason": "revise"})["status"] == 303
        new_ev = conn.execute("""SELECT e.id FROM knowledge_evidence e WHERE e.supersedes_evidence_id=%s""", (e2,)).fetchone()[0]
        assert c.post_form("/p/%s/review" % pid, {"evidence_id": new_ev, "decision": "accepted", "reason": "accepted"})["status"] == 303
        assert c.post_form("/p/%s/conflicts" % pid, {"issue": "definition", "claim_a": "A", "claim_b": "B",
                                                     "type": "definition", "status": "unresolved", "note": "keep"})["status"] == 303
        analysis = c.get("/p/%s/analysis" % pid)
        assert analysis["status"] == 200
        assert b"A" in analysis["body"] and b"B" in analysis["body"]
        assert c.post_form("/p/%s/report" % pid, {})["status"] == 303
        report2 = open(os.path.join(e2e["projects"], pid, "reports", "v2.md"), encoding="utf-8").read()
        assert q1 in report2 and q2 in report2.split("## 已接受证据")[1].split("## 待审核证据")[0]
        assert "修订历史" in report2 and "未解决冲突" in report2
        assert c.get("/p/%s/report/compare?a=1&b=2" % pid)["status"] == 200
        dl = c.get("/p/%s/report/2/download" % pid)
        assert dl["status"] == 200 and dl["body"].decode() == report2
        # cross-project boundary
        c2 = c.post_form("/projects", {"name": "empty", "research_question": "empty"})
        pid2 = c2["location"].split("/p/")[1]
        assert c.post_form("/p/%s/review" % pid2, {"evidence_id": e1, "decision": "accepted", "reason": "foreign"})["status"] == 400
        assert conn.execute("SELECT count(*) FROM evidence_reviews WHERE evidence_id=%s AND reason='foreign'", (e1,)).fetchone()[0] == 0
        assert c.get("/p/%s" % pid2)["status"] == 200
        # AI fail closed
        before_cand = conn.execute("SELECT count(*) FROM extraction_candidates WHERE source_id=(SELECT source_id FROM documents WHERE id=%s)", (doc[0],)).fetchone()[0]
        assert c.post_form("/p/%s/extract" % pid, {"document_id": doc[0], "max_chunks": "1"})["status"] == 503
        after_cand = conn.execute("SELECT count(*) FROM extraction_candidates WHERE source_id=(SELECT source_id FROM documents WHERE id=%s)", (doc[0],)).fetchone()[0]
        assert before_cand == after_cand == 0
        # duplicate import: same file content cannot be attached to a second source.
        # The failed transaction must not leave an orphan Source row behind.
        before_sources = conn.execute("SELECT count(*) FROM sources").fetchone()[0]
        dup = c.upload("/p/%s/sources" % pid, PDF, "P1 重复导入")
        assert dup["status"] == 400
        after_sources = conn.execute("SELECT count(*) FROM sources").fetchone()[0]
        assert after_sources == before_sources
        # temp upload copy is removed, no stray files under the project uploads dir
        uploads = os.path.join(e2e["projects"], pid, "uploads")
        assert not os.path.isdir(uploads) or not os.listdir(uploads)
    finally:
        conn.close()


def test_backup_and_restore_drill(e2e):
    backup_dir = os.path.join(os.path.dirname(e2e["projects"]), "backup")
    result = backup_svc.create_backup(
        settings=e2e["settings"], out_dir=backup_dir,
        storage_root=e2e["storage"], projects_root=e2e["projects"],
        artifacts_root=e2e["artifacts"], pg_bin=e2e["pg_bin"])
    assert backup_svc.verify_backup(backup_dir)["ok"] is True
    target_db = "ui2_restore_" + uuid.uuid4().hex[:8]
    target_root = os.path.dirname(e2e["projects"]) + "-restore"
    tproj = os.path.join(target_root, "projects"); tstore = os.path.join(target_root, "storage"); tart = os.path.join(target_root, "artifacts")
    try:
        backup_svc.restore_backup(settings=e2e["settings"], backup_dir=backup_dir,
                                  target_db=target_db, target_storage=tstore,
                                  target_projects=tproj, target_artifacts=tart,
                                  pg_bin=e2e["pg_bin"])
        report = backup_svc.verify_restore(settings=e2e["settings"], target_db=target_db,
                                           target_storage=tstore, target_projects=tproj,
                                           target_artifacts=tart)
        assert report["ok"] is True
        assert report["projects"]
        assert any(x["check"] == "evidence" and x["value"] >= 2 for x in report["counts"])
        assert os.path.isfile(os.path.join(tproj, report["projects"][0], "reports", "v2.md"))
    finally:
        import psycopg
        admin_settings = dataclasses.replace(e2e["settings"], pg_db="postgres")
        admin = psycopg.connect(admin_settings.dsn, autocommit=True)
        try:
            admin.execute('DROP DATABASE IF EXISTS "%s"' % target_db)
        finally:
            admin.close()


def test_backup_includes_ai_audit_directory(e2e):
    import tarfile
    backup_dir = os.path.join(os.path.dirname(e2e["projects"]), "backup-audit")
    audit_root = os.path.join(os.path.dirname(e2e["projects"]), "audit-src")
    os.makedirs(audit_root, exist_ok=True)
    with open(os.path.join(audit_root, "req-1.json"), "w", encoding="utf-8") as fh:
        fh.write('{"request_id":"req-1","status":"completed","raw_response":"ok"}')
    result = backup_svc.create_backup(
        settings=e2e["settings"], out_dir=backup_dir,
        storage_root=e2e["storage"], projects_root=e2e["projects"],
        artifacts_root=e2e["artifacts"], pg_bin=e2e["pg_bin"],
        audit_root=audit_root)
    assert result["manifest"]["roots"]["audit"] == os.path.abspath(audit_root)
    with tarfile.open(os.path.join(backup_dir, backup_svc.FILES_TAR), "r:gz") as tar:
        assert any(m.name.startswith("audit/") for m in tar.getmembers())
    target_db = "ui2_audit_restore_" + uuid.uuid4().hex[:8]
    target_root = os.path.dirname(e2e["projects"]) + "-audit-restore"
    tproj = os.path.join(target_root, "projects")
    tstore = os.path.join(target_root, "storage")
    tart = os.path.join(target_root, "artifacts")
    taud = os.path.join(target_root, "audit")
    try:
        backup_svc.restore_backup(
            settings=e2e["settings"], backup_dir=backup_dir,
            target_db=target_db, target_storage=tstore,
            target_projects=tproj, target_artifacts=tart,
            target_audit=taud, pg_bin=e2e["pg_bin"])
        assert os.path.isfile(os.path.join(taud, "req-1.json"))
    finally:
        import psycopg
        admin_settings = dataclasses.replace(e2e["settings"], pg_db="postgres")
        admin = psycopg.connect(admin_settings.dsn, autocommit=True)
        try:
            admin.execute('DROP DATABASE IF EXISTS "%s"' % target_db)
        finally:
            admin.close()


def test_web_real_gateway_construction_path(e2e, monkeypatch, tmp_path):
    from unsheltered.runtime_lock import release_runtime_lock
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    create = c.post_form("/projects", {"name": "Web real construct",
                                       "research_question": "Web 真实构造路径？"})
    pid = create["location"].split("/p/")[1]
    title = "Web construct PDF " + uuid.uuid4().hex[:8]
    unique_pdf = tmp_path / "web-construct.pdf"
    unique_pdf.write_bytes(open(PDF, "rb").read() + b"\n% " + uuid.uuid4().hex.encode())
    up = c.upload("/p/%s/sources" % pid, str(unique_pdf), title)
    assert up["status"] == 303
    conn = _db(e2e)
    try:
        doc = conn.execute("""SELECT d.id FROM documents d JOIN sources s ON s.id=d.source_id
                              WHERE s.title=%s ORDER BY d.created_at DESC LIMIT 1""", (title,)).fetchone()[0]
    finally:
        conn.close()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-key-for-web-construct")
    monkeypatch.setenv("UNSHELTERED_AI_AUDIT_DIR", str(tmp_path / "audit-web"))
    monkeypatch.setenv("UNSHELTERED_AI_RUNTIME_LOCK", str(tmp_path / "web.lock"))
    try:
        resp = c.post_form("/p/%s/extract" % pid, {"document_id": doc, "max_chunks": "1"})
        # 构造成功；真实 Transport 在测试模式被阻断，不得是配置 AttributeError 的 500。
        assert resp["status"] == 303, resp["body"].decode()[:500]
    finally:
        release_runtime_lock()


def test_full_product_global_navigation(e2e, tmp_path):
    c = Client(e2e["port"])
    paths = ["/", "/inbox", "/sources", "/documents", "/reader", "/evidence",
             "/search", "/knowledge", "/research", "/findings", "/conflicts", "/reports",
             "/tasks", "/ai", "/tools", "/settings", "/monitoring", "/design"]
    for path in paths:
        r = c.get(path)
        assert r["status"] == 200, (path, r["status"], r["body"][:300])
        assert b"UNSHELTERED" in r["body"]
    # Project module aliases
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    p = c.post_form("/projects", {"name": "Full product nav",
                                  "research_question": "导航是否完整？"})
    pid = p["location"].split("/p/")[1]
    for suffix in ("knowledge", "tasks", "ai", "findings", "research", "documents",
                    "conflicts", "feeds", "embeddings", "retrieval"):
        r = c.get("/p/%s/%s" % (pid, suffix))
        assert r["status"] == 200, (suffix, r["status"], r["body"][:200])
    assert c.get("/search?q=UNSHELTERED")["status"] == 200
    assert c.get("/api/diagnostics")["status"] == 200
    graph = c.get("/p/%s/graph" % pid)
    assert graph["status"] == 200
    assert b"<svg" in graph["body"] and "Project graph".encode() in graph["body"]
    # A1: project must have a formally bound source before a Finding can be created.
    unique_pdf = tmp_path / "a1-ui.pdf"
    unique_pdf.write_bytes(open(PDF, "rb").read() + b"\n% " + uuid.uuid4().hex.encode())
    uploaded = c.upload("/p/%s/sources" % pid, str(unique_pdf), "A1 UI source")
    if uploaded["status"] != 303:
        import re as _re
        text = uploaded["body"].decode("utf-8", "replace")
        idx = text.find("Parse failed")
        raise AssertionError("upload status=%s detail=%s" % (uploaded["status"], text[idx:idx+800] if idx >= 0 else text[-800:]))
    # Findings is a real business object; creation is pending, never auto-confirmed.
    created = c.post_form("/findings", {"research_id": "RES-UI-FIND",
                                       "project_id": pid,
                                       "finding_type": "evidence_lead",
                                       "statement": "UI 创建的待审 finding"})
    assert created["status"] == 303, created["body"][:300]
    fpath = created["location"]
    detail = c.get(fpath)
    assert detail["status"] == 200
    assert b"pending_review" in detail["body"]


def test_reader_serves_original_pdf(e2e, tmp_path):
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    create = c.post_form("/projects", {"name": "PDF reader test",
                                       "research_question": "PDF 是否可读？"})
    pid = create["location"].split("/p/")[1]
    title = "PDF reader " + uuid.uuid4().hex[:8]
    unique_pdf = tmp_path / "reader.pdf"
    unique_pdf.write_bytes(open(PDF, "rb").read() + b"\\n% " + uuid.uuid4().hex.encode())
    assert c.upload("/p/%s/sources" % pid, str(unique_pdf), title)["status"] == 303
    conn = _db(e2e)
    try:
        sfid = conn.execute("""SELECT f.id FROM source_files f JOIN sources s ON s.id=f.source_id
                               WHERE s.title=%s LIMIT 1""", (title,)).fetchone()[0]
    finally:
        conn.close()
    r = c.get("/p/%s/file/%s" % (pid, sfid))
    assert r["status"] == 200
    assert r["body"].startswith(b"%PDF")
    conn = _db(e2e)
    try:
        doc_id = conn.execute("""SELECT d.id FROM documents d JOIN source_files f ON f.id=d.source_file_id
                                 WHERE f.id=%s AND d.is_current ORDER BY d.created_at DESC LIMIT 1""",
                              (sfid,)).fetchone()[0]
    finally:
        conn.close()
    reader = c.get("/p/%s/doc/%s" % (pid, doc_id))
    assert reader["status"] == 200
    body = reader["body"]
    assert b"reader3" in body and b"pdf.min.mjs" in body
    assert b"pdf.worker.min.mjs" in body and b"Create Evidence" in body
    assert b"isEvalSupported:false" in body
    assert b"chunkDetail.innerHTML" not in body
    assert b"ambiguous-current" in body and "超过 200 字".encode() in body
    assert c.get("/static/pdfjs/pdf.min.mjs")["status"] == 200
    assert c.get("/static/pdfjs/LICENSE")["headers"].get("Content-Type", "").startswith("text/plain")
    listing = c.get("/reader")
    assert listing["status"] == 200 and b"Open reader" in listing["body"]


def test_formal_report_ui_generates_traceable_version(e2e, tmp_path):
    """Findings → 正式 ReportVersion：段落必须带 finding/evidence/locator。"""
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    create = c.post_form("/projects", {"name": "Formal report UI",
                                       "research_question": "正式报告能否回溯到证据？"})
    pid = create["location"].split("/p/")[1]
    # 同一模块的 e2e 已登记过 P1.pdf；追加一条注释改变内容哈希，保持 PDF 仍可解析。
    variant = tmp_path / "formal.pdf"
    variant.write_bytes(open(PDF, "rb").read() + b"\n% formal-report-variant\n")
    up = c.upload("/p/%s/sources" % pid, str(variant), "Formal 报告资料")
    assert up["status"] == 303, up["body"].decode()
    conn = _db(e2e)
    try:
        doc = conn.execute("""SELECT d.id,d.source_id FROM documents d
                              JOIN sources s ON s.id=d.source_id
                              WHERE s.title='Formal 报告资料' ORDER BY d.created_at DESC LIMIT 1""").fetchone()
        chunk = conn.execute("""SELECT id,body,locator FROM chunks WHERE document_id=%s
                                ORDER BY ordinal LIMIT 1""", (doc[0],)).fetchone()
        quote = chunk[1][:80].strip()
        assert c.post_form("/p/%s/manual" % pid, {
            "document_id": doc[0], "chunk_id": chunk[0], "quote": quote,
            "statement": "正式报告测试事实", "claim_type": "author_claim",
            "source_quality": "primary", "freshness": "period"})["status"] == 303
        ev = conn.execute("""SELECT e.id FROM knowledge_evidence e
                             JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                             WHERE e.chunk_id=%s ORDER BY e.created_at DESC LIMIT 1""",
                          (chunk[0],)).fetchone()[0]
        assert c.post_form("/p/%s/review" % pid, {
            "evidence_id": ev, "decision": "accepted", "reason": "checked"})["status"] == 303
        assert c.post_form("/findings", {
            "research_id": pid, "project_id": pid, "statement": "正式报告测试事实",
            "finding_type": "evidence_lead", "evidence_id": ev})["status"] == 303
        fid = conn.execute("""SELECT id FROM research_findings WHERE project_id=%s
                              ORDER BY created_at DESC LIMIT 1""", (pid,)).fetchone()[0]
        assert c.post_form("/findings/%s/confirm" % fid, {
            "reviewer": "e2e", "human_note": "checked"})["status"] == 303
        gen = c.post_form("/p/%s/reports/generate" % pid,
                          {"title": "正式研究报告"})
        assert gen["status"] == 303, gen["body"].decode()
        version_url = gen["location"]
        again = c.post_form("/p/%s/reports/%s/generate" % (pid, version_url.split("/reports/")[1].split("/")[0]),
                            {"change_summary": "generated from confirmed findings"})
        assert again["status"] == 303 and again["location"] == version_url
        page = c.get(version_url)
        assert page["status"] == 200
        html = page["body"].decode()
        assert "finding_id=%s" % fid in html
        assert "evidence_id=%s" % ev in html
        assert "locator=" in html
        # immutable version structure + report references
        rid = version_url.split("/reports/")[1].split("/")[0]
        vid = version_url.rsplit("/", 1)[1]
        assert conn.execute("SELECT count(*) FROM report_paragraphs p JOIN report_sections s "
                            "ON s.id=p.section_id WHERE s.report_version_id=%s "
                            "AND p.finding_id=%s AND p.evidence_id=%s",
                            (vid, fid, ev)).fetchone()[0] >= 1
        assert conn.execute("SELECT count(*) FROM report_findings WHERE report_version_id=%s",
                            (vid,)).fetchone()[0] == 1
        edit_page = c.get("/p/%s/reports/%s/version/%s/edit" % (pid, rid, vid))
        assert edit_page["status"] == 200
        edit_html = edit_page["body"].decode()
        import re as _re
        sec_id = _re.search(r"name='section_([^']+)'", edit_html).group(1)
        par_id = _re.search(r"name='body_([^']+)'", edit_html).group(1)
        saved = c.post_form("/p/%s/reports/%s/version/%s/edit" % (pid, rid, vid),
                            {"section_" + sec_id: "Edited section",
                             "body_" + par_id: "Edited paragraph body",
                             "change_summary": "edit from v1"})
        assert saved["status"] == 303, saved["body"][:500]
        new_version = saved["location"]
        edited = c.get(new_version)
        assert edited["status"] == 200 and b"Edited paragraph body" in edited["body"]
        assert conn.execute("SELECT count(*) FROM report_versions WHERE report_id=%s", (rid,)).fetchone()[0] == 2
        detail = c.get("/p/%s/reports/%s" % (pid, rid))
        assert detail["status"] == 200 and b"Generate from confirmed findings" in detail["body"]
    finally:
        conn.close()


def test_reparse_creates_new_version_and_reader_uses_current(e2e, tmp_path):
    """重复解析生成新 Document 版本后，Reader 必须打开当前版本而不是旧 JSON id。"""
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    create = c.post_form("/projects", {"name": "Reparse UI",
                                       "research_question": "重复解析后还能读原文吗？"})
    pid = create["location"].split("/p/")[1]
    variant = tmp_path / "reparse.pdf"
    variant.write_bytes(open(PDF, "rb").read() + b"\n% reparse-variant\n")
    assert c.upload("/p/%s/sources" % pid, str(variant), "Reparse 资料")["status"] == 303
    conn = _db(e2e)
    try:
        sf = conn.execute("""SELECT f.id FROM source_files f JOIN sources s ON s.id=f.source_id
                             WHERE s.title='Reparse 资料' LIMIT 1""").fetchone()[0]
        first = conn.execute("""SELECT id FROM documents WHERE source_file_id=%s
                                AND is_current=true""", (sf,)).fetchone()[0]
        assert c.get("/p/%s/doc/%s" % (pid, first))["status"] == 200
        page_before = c.get("/p/%s/doc/%s" % (pid, first))
        assert page_before["status"] == 200
        form = c.post_form("/p/%s/reparse" % pid, {
            "document_id": str(first), "source_file_id": str(sf), "parser": "pymupdf"})
        assert form["status"] == 303, form["body"].decode()
        current = conn.execute("""SELECT id FROM documents WHERE source_file_id=%s
                                  AND is_current=true""", (sf,)).fetchone()[0]
        assert form["location"].endswith(str(current))
        assert c.get("/p/%s/doc/%s" % (pid, current))["status"] == 200
        page = c.get("/p/%s/reader" % pid)
        assert page["status"] == 200 and str(current).encode() in page["body"]
        # 重解析后的新文档也必须能添加手工 Evidence（不能只看旧 JSON document id）
        chunk = conn.execute("""SELECT id,body,locator FROM chunks WHERE document_id=%s
                                ORDER BY ordinal LIMIT 1""", (current,)).fetchone()
        add = c.post_form("/p/%s/manual" % pid, {
            "document_id": current, "chunk_id": chunk[0],
            "quote": chunk[1][:60].strip(), "statement": "重解析后手工证据",
            "claim_type": "direct_quote", "source_quality": "primary",
            "freshness": "period"})
        assert add["status"] == 303, add["body"].decode()
        old = conn.execute("SELECT is_current FROM documents WHERE id=%s", (first,)).fetchone()[0]
        assert old is False
    finally:
        conn.close()


def test_finding_revise_ui_preserves_evidence_and_history(e2e):
    from test_b2_knowledge_brief import _seed
    from unsheltered.services.project_sources import bind_source
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    create = c.post_form("/projects", {"name": "Finding Revise UI",
                                       "research_question": "修订 finding"})
    pid = create["location"].split("/p/")[1]
    conn = _db(e2e)
    try:
        seed = _seed(conn)
        bind_source(conn, pid, str(seed["sid"]), actor="e2e")
        ev = conn.execute("""SELECT e.id FROM knowledge_evidence e
                             JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                             WHERE u.source_id=%s ORDER BY e.created_at LIMIT 1""",
                          (seed["sid"],)).fetchone()[0]
        mk = c.post_form("/findings", {"research_id": pid, "project_id": pid,
                                       "statement": "原始 Finding", "finding_type": "evidence_lead",
                                       "evidence_id": str(ev)})
        assert mk["status"] == 303, mk["body"].decode()
        fid = mk["location"].rsplit("/", 1)[1]
        rev = c.post_form("/findings/%s/revise" % fid, {
            "statement": "修订后的 Finding", "reviewer": "alice",
            "reason": "tighten wording"})
        assert rev["status"] == 303, rev["body"].decode()
        new_id = rev["location"].rsplit("/", 1)[1]
        assert new_id != fid
        n = conn.execute("""SELECT count(*) FROM finding_evidence WHERE finding_id=%s""",
                         (new_id,)).fetchone()[0]
        assert n >= 1
        assert str(conn.execute("SELECT supersedes_finding_id FROM research_findings WHERE id=%s",
                                (new_id,)).fetchone()[0]) == fid
        page_old = c.get("/findings/%s" % fid)
        assert page_old["status"] == 200 and b"Revise" in page_old["body"]
        revs = conn.execute("SELECT detail FROM finding_revisions WHERE finding_id=%s",
                            (new_id,)).fetchall()
        assert any("revise" in (r[0] or {}).get("action", "") for r in revs)
    finally:
        conn.close()


def test_rights_ui_requires_explicit_manual_update(e2e, tmp_path):
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    p = c.post_form("/projects", {"name": "Rights UI", "research_question": "权利是否明确？"})
    pid = p["location"].split("/p/")[1]
    pdf = tmp_path / "rights.pdf"
    pdf.write_bytes(open(PDF, "rb").read() + b"\n% " + uuid.uuid4().hex.encode())
    uploaded = c.upload("/p/%s/sources" % pid, str(pdf), "Rights source")
    assert uploaded["status"] == 303
    page = c.get("/p/%s/rights" % pid)
    assert page["status"] == 200
    body = page["body"].decode("utf-8")
    import re
    m = re.search(r"name='source_id' value='([^']+)'", body)
    assert m, body[:1000]
    sid = m.group(1)
    assert "unknown" in body
    saved = c.post_form("/p/%s/rights" % pid, {
        "source_id": sid, "rights_status": "processing_allowed",
        "external_ai_processing_allowed": "1", "external_publish_allowed": "",
        "basis": "test explicit authorization", "notes": "internal only"})
    assert saved["status"] == 303
    after = c.get("/p/%s/rights" % pid)["body"].decode("utf-8")
    assert "processing_allowed" in after and "test explicit authorization" in after


def test_ai_synthesis_ui_requires_paid_confirmation(e2e, tmp_path):
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    p = c.post_form("/projects", {"name": "AI UI guard", "research_question": "guard"})
    pid = p["location"].split("/p/")[1]
    page = c.get("/p/%s/ai" % pid)
    assert page["status"] == 200
    assert "Research synthesis".encode() in page["body"]
    refused = c.post_form("/p/%s/ai/synthesize" % pid, {
        "title": "should not call", "confirm_paid": ""})
    assert refused["status"] == 200
    assert "必须明确确认".encode() in refused["body"]


def test_ai_synthesis_server_idempotency_records_one_task(e2e, tmp_path):
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    p = c.post_form("/projects", {"name": "AI idem", "research_question": "idempotency"})
    pid = p["location"].split("/p/")[1]
    first = c.post_form("/p/%s/ai/synthesize" % pid, {
        "title": "same request", "confirm_paid": "1"})
    second = c.post_form("/p/%s/ai/synthesize" % pid, {
        "title": "same request", "confirm_paid": "1"})
    assert first["status"] == 200 and second["status"] == 200
    conn = _db(e2e)
    try:
        n = conn.execute("""SELECT count(*) FROM task_runs WHERE task_type='produce'
                            AND input->>'project_id'=%s""", (pid,)).fetchone()[0]
        assert n == 1
        task_id = conn.execute("""SELECT id FROM task_runs WHERE task_type='produce'
                                  AND input->>'project_id'=%s""", (pid,)).fetchone()[0]
    finally:
        conn.close()
    detail = c.get("/tasks/%s" % task_id)
    assert detail["status"] == 200 and b"Task detail" in detail["body"]


def test_queued_ai_task_is_claimed_once_and_fails_closed(e2e, tmp_path):
    from unsheltered import worker
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    p = c.post_form("/projects", {"name": "Worker queue", "research_question": "queue"})
    pid = p["location"].split("/p/")[1]
    first = c.post_form("/p/%s/ai/enqueue" % pid, {
        "title": "queued synthesis", "confirm_paid": "1"})
    assert first["status"] == 303
    task_id = first["location"].rsplit("/", 1)[1]
    conn = _db(e2e)
    try:
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()[0] == "queued"
        assert worker.run_once(conn) is True
        row = conn.execute("SELECT status,error_class FROM task_runs WHERE id=%s", (task_id,)).fetchone()
        assert row[0] == "failed" and row[1]
        n = conn.execute("SELECT count(*) FROM task_runs WHERE task_type='produce' AND input->>'project_id'=%s",
                          (pid,)).fetchone()[0]
        assert n == 1
    finally:
        conn.close()
    second = c.post_form("/p/%s/ai/enqueue" % pid, {
        "title": "queued synthesis", "confirm_paid": "1"})
    assert second["status"] == 303 and second["location"].endswith(task_id)


def test_search_type_filter_and_project_task_scope_and_cancel(e2e, tmp_path):
    c = Client(e2e["port"])
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    a = c.post_form("/projects", {"name": "Scope A", "research_question": "scope-a"})
    b = c.post_form("/projects", {"name": "Scope B", "research_question": "scope-b"})
    pa = a["location"].split("/p/")[1]; pb = b["location"].split("/p/")[1]
    s = c.get("/search?q=Scope%20A&type=project")
    assert s["status"] == 200 and pa.encode() in s["body"]
    assert c.get("/search?q=Scope%20A&type=not-a-type")["status"] == 200
    q = c.post_form("/p/%s/ai/enqueue" % pa, {"title": "cancel me", "confirm_paid": "1"})
    assert q["status"] == 303
    tid = q["location"].rsplit("/", 1)[1]
    other = c.get("/p/%s/tasks" % pb)
    assert other["status"] == 200 and tid.encode() not in other["body"]
    cancel = c.post_form("/tasks/%s/cancel" % tid, {})
    assert cancel["status"] == 303
    conn = _db(e2e)
    try:
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (tid,)).fetchone()[0] == "canceled"
    finally:
        conn.close()
    again = c.post_form("/tasks/%s/cancel" % tid, {})
    assert again["status"] == 400
