"""Actual Web authentication/authorization tests with local users + project ACL."""
from __future__ import annotations

import base64
import dataclasses
import http.client
import json
import os
import threading
import urllib.parse
import uuid
from http.server import ThreadingHTTPServer

import pytest

from unsheltered import migrations
from unsheltered import web
from unsheltered.services import auth


class Client:
    def __init__(self, port, username=None, password=None):
        self.port = port; self.username = username; self.password = password; self.token = None
    def _headers(self, extra=None):
        h = dict(extra or {})
        if self.username:
            h["Authorization"] = "Basic " + base64.b64encode(
                ("%s:%s" % (self.username, self.password)).encode()).decode()
        return h
    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request(method, path, body=body, headers=self._headers(headers))
        r = c.getresponse(); data = r.read(); out = {"status": r.status, "body": data,
                                                     "location": r.getheader("Location")}
        c.close(); return out
    def get(self, path): return self.request("GET", path)
    def post(self, path, data):
        data = dict(data, csrf_token=self.token or "")
        return self.request("POST", path, urllib.parse.urlencode(data).encode(),
                            {"Content-Type": "application/x-www-form-urlencoded"})


@pytest.fixture(scope="module")
def authweb(pg_env, tmp_path_factory):
    from dbtest import open_guarded
    db = "authweb_" + uuid.uuid4().hex[:8]
    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute('CREATE DATABASE "%s"' % db); admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    migrations.apply_all(settings, verbose=False)
    root = tmp_path_factory.mktemp("authweb")
    projects = str(root / "projects"); storage = str(root / "storage")
    os.makedirs(projects, exist_ok=True); os.makedirs(storage, exist_ok=True)
    auth_file = str(root / "users.json")
    old = (web.PROJECTS_ROOT, web.STORAGE_ROOT, web.load_settings, web.CSRF_TOKEN,
           web.ALLOWED_HOSTS, os.environ.get("UNSHELTERED_AUTH_FILE"))
    web.PROJECTS_ROOT, web.STORAGE_ROOT = projects, storage
    web.load_settings = lambda: settings
    web.CSRF_TOKEN = "authweb-token"
    os.environ["UNSHELTERED_AUTH_FILE"] = auth_file
    auth.create_user("admin", "adminpass123", "admin", path=auth_file)
    auth.create_user("alice", "alicepass123", "researcher", path=auth_file)
    auth.create_user("viewer", "viewerpass123", "viewer", path=auth_file)
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    port = server.server_address[1]
    web.ALLOWED_HOSTS = {"127.0.0.1:%d" % port, "localhost:%d" % port}
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield {"port": port, "settings": settings, "pgdata": pg_env["pgdata"],
               "auth_file": auth_file}
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)
        web.PROJECTS_ROOT, web.STORAGE_ROOT, web.load_settings, web.CSRF_TOKEN, web.ALLOWED_HOSTS = old[:5]
        if old[5] is None:
            os.environ.pop("UNSHELTERED_AUTH_FILE", None)
        else:
            os.environ["UNSHELTERED_AUTH_FILE"] = old[5]
        admin = __import__("psycopg").connect(
            dataclasses.replace(pg_env["settings"], pg_db="postgres").dsn, autocommit=True)
        try: admin.execute('DROP DATABASE IF EXISTS "%s"' % db)
        finally: admin.close()


def _project(c, name="Auth project"):
    c.token = json.loads(c.get("/api/csrf")["body"])["csrf_token"]
    r = c.post("/projects", {"name": name + " " + uuid.uuid4().hex[:4],
                             "research_question": "auth"})
    assert r["status"] == 303, r
    return r["location"].split("/p/")[1]


