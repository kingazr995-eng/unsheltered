"""Limited real public RSS verification. Skips when network is unavailable."""
from __future__ import annotations

import json

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.feeds import collect_feed, ingest_collected

FEED = "https://www.ruanyifeng.com/blog/atom.xml"


def test_limited_real_rss_enters_existing_pipeline(conn, tmp_path):
    inbox = tmp_path / "inbox"; state = tmp_path / "state"; storage = tmp_path / "storage"
    storage.mkdir()
    try:
        r = collect_feed(FEED, str(inbox), str(state), limit=2, delay=0.2)
    except Exception as exc:  # noqa: BLE001
        pytest.skip("external RSS unavailable: %s" % exc)
    if not r.get("created"):
        pytest.skip("external feed returned no extractable article: %s" % json.dumps(r.get("failures"), ensure_ascii=False))
    p = proj.create_project(name="real-rss", research_question="real rss", root=str(tmp_path / "projects"))
    out = ingest_collected(conn, r["created"][0]["metadata"], str(storage),
                           project_id=p["project_id"], actor="real-rss-test")
    assert out["source_id"] and out["document_id"]
    chunk = conn.execute("SELECT body FROM chunks WHERE document_id=%s", (out["document_id"],)).fetchone()[0]
    assert len(chunk) > 0
    meta = json.load(open(r["created"][0]["metadata"], encoding="utf-8"))
    assert meta["url"].startswith(("http://", "https://"))
    assert meta["collected_at"]
    # second poll must not create duplicate source files
    r2 = collect_feed(FEED, str(inbox), str(state), limit=2, delay=0.2)
    assert not any(x["url"] == r["created"][0]["url"] for x in r2["created"])
