"""Real 1024-dim embedding + pgvector + project-filtered retrieval."""
from __future__ import annotations

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.embeddings import (
    DIM, MODEL_NAME, MODEL_REVISION, hybrid_search, sync_project_embeddings, vector_search,
)
from unsheltered.services.project_sources import bind_source
from test_b2_knowledge_brief import _seed


def _project(tmp_path):
    return proj.create_project(name="embed", research_question="embedding", root=str(tmp_path))


def test_real_embedding_sync_and_vector_search(conn, tmp_path):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    out = sync_project_embeddings(conn, p["project_id"], limit=5, batch_size=2)
    assert out["model"] == MODEL_NAME and out["dim"] == DIM
    assert out["created"] >= 1 and not out["failures"]
    row = conn.execute("SELECT dim,vector_dims(embedding),model_revision FROM chunk_embeddings LIMIT 1").fetchone()
    assert row[0] == 1024 and row[1] == 1024 and row[2] == MODEL_REVISION
    hits = vector_search(conn, p["project_id"], "研究报告中的事实和证据", top_k=5)
    assert hits and hits[0]["chunk_id"] and hits[0]["source_title"]
    assert len(hits[0]["text"]) > 0
    # 第二次调用处理剩余 pending（分页不再卡在同一批），但绝不重复写同一 chunk+哈希
    again = sync_project_embeddings(conn, p["project_id"], limit=5)
    assert not conn.execute("""SELECT chunk_id,project_id,model,content_sha256
                               FROM chunk_embeddings GROUP BY 1,2,3,4
                               HAVING count(*) > 1""").fetchall()
    # 全部嵌入完成后再调用，created 必须为 0（内容哈希幂等）
    third = sync_project_embeddings(conn, p["project_id"], limit=5)
    assert third["created"] == 0
    # hybrid retrieval uses lexical + vector
    hy = hybrid_search(conn, p["project_id"], "研究", top_k=5)
    assert hy and "rrf" in hy[0]


def test_cross_project_vector_access_is_empty(conn, tmp_path):
    seed = _seed(conn)
    p1 = _project(tmp_path / "one")
    p2 = _project(tmp_path / "two")
    bind_source(conn, p1["project_id"], str(seed["sid"]), actor="test")
    sync_project_embeddings(conn, p1["project_id"], limit=3)
    assert vector_search(conn, p2["project_id"], "研究", top_k=3) == []
    assert hybrid_search(conn, p2["project_id"], "研究", top_k=3) == []


def test_model_revision_status_isolation(conn, tmp_path):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    sync_project_embeddings(conn, p["project_id"], limit=3)
    row = conn.execute("SELECT chunk_id,embedding FROM chunk_embeddings WHERE project_id=%s LIMIT 1",
                       (p["project_id"],)).fetchone()
    # Inject a vector from another model and a stale vector; neither may surface.
    conn.execute("""INSERT INTO chunk_embeddings
        (chunk_id,project_id,model,model_revision,dim,content_sha256,embedding,status)
        VALUES (%s,%s,'other/model','rev-other',1024,%s,%s::vector,'current')""",
        (row[0], p["project_id"], "a" * 64, row[1]))
    conn.execute("""UPDATE chunk_embeddings SET status='stale'
                    WHERE model=%s AND project_id=%s""",
                 (MODEL_NAME, p["project_id"]))
    assert vector_search(conn, p["project_id"], "研究", top_k=5) == []


def test_shared_source_two_projects_are_both_legal(conn, tmp_path):
    seed = _seed(conn)
    p1 = _project(tmp_path / "a"); p2 = _project(tmp_path / "b")
    bind_source(conn, p1["project_id"], str(seed["sid"]), actor="test")
    bind_source(conn, p2["project_id"], str(seed["sid"]), actor="test")
    assert sync_project_embeddings(conn, p1["project_id"], limit=2)["created"] >= 1
    assert sync_project_embeddings(conn, p2["project_id"], limit=2)["created"] >= 1
    assert vector_search(conn, p1["project_id"], "研究", top_k=2)
    assert vector_search(conn, p2["project_id"], "研究", top_k=2)


def test_db_rejects_embedding_for_unbound_project(conn, tmp_path):
    import psycopg
    seed = _seed(conn)
    p = _project(tmp_path / "unbound")
    # no bind_source
    chunk = conn.execute("SELECT id FROM chunks WHERE document_id=%s LIMIT 1", (seed["did"],)).fetchone()[0]
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("""INSERT INTO chunk_embeddings
                (chunk_id,project_id,model,model_revision,dim,content_sha256,embedding,status)
                VALUES (%s,%s,%s,%s,1024,%s,%s::vector,'current')""",
                (chunk, p["project_id"], MODEL_NAME, MODEL_REVISION,
                 "b" * 64, "[" + ",".join(["0"] * 1024) + "]"))


def test_model_sha_and_revision_integrity(tmp_path):
    from unsheltered.services.embeddings import verify_model
    meta = verify_model()
    assert meta["sha256"] == "0cf1883fee81c63819a44e2ba0efa51d4043d9759685a4ebebbde97e0623d15c"
    assert meta["revision"]
    # corrupted small fake snapshot: wrong SHA must fail
    fake = tmp_path / "fake"; fake.mkdir()
    (fake / "model.onnx_data").write_bytes(b"not-the-model")
    with pytest.raises(Exception):
        verify_model(str(fake), expected_sha256="0" * 64,
                     expected_revision=fake.name)
    # revision mismatch must fail
    with pytest.raises(Exception):
        verify_model(expected_revision="0" * 40)