def test_unauthenticated_and_acl(authweb):
    admin = Client(authweb["port"], "admin", "adminpass123")
    alice = Client(authweb["port"], "alice", "alicepass123")
    viewer = Client(authweb["port"], "viewer", "viewerpass123")
    p1 = _project(admin, "P1")
    p2 = _project(admin, "P2")
    auth.grant_project("admin", p1, "alice", "researcher", path=authweb["auth_file"])
    auth.grant_project("admin", p1, "viewer", "viewer", path=authweb["auth_file"])
    anon = Client(authweb["port"])
    assert anon.get("/p/%s" % p1)["status"] == 401
    assert anon.get("/projects")["status"] == 401
    assert alice.get("/p/%s" % p1)["status"] == 200
    assert viewer.get("/p/%s" % p1)["status"] == 200
    assert alice.get("/p/%s" % p2)["status"] == 403
    # Global admin-only pages are forbidden to non-admin.
    assert alice.get("/sources")["status"] == 403
    assert alice.get("/tasks")["status"] == 403
    assert alice.get("/api/diagnostics")["status"] == 403
    assert admin.get("/sources")["status"] == 200
    assert admin.get("/api/diagnostics")["status"] == 200
    # Viewer cannot write; researcher can write within ACL.
    viewer.token = json.loads(viewer.get("/api/csrf")["body"])["csrf_token"]
    assert viewer.post("/p/%s/conflicts" % p1, {
        "issue": "x", "claim_a": "a", "claim_b": "b"} )["status"] == 403
    alice.token = json.loads(alice.get("/api/csrf")["body"])["csrf_token"]
    assert alice.post("/p/%s/conflicts" % p1, {
        "issue": "x", "claim_a": "a", "claim_b": "b"})["status"] in (303, 400)


def test_client_cannot_forge_identity(authweb):
    admin = Client(authweb["port"], "admin", "adminpass123")
    p = _project(admin, "forge")
    fake = Client(authweb["port"], "admin", "wrongpassword")
    assert fake.get("/p/%s" % p)["status"] == 401
    assert fake.get("/api/projects")["status"] == 401


def test_feed_embedding_retrieval_http_acl(authweb):
    admin = Client(authweb["port"], "admin", "adminpass123")
    alice = Client(authweb["port"], "alice", "alicepass123")
    viewer = Client(authweb["port"], "viewer", "viewerpass123")
    p = _project(admin, "R5 ACL")
    auth.grant_project("admin", p, "alice", "researcher", path=authweb["auth_file"])
    auth.grant_project("admin", p, "viewer", "viewer", path=authweb["auth_file"])
    anon = Client(authweb["port"])
    for suffix in ("feeds", "embeddings", "retrieval"):
        assert anon.get("/p/%s/%s" % (p, suffix))["status"] == 401
        assert alice.get("/p/%s/%s" % (p, suffix))["status"] == 200
        assert viewer.get("/p/%s/%s" % (p, suffix))["status"] == 200
    # Viewer cannot mutate feed / embedding index.
    viewer.token = json.loads(viewer.get("/api/csrf")["body"])["csrf_token"]
    assert viewer.post("/p/%s/feeds" % p, {"url": "file:///etc/passwd"})["status"] == 403
    assert viewer.post("/p/%s/embeddings/sync" % p, {})["status"] == 403
    # Researcher can add a feed (no fetch is performed here).
    alice.token = json.loads(alice.get("/api/csrf")["body"])["csrf_token"]
    # Invalid URL is rejected by the feed validator after passing project ACL.
    assert alice.post("/p/%s/feeds" % p, {"url": "file:///etc/passwd"})["status"] == 400
    assert alice.post("/p/%s/embeddings/sync" % p, {})["status"] == 303


