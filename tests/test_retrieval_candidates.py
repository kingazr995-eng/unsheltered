"""Retrieval candidate → existing Evidence Review chain."""
from __future__ import annotations

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.embeddings import sync_project_embeddings, vector_search
from unsheltered.services.evidence_store import promote_candidate
from unsheltered.services.project_sources import bind_source
from unsheltered.services.retrieval_candidates import (
    RetrievalCandidateError, create_retrieval_candidate, list_retrieval_candidates,
    set_candidate_status,
)
from test_b2_knowledge_brief import _seed


def _project(tmp_path):
    return proj.create_project(name="rc", research_question="rc", root=str(tmp_path))


def test_retrieval_candidate_review_chain(conn, tmp_path):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    sync_project_embeddings(conn, p["project_id"], limit=3)
    hits = vector_search(conn, p["project_id"], "研究", top_k=3)
    assert hits
    rc = create_retrieval_candidate(conn, project_id=p["project_id"], query="研究",
                                    hit=hits[0], rank=1, method="vector")
    assert rc["status"] == "pending"
    assert create_retrieval_candidate(conn, project_id=p["project_id"], query="研究",
                                      hit=hits[0], rank=1, method="vector")["idempotent"] is True
    rows = list_retrieval_candidates(conn, p["project_id"])
    assert rows[0]["candidate_key"] == rc["candidate_key"]
    assert rows[0]["quote"] and rows[0]["source_title"] and rows[0]["model_revision"]
    promoted = promote_candidate(conn, rc["candidate_key"], unit_code="RC-UNIT",
                                 reviewer="alice", reason="retrieval review")
    set_candidate_status(conn, p["project_id"], rc["candidate_key"], "accepted")
    assert promoted["evidence_id"]
    assert list_retrieval_candidates(conn, p["project_id"])[0]["status"] == "accepted"


def test_retrieval_candidate_reject_and_cross_project(conn, tmp_path):
    seed = _seed(conn)
    p1 = _project(tmp_path / "one"); p2 = _project(tmp_path / "two")
    bind_source(conn, p1["project_id"], str(seed["sid"]), actor="test")
    sync_project_embeddings(conn, p1["project_id"], limit=3)
    hits = vector_search(conn, p1["project_id"], "研究", top_k=3)
    with pytest.raises(RetrievalCandidateError):
        create_retrieval_candidate(conn, project_id=p2["project_id"], query="x",
                                   hit=hits[0], rank=1)
    rc = create_retrieval_candidate(conn, project_id=p1["project_id"], query="x",
                                    hit=hits[0], rank=1)
    set_candidate_status(conn, p1["project_id"], rc["candidate_key"], "rejected")
    assert list_retrieval_candidates(conn, p1["project_id"])[0]["status"] == "rejected"


def test_long_chunk_candidate_uses_bounded_exact_excerpt(conn, tmp_path):
    from unsheltered.services.retrieval_candidates import _candidate_quote
    body = "x" * 300 + " evidence " + "y" * 300
    q = _candidate_quote(body, "evidence")
    assert len(q) <= 200 and "evidence" in q
    assert body.find(q) >= 0
