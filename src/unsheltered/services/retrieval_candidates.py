"""Retrieval candidate → existing extraction_candidates → Evidence Review."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

from .embeddings import CURRENT_MODEL, CURRENT_REVISION
from .evidence_store import persist_candidates
from .project_sources import ProjectBindingError, assert_evidence, assert_source


class RetrievalCandidateError(RuntimeError):
    pass


def _candidate_quote(body: str, query: str, limit: int = 200) -> str:
    """Return an exact, bounded quote while keeping the full chunk elsewhere.

    extraction_candidates has a 200-character quote contract. The original
    chunk body is never truncated in chunks; retrieval_candidates' listing keeps
    the full body. This function chooses a contiguous excerpt around the query
    when possible so a long chunk does not make candidate creation fail.
    """
    body = body or ""
    if len(body) <= limit:
        return body
    q = (query or "").strip().lower()
    start = body.lower().find(q) if q else -1
    if start < 0:
        start = 0
    start = max(0, min(start - limit // 4, len(body) - limit))
    return body[start:start + limit]


def create_retrieval_candidate(conn, *, project_id: str, query: str, hit: Dict[str, Any],
                               rank: int, method: str = "vector",
                               actor: str = "retrieval") -> Dict[str, Any]:
    if method not in ("vector", "hybrid"):
        raise RetrievalCandidateError("method 必须是 vector/hybrid")
    chunk_id = str(hit["chunk_id"]); source_id = str(hit["source_id"])
    document_id = str(hit["document_id"])
    try:
        assert_source(conn, project_id, source_id)
    except ProjectBindingError as exc:
        raise RetrievalCandidateError(str(exc)) from None
    key = "retrieval:" + hashlib.sha256(
        ("%s|%s|%s|%s" % (project_id, chunk_id, CURRENT_MODEL, query)).encode()).hexdigest()[:24]
    existing = conn.execute("""SELECT id,status FROM retrieval_candidates
                               WHERE project_id=%s AND candidate_key=%s""",
                            (project_id, key)).fetchone()
    if existing:
        return {"candidate_key": key, "status": existing[1], "id": str(existing[0]),
                "idempotent": True}
    row = conn.execute("""SELECT body FROM chunks c JOIN documents d ON d.id=c.document_id
                          WHERE c.id=%s AND d.source_id=%s""", (chunk_id, source_id)).fetchone()
    if not row:
        raise RetrievalCandidateError("Chunk/Source 不存在")
    body = row[0] or ""
    candidate_quote = _candidate_quote(body, query)
    statement = "检索候选：%s" % (query or "")[:300]
    with conn.transaction():
        run = str(conn.execute("""INSERT INTO extraction_runs (document_id,status,created_by)
                                  VALUES (%s,'running',%s) RETURNING id""",
                               (document_id, actor)).fetchone()[0])
        ids = persist_candidates(conn, {"extraction_run_id": run, "candidates": [{
            "candidate_id": key, "document_id": document_id, "chunk_id": chunk_id,
            "source_id": source_id, "quote": candidate_quote, "statement": statement,
            "evidence_type": "direct", "temporal": {}, "subjects": [], "uncertainty": "high"}]})
        if not ids:
            cid = conn.execute("SELECT id FROM extraction_candidates WHERE candidate_key=%s",
                               (key,)).fetchone()[0]
        else:
            cid = ids[0]
        row = conn.execute("""INSERT INTO retrieval_candidates
            (project_id,candidate_id,candidate_key,query,chunk_id,source_id,document_id,
             model,model_revision,score,rank,method,status)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending') RETURNING id""",
            (project_id, cid, key, query, chunk_id, source_id, document_id,
             CURRENT_MODEL, CURRENT_REVISION, float(hit.get("distance", hit.get("rrf", 0.0))),
             rank, method)).fetchone()[0]
    return {"id": str(row), "candidate_key": key, "status": "pending", "idempotent": False}


def list_retrieval_candidates(conn, project_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    rows = conn.execute("""SELECT rc.id,rc.candidate_key,rc.query,rc.model,rc.model_revision,
                                  rc.score,rc.rank,rc.method,rc.status,rc.chunk_id,rc.source_id,
                                  c.body,c.locator,s.title,d.id
                           FROM retrieval_candidates rc
                           JOIN chunks c ON c.id=rc.chunk_id
                           JOIN documents d ON d.id=rc.document_id
                           JOIN sources s ON s.id=rc.source_id
                           WHERE rc.project_id=%s ORDER BY rc.created_at DESC LIMIT %s""",
                        (project_id, limit)).fetchall()
    return [{"id": str(r[0]), "candidate_key": r[1], "query": r[2], "model": r[3],
             "model_revision": r[4], "score": r[5], "rank": r[6], "method": r[7],
             "status": r[8], "chunk_id": str(r[9]), "source_id": str(r[10]),
             "quote": r[11], "locator": r[12], "source_title": r[13],
             "document_id": str(r[14])} for r in rows]


def set_candidate_status(conn, project_id: str, candidate_key: str, status: str) -> None:
    if status not in ("accepted", "rejected", "pending"):
        raise RetrievalCandidateError("非法候选状态")
    with conn.transaction():
        row = conn.execute("""UPDATE retrieval_candidates SET status=%s
                              WHERE project_id=%s AND candidate_key=%s RETURNING id""",
                           (status, project_id, candidate_key)).fetchone()
        if not row:
            raise RetrievalCandidateError("检索候选不存在")