def test_retrieval_candidate_accept_reject_http(authweb):
    from dbtest import open_guarded
    from test_b2_knowledge_brief import _seed
    from unsheltered.services.project_sources import bind_source
    from unsheltered.services.retrieval_candidates import create_retrieval_candidate
    admin = Client(authweb["port"], "admin", "adminpass123")
    alice = Client(authweb["port"], "alice", "alicepass123")
    p = _project(admin, "Candidate UI")
    auth.grant_project("admin", p, "alice", "researcher", path=authweb["auth_file"])
    conn = open_guarded(authweb["settings"], authweb["pgdata"], autocommit=True)
    try:
        seed = _seed(conn)
        bind_source(conn, p, str(seed["sid"]), actor="test")
        chunk = conn.execute("""SELECT c.id,c.body,d.id,d.source_id FROM chunks c
                               JOIN documents d ON d.id=c.document_id
                               WHERE c.document_id=%s LIMIT 1""", (seed["did"],)).fetchone()
        hit = {"chunk_id": str(chunk[0]), "source_id": str(chunk[3]),
               "document_id": str(chunk[2]), "source_title": "seed",
               "locator": "p.1", "distance": 0.1}
        c1 = create_retrieval_candidate(conn, project_id=p, query="accept", hit=hit, rank=1)
        c2 = create_retrieval_candidate(conn, project_id=p, query="reject", hit=hit, rank=2)
    finally:
        conn.close()
    alice.token = json.loads(alice.get("/api/csrf")["body"])["csrf_token"]
    accept = alice.post("/p/%s/retrieval/%s/accept" % (p, c1["candidate_key"]),
                        {"unit_code": "HTTP-CAND", "reason": "reviewed"})
    assert accept["status"] == 303, accept
    reject = alice.post("/p/%s/retrieval/%s/reject" % (p, c2["candidate_key"]),
                        {"reason": "not relevant"})
    assert reject["status"] == 303, reject
    page = alice.get("/p/%s/retrieval" % p)
    assert page["status"] == 200
    assert "已接受".encode() in page["body"] and "已拒绝".encode() in page["body"]
    conn = open_guarded(authweb["settings"], authweb["pgdata"], autocommit=True)
    try:
        reviewer = conn.execute("""SELECT reviewer FROM evidence_reviews er
                                   JOIN knowledge_evidence e ON e.id=er.evidence_id
                                   WHERE e.knowledge_unit_id=(SELECT id FROM knowledge_units
                                       WHERE code='HTTP-CAND') ORDER BY er.created_at DESC LIMIT 1""").fetchone()
        assert reviewer and reviewer[0] == "user:alice"
    finally:
        conn.close()


def _foreign_project_objects(authweb, project_id):
    """在 admin 的另一个项目里造 Finding/Report/RetrievalCandidate，用于跨项目写入测试。"""
    from dbtest import open_guarded
    from unsheltered.services.evidence_store import record_review
    from unsheltered.services.findings import create_finding
    from unsheltered.services.project_sources import bind_source
    from unsheltered.services.reports import create_report, create_version
    from unsheltered.services.retrieval_candidates import create_retrieval_candidate
    conn = open_guarded(authweb["settings"], authweb["pgdata"], autocommit=True)
    try:
        tag = uuid.uuid4().hex[:10]
        sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
                              VALUES ('report',%s,2025,'zh','public') RETURNING id""",
                           ("异项目来源 " + tag,)).fetchone()[0]
        sf = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                             VALUES (%s,%s,20,'text/plain','/tmp/foreign.txt') RETURNING id""",
                          (sid, hashlib_sha(tag))).fetchone()[0]
        did = conn.execute("""INSERT INTO documents
            (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
            VALUES (%s,%s,%s,1,true,'manual','manual',1,'parsed','zh') RETURNING id""",
            (sid, sf, hashlib_sha(tag))).fetchone()[0]
        body = "异项目证据：2024年某县粮食产量为1000吨。"
        chunk = conn.execute("""INSERT INTO chunks
            (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
            VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb) RETURNING id""",
            (did, body, len(body), json.dumps([[0, len(body)]]))).fetchone()[0]
        unit = conn.execute("""INSERT INTO knowledge_units
            (code,kind,statement,source_id,locator,quote,source_quality,freshness,evidence_status,provenance)
            VALUES (%s,'fact',%s,%s,'p.1',%s,'primary','period','single_source','human') RETURNING id""",
            ("XPROJ-" + tag, body, sid, body)).fetchone()[0]
        ev = conn.execute("""INSERT INTO knowledge_evidence (knowledge_unit_id,chunk_id,stance,locator,quote)
                             VALUES (%s,%s,'supports','p.1',%s) RETURNING id""",
                          (unit, chunk, body)).fetchone()[0]
        record_review(conn, str(ev), "accepted", "admin", "foreign seed")
        bind_source(conn, project_id, str(sid), actor="test")
        finding = create_finding(conn, research_id=project_id, project_id=project_id,
                                 statement="异项目 Finding：2024年某县粮食产量为1000吨。",
                                 finding_type="evidence_lead", evidence_ids=[str(ev)])
        report = create_report(conn, project_id=project_id, title="异项目报告 " + tag,
                               report_type="research", actor="test")
        version = create_version(conn, report["id"], sections=[{
            "title": "发现", "paragraphs": [{"body": body, "finding_id": finding["id"],
                                            "evidence_id": str(ev), "relation": "supports"}]}],
            actor="test", change_summary="foreign version")
        cand = create_retrieval_candidate(conn, project_id=project_id, query="异项目检索 " + tag,
                                          hit={"chunk_id": str(chunk), "source_id": str(sid),
                                               "document_id": str(did), "source_title": "x",
                                               "locator": "p.1", "distance": 0.1},
                                          rank=1)
        return {"source_id": str(sid), "evidence_id": str(ev), "finding_id": finding["id"],
                "report_id": report["id"], "version_id": version["id"],
                "candidate_key": cand["candidate_key"], "unit_code": "XPROJ-UNIT-" + tag}
    finally:
        conn.close()


