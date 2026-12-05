"""UNSHELTERED v1 Web 工作台基础 HTTP 测试（无数据库）。"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from unsheltered import web


def test_web_health_and_create_project(tmp_path):
    old = web.PROJECTS_ROOT
    web.PROJECTS_ROOT = str(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        with urllib.request.urlopen(base + "/api/health") as r:
            assert r.status == 200
            assert json.load(r)["service"] == "unsheltered-web"
        with urllib.request.urlopen(base + "/design") as r:
            assert r.status == 200
            assert "UNSHELTERED UI-1" in r.read().decode()
        with urllib.request.urlopen(base + "/api/csrf") as r:
            token = json.load(r)["csrf_token"]
        data = urllib.parse.urlencode({"name": "Web项目", "research_question": "问题？",
                                       "csrf_token": token}).encode()
        req = urllib.request.Request(base + "/projects", data=data, method="POST")
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(NoRedirect())
        try:
            opener.open(req)
        except urllib.error.HTTPError as exc:
            assert exc.code == 303
            assert exc.headers["Location"].startswith("/p/")
        with urllib.request.urlopen(base + "/api/projects") as r:
            assert len(json.load(r)["projects"]) == 1
        bad = urllib.request.Request(base + "/projects",
                                     data=urllib.parse.urlencode({"name": "x", "research_question": "y"}).encode(),
                                     method="POST")
        try:
            urllib.request.urlopen(bad)
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        else:
            raise AssertionError("missing CSRF token accepted")
    finally:
        server.shutdown(); server.server_close(); web.PROJECTS_ROOT = old
