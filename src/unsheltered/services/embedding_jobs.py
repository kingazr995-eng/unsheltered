"""Bounded, resumable, idempotent embedding indexing for all current chunks."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Dict, Optional

from .embeddings import CURRENT_MODEL, CURRENT_REVISION, DIM, embed_passages
from .project_sources import assert_project

BATCH = 16


class EmbeddingJobError(RuntimeError):
    pass


def _source_ids(conn, project_id: str):
    assert_project(conn, project_id)
    return [str(r[0]) for r in conn.execute(
        "SELECT source_id FROM project_sources WHERE project_id=%s", (project_id,)).fetchall()]


def coverage(conn, project_id: str, *, model: str = CURRENT_MODEL,
             revision: str = CURRENT_REVISION) -> Dict[str, Any]:
    sids = _source_ids(conn, project_id)
    total = conn.execute("""SELECT count(*) FROM chunks c JOIN documents d ON d.id=c.document_id
                            WHERE d.is_current AND d.source_id=ANY(%s)""",
                         (sids,)).fetchone()[0]
    rows = conn.execute("""SELECT ce.status,ce.model,ce.model_revision,count(*) AS n,
                                  count(DISTINCT ce.chunk_id) AS chunks
                           FROM chunk_embeddings ce
                           JOIN chunks c ON c.id=ce.chunk_id
                           JOIN documents d ON d.id=c.document_id
                           WHERE ce.project_id=%s AND d.is_current
                             AND d.source_id=ANY(%s)
                           GROUP BY ce.status,ce.model,ce.model_revision""",
                        (project_id, sids)).fetchall()
    current = sum(r[3] for r in rows if r[1] == model and r[2] == revision and r[0] == "current")
    current_chunks = sum(r[4] for r in rows if r[1] == model and r[2] == revision and r[0] == "current")
    stale = sum(r[3] for r in rows if r[0] == "stale")
    other = sum(r[3] for r in rows if not (r[1] == model and r[2] == revision))
    return {"project_id": project_id, "model": model, "revision": revision,
            "current_chunks": int(total), "current_vectors": int(current),
            "covered_chunks": int(current_chunks),
            "coverage": round(current_chunks / total, 6) if total else 1.0,
            "stale_vectors": int(stale), "other_model_vectors": int(other),
            "duplicate_vectors": max(0, int(current) - int(current_chunks)),
            "missing": max(0, int(total) - int(current_chunks))}


def invalidate_document_embeddings(conn, document_id: str) -> int:
    """Old chunks must never be treated as current vectors after re-parse."""
    n = conn.execute("""SELECT count(*) FROM chunk_embeddings ce JOIN chunks c ON c.id=ce.chunk_id
                        WHERE c.document_id=%s AND ce.status='current'""", (document_id,)).fetchone()[0]
    if n:
        conn.execute("""UPDATE chunk_embeddings SET status='stale'
                        WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id=%s)""",
                     (document_id,))
    return int(n)


def start_job(conn, project_id: str, *, actor: str = "system") -> Dict[str, Any]:
    _source_ids(conn, project_id)
    with conn.transaction():
        row = conn.execute("""SELECT id,status FROM embedding_jobs
                              WHERE project_id=%s AND model=%s AND model_revision=%s
                                AND status IN ('queued','running','failed')
                              ORDER BY created_at DESC LIMIT 1""",
                           (project_id, CURRENT_MODEL, CURRENT_REVISION)).fetchone()
        if row:
            return {"job_id": str(row[0]), "status": row[1], "resumed": True}
        jid = conn.execute("""INSERT INTO embedding_jobs
            (project_id,model,model_revision,status,created_by)
            VALUES (%s,%s,%s,'queued',%s) RETURNING id""",
            (project_id, CURRENT_MODEL, CURRENT_REVISION, actor)).fetchone()[0]
    return {"job_id": str(jid), "status": "queued", "resumed": False}


def job_status(conn, job_id: str) -> Dict[str, Any]:
    row = conn.execute("""SELECT id,project_id,model,model_revision,status,total_chunks,
                                 processed,created,skipped,failed,last_error,
                                 cursor_document_id,cursor_ordinal,cursor_chunk_id,
                                 started_at,finished_at
                          FROM embedding_jobs WHERE id=%s""", (job_id,)).fetchone()
    if not row:
        raise EmbeddingJobError("job 不存在")
    return {"job_id": str(row[0]), "project_id": row[1], "model": row[2],
            "revision": row[3], "status": row[4], "total_chunks": row[5],
            "processed": row[6], "created": row[7], "skipped": row[8],
            "failed": row[9], "last_error": row[10],
            "cursor": {"document_id": str(row[11]) if row[11] else None,
                       "ordinal": row[12], "chunk_id": str(row[13]) if row[13] else None},
            "started_at": row[14].isoformat() if row[14] else None,
            "finished_at": row[15].isoformat() if row[15] else None}


def _page(conn, project_id, job_id, cursor, limit):
    sids = _source_ids(conn, project_id)
    params = [sids]
    after = ""
    if cursor and cursor.get("document_id"):
        after = " AND (d.id,c.ordinal,c.id) > (%s,%s,%s)"
        params += [cursor["document_id"], cursor["ordinal"], cursor["chunk_id"]]
    params.append(limit)
    return conn.execute("""SELECT c.id,c.body,d.id,c.ordinal
                           FROM chunks c JOIN documents d ON d.id=c.document_id
                           WHERE d.is_current AND d.source_id=ANY(%s)
                           """ + after + """ ORDER BY d.id,c.ordinal,c.id LIMIT %s""",
                        tuple(params)).fetchall()


def run_job(conn, job_id: str, *, max_batches: int = 10,
            batch_size: int = BATCH) -> Dict[str, Any]:
    job = job_status(conn, job_id)
    if job["status"] == "succeeded":
        return job
    if job["status"] == "cancelled":
        raise EmbeddingJobError("job 已取消")
    project_id = job["project_id"]
    if job["total_chunks"] == 0:
        total = conn.execute("""SELECT count(*) FROM chunks c JOIN documents d ON d.id=c.document_id
                                WHERE d.is_current AND d.source_id=ANY(%s)""",
                             (_source_ids(conn, project_id),)).fetchone()[0]
        with conn.transaction():
            conn.execute("""UPDATE embedding_jobs SET total_chunks=%s,status='running',
                            started_at=coalesce(started_at,now()),updated_at=now()
                            WHERE id=%s""", (total, job_id))
    cursor = job["cursor"]
    for _ in range(max_batches):
        rows = _page(conn, project_id, job_id, cursor, batch_size)
        if not rows:
            with conn.transaction():
                conn.execute("""UPDATE embedding_jobs SET status='succeeded',finished_at=now(),
                                updated_at=now(),cursor_document_id=NULL,cursor_ordinal=NULL,
                                cursor_chunk_id=NULL WHERE id=%s""", (job_id,))
            break
        pending, skipped = [], 0
        for cid, body, did, ordinal in rows:
            sha = hashlib.sha256((body or "").encode("utf-8")).hexdigest()
            exists = conn.execute("""SELECT 1 FROM chunk_embeddings
                WHERE chunk_id=%s AND project_id=%s AND model=%s AND model_revision=%s
                  AND content_sha256=%s AND status='current'""",
                (cid, project_id, CURRENT_MODEL, CURRENT_REVISION, sha)).fetchone()
            if exists:
                skipped += 1
            else:
                pending.append((cid, body, did, ordinal, sha))
        if pending:
            try:
                vecs = embed_passages([p[1] or "" for p in pending])
                with conn.transaction():
                    # mark older vectors for the same chunk/project/model stale before insert
                    conn.execute("""UPDATE chunk_embeddings SET status='stale'
                                    WHERE project_id=%s AND model=%s AND model_revision=%s
                                      AND chunk_id=ANY(%s) AND status='current'""",
                                 (project_id, CURRENT_MODEL, CURRENT_REVISION,
                                  [p[0] for p in pending]))
                    for p, vec in zip(pending, vecs):
                        conn.execute("""INSERT INTO chunk_embeddings
                            (chunk_id,project_id,model,model_revision,dim,content_sha256,
                             embedding,status)
                            VALUES (%s,%s,%s,%s,%s,%s,%s::vector,'current')
                            ON CONFLICT (chunk_id,model,content_sha256,project_id)
                            DO UPDATE SET status='current', embedding=EXCLUDED.embedding,
                                          created_at=now()""",
                            (p[0], project_id, CURRENT_MODEL, CURRENT_REVISION, DIM,
                             p[4], json.dumps(vec)))
            except Exception as exc:  # noqa: BLE001
                with conn.transaction():
                    for p in pending:
                        conn.execute("""INSERT INTO embedding_job_failures
                            (job_id,chunk_id,error) VALUES (%s,%s,%s)""",
                            (job_id, p[0], "%s: %s" % (type(exc).__name__, str(exc)[:500])))
                    conn.execute("""UPDATE embedding_jobs SET status='failed',failed=failed+%s,
                                    last_error=%s,updated_at=now(),finished_at=now()
                                    WHERE id=%s""",
                                 (len(pending), "%s: %s" % (type(exc).__name__, str(exc)[:500]),
                                  job_id))
                break
        last = rows[-1]
        with conn.transaction():
            conn.execute("""UPDATE embedding_jobs SET processed=processed+%s,created=created+%s,
                            skipped=skipped+%s,cursor_document_id=%s,cursor_ordinal=%s,
                            cursor_chunk_id=%s,status='running',updated_at=now(),
                            started_at=coalesce(started_at,now())
                            WHERE id=%s""",
                         (len(rows), len(pending), skipped, last[2], last[3], last[0], job_id))
        cursor = {"document_id": str(last[2]), "ordinal": last[3], "chunk_id": str(last[0])}
    return job_status(conn, job_id)


def run_to_completion(conn, job_id: str, *, max_batches: int = 1000) -> Dict[str, Any]:
    while True:
        st = run_job(conn, job_id, max_batches=1)
        if st["status"] in ("succeeded", "failed", "cancelled"):
            return st


def retry_failures(conn, job_id: str) -> Dict[str, Any]:
    rows = conn.execute("""SELECT chunk_id FROM embedding_job_failures
                           WHERE job_id=%s ORDER BY created_at""", (job_id,)).fetchall()
    if not rows:
        return job_status(conn, job_id)
    with conn.transaction():
        conn.execute("""UPDATE embedding_jobs SET status='queued',last_error=NULL,
                        failed=0,updated_at=now(),finished_at=NULL WHERE id=%s""", (job_id,))
    return run_to_completion(conn, job_id)