def hashlib_sha(tag):
    import hashlib
    return hashlib.sha256(tag.encode()).hexdigest()


def test_cross_project_finding_report_candidate_writes_blocked(authweb):
    from dbtest import open_guarded
    admin = Client(authweb["port"], "admin", "adminpass123")
    alice = Client(authweb["port"], "alice", "alicepass123")
    p_mine = _project(admin, "Mine")
    p_other = _project(admin, "Other")
    auth.grant_project("admin", p_mine, "alice", "researcher", path=authweb["auth_file"])
    objects = _foreign_project_objects(authweb, p_other)
    alice.token = json.loads(alice.get("/api/csrf")["body"])["csrf_token"]

    conn = open_guarded(authweb["settings"], authweb["pgdata"], autocommit=True)
    try:
        # 1) 对别人的 Finding 确认/拒绝/挂证据：必须 403，状态不变。
        for action in ("confirm", "reject", "evidence"):
            r = alice.post("/findings/%s/%s" % (objects["finding_id"], action),
                           {"reviewer": "alice", "human_note": "x", "reason": "x",
                            "evidence_id": objects["evidence_id"], "relation": "supports"})
            assert r["status"] == 403, (action, r["status"], r["body"][:200])
        status = conn.execute("SELECT status FROM research_findings WHERE id=%s",
                              (objects["finding_id"],)).fetchone()[0]
        assert status == "pending_review"

        # 2) 用自己的项目路径操作别人的 ReportVersion：必须 403 且不新增版本。
        before = conn.execute("SELECT count(*) FROM report_versions WHERE report_id=%s",
                              (objects["report_id"],)).fetchone()[0]
        r = alice.post("/p/%s/reports/%s/versions" % (p_mine, objects["report_id"]),
                       {"section_title": "hijack", "body": "hijack", "change_summary": "x"})
        assert r["status"] == 403, (r["status"], r["body"][:200])
        after = conn.execute("SELECT count(*) FROM report_versions WHERE report_id=%s",
                             (objects["report_id"],)).fetchone()[0]
        assert after == before

        # 3) 读取别人的 ReportVersion：不能通过自己的项目路径拿到内容。
        r = alice.get("/p/%s/reports/%s/version/%s" % (
            p_mine, objects["report_id"], objects["version_id"]))
        assert r["status"] == 403

        # 4) 从别人的 Report 生成新版本：403，不新增版本。
        r = alice.post("/p/%s/reports/%s/generate" % (p_mine, objects["report_id"]), {})
        assert r["status"] == 403
        assert conn.execute("SELECT count(*) FROM report_versions WHERE report_id=%s",
                            (objects["report_id"],)).fetchone()[0] == before

        # 5) 把别人的检索候选提升进自己的项目：拒绝且不产生 Evidence。
        r = alice.post("/p/%s/retrieval/%s/accept" % (p_mine, objects["candidate_key"]),
                       {"unit_code": objects["unit_code"], "reason": "cross"})
        assert r["status"] in (400, 403), (r["status"], r["body"][:200])
        assert conn.execute("SELECT count(*) FROM knowledge_units WHERE code=%s",
                            (objects["unit_code"],)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM extraction_candidates c "
                            "JOIN retrieval_candidates r ON r.candidate_id=c.id "
                            "WHERE r.candidate_key=%s AND c.source_id=%s",
                            (objects["candidate_key"], objects["source_id"])).fetchone()[0] == 1

        # 6) 别人的候选不能出现在自己的项目页面。
        page = alice.get("/p/%s/retrieval" % p_mine)
        assert page["status"] == 200
        assert objects["candidate_key"].encode() not in page["body"]
    finally:
        conn.close()


