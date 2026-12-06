"""Resumable embedding jobs, coverage, retry and reparse invalidation."""
from __future__ import annotations

import pytest

from unsheltered.services import projects as proj
from unsheltered.services import embedding_jobs as ej
from unsheltered.services.project_sources import bind_source
from test_b2_knowledge_brief import _seed


def _project(tmp_path):
    return proj.create_project(name="ej", research_question="ej", root=str(tmp_path))


def test_job_resume_coverage_and_duplicate_control(conn, tmp_path):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    before = ej.coverage(conn, p["project_id"])
    assert before["current_chunks"] > 0 and before["current_vectors"] == 0
    j = ej.start_job(conn, p["project_id"], actor="test")
    st = ej.run_job(conn, j["job_id"], max_batches=1, batch_size=2)
    assert st["status"] in ("running", "succeeded")
    assert st["processed"] > 0
    st = ej.run_job(conn, j["job_id"], max_batches=100, batch_size=8)
    assert st["status"] == "succeeded"
    cov = ej.coverage(conn, p["project_id"])
    assert cov["coverage"] == 1.0 and cov["missing"] == 0
    # re-running the same job does not create duplicates
    n = conn.execute("SELECT count(*) FROM chunk_embeddings WHERE project_id=%s",
                     (p["project_id"],)).fetchone()[0]
    again = ej.run_job(conn, j["job_id"])
    assert again["status"] == "succeeded"
    assert conn.execute("SELECT count(*) FROM chunk_embeddings WHERE project_id=%s",
                        (p["project_id"],)).fetchone()[0] == n


def test_job_failure_retry_and_reparse_invalidation(conn, tmp_path, monkeypatch):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    j = ej.start_job(conn, p["project_id"], actor="test")
    real_embed = ej.embed_passages
    def fail(texts):
        raise RuntimeError("synthetic model failure")
    monkeypatch.setattr(ej, "embed_passages", fail)
    st = ej.run_job(conn, j["job_id"], max_batches=1, batch_size=2)
    assert st["status"] == "failed" and st["failed"] > 0
    assert conn.execute("SELECT count(*) FROM embedding_job_failures WHERE job_id=%s",
                        (j["job_id"],)).fetchone()[0] > 0
    monkeypatch.setattr(ej, "embed_passages", real_embed)
    st = ej.retry_failures(conn, j["job_id"])
    assert st["status"] == "succeeded"
    document_id = conn.execute("SELECT id FROM documents WHERE source_id=%s LIMIT 1",
                               (seed["sid"],)).fetchone()[0]
    n = ej.invalidate_document_embeddings(conn, str(document_id))
    assert n > 0
    cov = ej.coverage(conn, p["project_id"])
    assert cov["current_vectors"] == 0 and cov["missing"] > 0
    j2 = ej.start_job(conn, p["project_id"], actor="test")
    st = ej.run_job(conn, j2["job_id"], max_batches=100, batch_size=8)
    assert st["status"] == "succeeded"
    assert ej.coverage(conn, p["project_id"])["coverage"] == 1.0
