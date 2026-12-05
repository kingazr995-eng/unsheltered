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
