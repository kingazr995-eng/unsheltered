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
    assert b"accepted" in page["body"] and b"rejected" in page["body"]
    conn = open_guarded(authweb["settings"], authweb["pgdata"], autocommit=True)
    try:
        reviewer = conn.execute("""SELECT reviewer FROM evidence_reviews er
                                   JOIN knowledge_evidence e ON e.id=er.evidence_id
                                   WHERE e.knowledge_unit_id=(SELECT id FROM knowledge_units
                                       WHERE code='HTTP-CAND') ORDER BY er.created_at DESC LIMIT 1""").fetchone()
        assert reviewer and reviewer[0] == "user:alice"
    finally:
        conn.close()
