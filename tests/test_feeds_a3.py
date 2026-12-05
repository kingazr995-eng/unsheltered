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
