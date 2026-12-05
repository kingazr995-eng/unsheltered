"""RSS/Atom collector tests with a local HTTP fixture; no external network."""
from __future__ import annotations

import http.server
import json
import threading

import pytest

from unsheltered.services.feeds import FeedError, collect_feed, normalize_url, validate_url

FEED = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Local Research Feed</title>
<item><title>Article One</title><link>{base}/one</link><pubDate>2024-01-02</pubDate></item>
<item><title>Article Two</title><link>{base}/two</link></item>
<item><title>Duplicate URL</title><link>{base}/one</link></item>
</channel></rss>"""
ARTICLE = """<html><head><title>Article</title></head><body><article>
<h1>Research article</h1><p>This is a sufficiently long synthetic research paragraph about evidence and sources for extraction.</p>
<p>Another paragraph provides enough text for the content extractor to work reliably.</p>
</article></body></html>"""


@pytest.fixture
def local_site():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/feed.xml":
                body = FEED.format(base="http://127.0.0.1:%d" % self.server.server_port).encode()
                self.send_response(200); self.send_header("Content-Type", "application/rss+xml")
            elif self.path in ("/one", "/two"):
                body = ARTICLE.encode(); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            else:
                body = b"not found"; self.send_response(404); self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    try:
        yield "http://127.0.0.1:%d" % srv.server_port
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=3)


def test_collect_feed_into_inbox_and_dedupe(local_site, tmp_path, monkeypatch):
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    inbox = tmp_path / "inbox"; state = tmp_path / "state"
    r = collect_feed(local_site + "/feed.xml", str(inbox), str(state), delay=0)
    assert r["created"]
    assert any(x["file"].endswith(".md") for x in r["created"])
    md = open(r["created"][0]["file"], encoding="utf-8").read()
    assert "research" in md.lower()
    meta = json.load(open(r["created"][0]["metadata"], encoding="utf-8"))
    assert meta["collected_at"] and meta["url"] and meta["fingerprint"]
    second = collect_feed(local_site + "/feed.xml", str(inbox), str(state), delay=0)
    assert not second["created"]
    assert second["skipped"]
    assert any(x["reason"] == "url_duplicate" for x in second["skipped"])


def test_ssrf_and_url_validation(monkeypatch):
    monkeypatch.delenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", raising=False)
    with pytest.raises(FeedError):
        validate_url("http://127.0.0.1/feed")
    with pytest.raises(FeedError):
        validate_url("file:///etc/passwd")
    with pytest.raises(FeedError):
        validate_url("http://user:pass@example.com/feed")
    assert normalize_url("https://Example.com/a?utm_source=x&b=2") == "https://example.com/a?b=2"


def test_empty_body_and_failed_entry(local_site, tmp_path, monkeypatch):
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    r = collect_feed(local_site + "/missing.xml", str(tmp_path / "inbox"), str(tmp_path / "state"), delay=0)
    assert r["failures"]


def test_collected_article_enters_source_document_chunk(conn, local_site, tmp_path, monkeypatch):
    from unsheltered.services import projects as proj
    from unsheltered.services.feeds import ingest_collected
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    inbox = tmp_path / "inbox"; state = tmp_path / "state"; storage = tmp_path / "storage"
    storage.mkdir()
    p = proj.create_project(name="feed-project", research_question="rss", root=str(tmp_path / "projects"))
    r = collect_feed(local_site + "/feed.xml", str(inbox), str(state), delay=0)
    out = ingest_collected(conn, r["created"][0]["metadata"], str(storage),
                           project_id=p["project_id"], actor="test")
    assert out["document_id"] and out["chunk_count"] == 1
    chunk = conn.execute("SELECT body FROM chunks WHERE document_id=%s", (out["document_id"],)).fetchone()[0]
    assert "research" in chunk.lower()
    assert conn.execute("SELECT count(*) FROM project_sources WHERE project_id=%s AND source_id=%s",
                        (p["project_id"], out["source_id"])).fetchone()[0] == 1


def test_scheduler_due_retry_backoff_and_lock(local_site, tmp_path, monkeypatch):
    from unsheltered.services.feed_scheduler import feed_status, tick
    from unsheltered.services.feeds import add_feed
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    root = tmp_path / "feeds"; inbox = tmp_path / "inbox"
    add_feed(str(root), local_site + "/feed.xml", project_id="P1", title="local")
    first = tick(str(root), str(inbox), now=1000.0)
    assert first["ran"] and not first["failed"]
    rows = feed_status(str(root), "P1")
    assert rows[0]["last_status"] == "ok" and rows[0]["next_due"] > 1000
    second = tick(str(root), str(inbox), now=1001.0)
    assert second["skipped"] and not second["ran"]
    # failed feed gets backoff rather than immediate retry
    add_feed(str(root), local_site + "/missing.xml", project_id="P1", title="bad")
    third = tick(str(root), str(inbox), now=2000.0)
    assert third["failed"]
    bad = [x for x in feed_status(str(root), "P1") if x["url"].endswith("missing.xml")][0]
    assert bad["last_status"] == "failed" and bad["next_due"] > 2000


def test_redirect_to_private_address_rejected(local_site, tmp_path, monkeypatch):
    import http.server
    from unsheltered.services.feeds import FeedError, _fetch
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redir":
                self.send_response(302); self.send_header("Location", "http://10.0.0.1/x")
                self.end_headers()
            else:
                self.send_response(404); self.end_headers()
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    import threading
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    try:
        monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
        with pytest.raises(FeedError):
            _fetch("http://127.0.0.1:%d/redir" % srv.server_port)
    finally:
        srv.shutdown(); srv.server_close(); t.join(timeout=3)


def test_scheduler_concurrent_tick_does_not_duplicate(local_site, tmp_path, monkeypatch):
    import threading
    from unsheltered.services.feed_scheduler import tick
    from unsheltered.services.feeds import add_feed
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    root = tmp_path / "feeds"; inbox = tmp_path / "inbox"
    add_feed(str(root), local_site + "/feed.xml", project_id="P1", title="local")
    results = []
    def run():
        results.append(tick(str(root), str(inbox), now=1000.0))
    ts = [threading.Thread(target=run) for _ in range(2)]
    for t in ts: t.start()
    for t in ts: t.join()
    created = sum(int(x.get("created", 0)) for r in results for x in r["ran"])
    assert created <= 2
    assert len(list((inbox).glob("feed-*.md"))) == created


def test_dns_mixed_public_private_rejected(monkeypatch):
    from unsheltered.services.feeds import FeedError, _fetch
    def fake_getaddrinfo(host, port, *a, **k):
        return [(2, 1, 6, '', ('93.184.216.34', port)),
                (2, 1, 6, '', ('127.0.0.1', port))]
    monkeypatch.setattr("socket.getaddrinfo", fake_getaddrinfo)
    with pytest.raises(FeedError):
        _fetch("http://example.com/feed.xml")


def test_connection_uses_resolved_ip(monkeypatch, local_site):
    import http.client
    from unsheltered.services import feeds as feed_mod
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    seen = []
    real_conn = http.client.HTTPConnection
    class C(real_conn):
        def __init__(self, host, port=None, *a, **k):
            seen.append(host); super().__init__(host, port, *a, **k)
    monkeypatch.setattr(http.client, "HTTPConnection", C)
    feed_mod._fetch(local_site + "/feed.xml")
    assert seen and all(h == "127.0.0.1" for h in seen)


def test_scheduler_restart_and_corrupt_state(local_site, tmp_path, monkeypatch):
    from unsheltered.services.feed_scheduler import feed_status, tick
    from unsheltered.services.feeds import add_feed
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    root = tmp_path / "feeds"; inbox = tmp_path / "inbox"
    add_feed(str(root), local_site + "/feed.xml", project_id="P1", title="local")
    assert tick(str(root), str(inbox), now=1000.0)["ran"]
    # new scheduler/process creates no memory state: due persisted state is reloaded
    second = tick(str(root), str(inbox), now=999999.0)
    assert second["ran"] or second["skipped"]
    # corrupt state is quarantined, not parsed/executed
    (root / "feeds.json").write_text("{broken", encoding="utf-8")
    out = tick(str(root), str(inbox), now=1000000.0)
    assert out["ran"] == [] and out["failed"] == []
    assert list(root.glob("feeds.json.corrupt.*"))


def _child_tick(root, inbox, now):
    from unsheltered.services.feed_scheduler import tick
    tick(root, inbox, now=now)


def test_scheduler_process_restart_and_multiprocess(local_site, tmp_path, monkeypatch):
    import multiprocessing
    from unsheltered.services.feeds import add_feed
    monkeypatch.setenv("UNSHELTERED_ALLOW_LOOPBACK_FETCH", "1")
    root = str(tmp_path / "feeds"); inbox = str(tmp_path / "inbox")
    add_feed(root, local_site + "/feed.xml", project_id="P1", title="local")
    # a fresh process can see and run persisted state
    p = multiprocessing.Process(target=_child_tick, args=(root, inbox, 1000.0))
    p.start(); p.join(20); assert p.exitcode == 0
    assert list((tmp_path / "inbox").glob("feed-*.md"))
    # two independent processes share the fcntl lock
    (tmp_path / "feeds.json")
    import json
    data = json.load(open(tmp_path / "feeds" / "feeds.json"))
    data["feeds"][0]["next_due"] = 0
    open(tmp_path / "feeds" / "feeds.json", "w").write(json.dumps(data))
    ps = [multiprocessing.Process(target=_child_tick, args=(root, inbox, 1100.0)) for _ in range(2)]
    for p in ps: p.start()
    for p in ps: p.join(20); assert p.exitcode == 0
    assert len(list((tmp_path / "inbox").glob("feed-*.md"))) <= 2