def test_project_route_permission_matrix(authweb):
    """项目内所有主要页面：匿名 401、无权限 403、viewer 只读 200、researcher 200。"""
    admin = Client(authweb["port"], "admin", "adminpass123")
    alice = Client(authweb["port"], "alice", "alicepass123")
    viewer = Client(authweb["port"], "viewer", "viewerpass123")
    anon = Client(authweb["port"])
    p1 = _project(admin, "Matrix P1")
    p2 = _project(admin, "Matrix P2")
    auth.grant_project("admin", p1, "alice", "researcher", path=authweb["auth_file"])
    auth.grant_project("admin", p1, "viewer", "viewer", path=authweb["auth_file"])
    suffixes = ["", "sources", "documents", "reader", "review", "analysis",
                "findings", "reports", "feeds", "embeddings", "retrieval",
                "candidates", "operations", "knowledge", "tasks", "ai",
                "evidence-integrity"]
    for suffix in suffixes:
        path = "/p/%s" % p1 + (("/" + suffix) if suffix else "")
        assert anon.get(path)["status"] == 401, path
        assert alice.get(path)["status"] == 200, path
        assert viewer.get(path)["status"] == 200, path
        foreign = "/p/%s" % p2 + (("/" + suffix) if suffix else "")
        assert alice.get(foreign)["status"] == 403, foreign
    # viewer 不能通过任何项目写入口写入；researcher 至少通过 ACL（业务错误 400 可接受）。
    viewer.token = json.loads(viewer.get("/api/csrf")["body"])["csrf_token"]
    alice.token = json.loads(alice.get("/api/csrf")["body"])["csrf_token"]
    body = {"research_id": p1, "project_id": p1, "statement": "matrix",
            "finding_type": "evidence_lead"}
    assert viewer.post("/findings", body)["status"] == 403
    assert alice.post("/findings", body)["status"] in (303, 400)
    assert viewer.post("/p/%s/reports/generate" % p1, {})["status"] == 403
    assert viewer.post("/p/%s/conflicts" % p1, {
        "issue": "x", "claim_a": "a", "claim_b": "b"})["status"] == 403
    assert viewer.post("/p/%s/reparse" % p1, {})["status"] == 403
    assert viewer.post("/p/%s/evidence-integrity" % p1, {})["status"] == 403
    # 全局管理员页面仍然只允许 admin；普通研究者走项目内页面。
    assert alice.get("/sources")["status"] == 403
    assert alice.get("/api/diagnostics")["status"] == 403
