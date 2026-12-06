"""词法检索（A 批只做 LIKE；向量检索属 B 批/022）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def search_chunks(conn, query: str, limit: int = 20,
                  obj_types: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    if not query.strip():
        raise ValueError("query 不能为空")
    params = ["%" + query.strip() + "%"]
    type_clause = ""
    if obj_types:
        type_clause = " AND c.obj_type = ANY(%s)"
        params.append(obj_types)
    params.append(limit)
    sql = ("""SELECT c.id, c.document_id, d.source_id, d.parsing_run_id,
                     d.source_file_id, f.sha256, c.page_start, c.page_end,
                     c.ranges, c.body, c.locator, c.obj_type, c.structure_status,
                     c.ordinal
              FROM chunks c
              JOIN documents d ON d.id = c.document_id
              JOIN source_files f ON f.id = d.source_file_id
              WHERE d.is_current AND c.body ILIKE %s"""
           + type_clause +
           " ORDER BY c.document_id, c.ordinal LIMIT %s")
    rows = conn.execute(sql, tuple(params)).fetchall()
    hits = []
    for r in rows:
        hits.append({"chunk_id": str(r[0]), "document_id": str(r[1]),
                     "source_id": str(r[2]), "parsing_run_id": str(r[3]) if r[3] else None,
                     "source_file_id": str(r[4]) if r[4] else None, "source_file_sha256": r[5],
                     "page_start": r[6], "page_end": r[7], "ranges": r[8],
                     "quote": r[9], "locator": r[10], "obj_type": r[11],
                     "structure_status": r[12], "ordinal": r[13]})
    return hits


def search_all(conn, query: str, limit: int = 50,
               source_ids: Optional[List[str]] = None):
    """FTS-first unified search; LIKE fallback keeps Chinese/no-tokenizer usable.

    ``source_ids`` 是项目边界：传入时只检索已绑定到这些来源的 Chunk/Knowledge/Source。
    Web 层始终传入当前用户可读项目的绑定来源，避免“全局搜索”变成跨项目泄漏入口。
    """
    q = (query or "").strip()
    if not q:
        raise ValueError("query 不能为空")
    scope = " AND d.source_id = ANY(%s::uuid[])" if source_ids is not None else ""
    kscope = " AND u.source_id = ANY(%s::uuid[])" if source_ids is not None else ""
    sscope = " AND id = ANY(%s::uuid[])" if source_ids is not None else ""
    out = {"query": q, "chunks": [], "knowledge": [], "sources": [],
           "engine": "postgres_fts", "fallback": []}
    try:
        # savepoint：FTS 失败不能污染调用方事务，否则后续 LIKE fallback 也会失败。
        with conn.transaction():
            rows = conn.execute("""
                SELECT c.id,c.document_id,d.source_id,c.body,c.locator,c.page_start,c.page_end,
                       ts_rank(to_tsvector('simple',coalesce(c.body,'')),
                               websearch_to_tsquery('simple',%s)) AS rank
                FROM chunks c JOIN documents d ON d.id=c.document_id
                WHERE d.is_current AND to_tsvector('simple',coalesce(c.body,''))
                      @@ websearch_to_tsquery('simple',%s)%s
                ORDER BY rank DESC, c.document_id, c.ordinal LIMIT %s
            """, ((q, q, source_ids, limit) if source_ids is not None else (q, q, limit))).fetchall()
        out["chunks"] = [{"chunk_id": str(r[0]), "document_id": str(r[1]),
                          "source_id": str(r[2]), "quote": r[3], "locator": r[4],
                          "page_start": r[5], "page_end": r[6], "rank": float(r[7])}
                         for r in rows]
    except Exception:
        out["engine"] = "like_fallback"
    if not out["chunks"]:
        out["fallback"].append("chunks:like")
        out["chunks"] = search_chunks(conn, q, limit=limit)
        if source_ids is not None:
            allowed = {str(x) for x in source_ids}
            out["chunks"] = [x for x in out["chunks"]
                             if str(x.get("source_id")) in allowed]
    try:
        with conn.transaction():
            krows = conn.execute("""
                SELECT u.id,u.code,u.kind,u.statement,s.title,u.locator,u.review_state,
                       ts_rank(to_tsvector('simple',coalesce(u.statement,'')),
                               websearch_to_tsquery('simple',%s)) AS rank
                FROM knowledge_units u JOIN sources s ON s.id=u.source_id
                WHERE u.deleted_at IS NULL AND to_tsvector('simple',coalesce(u.statement,''))
                      @@ websearch_to_tsquery('simple',%s)%s
                ORDER BY rank DESC, u.code LIMIT %s
            """, ((q, q, source_ids, limit) if source_ids is not None else (q, q, limit))).fetchall()
        out["knowledge"] = [{"id": str(r[0]), "code": r[1], "kind": r[2],
                             "statement": r[3], "source_title": r[4],
                             "locator": r[5], "review_state": r[6],
                             "rank": float(r[7])} for r in krows]
    except Exception:
        out["engine"] = "like_fallback"
    if not out["knowledge"]:
        out["fallback"].append("knowledge:like")
        from .knowledge_search import search_knowledge
        k = search_knowledge(conn, query=q, limit=limit)
        records = k.get("records", [])
        if source_ids is not None and records:
            codes = [r.get("code") for r in records if r.get("code")]
            allowed = {r[0] for r in conn.execute(
                """SELECT code FROM knowledge_units
                   WHERE source_id = ANY(%s::uuid[]) AND code = ANY(%s)""",
                (source_ids, codes)).fetchall()} if codes else set()
            records = [r for r in records if r.get("code") in allowed]
        out["knowledge"] = records
    try:
        with conn.transaction():
            srows = conn.execute("""
                SELECT id,title,kind,year,ts_rank(to_tsvector('simple',coalesce(title,'')),
                       websearch_to_tsquery('simple',%s)) AS rank
                FROM sources WHERE deleted_at IS NULL
                  AND to_tsvector('simple',coalesce(title,''))
                      @@ websearch_to_tsquery('simple',%s)%s
                ORDER BY rank DESC, title LIMIT %s
            """, ((q, q, source_ids, limit) if source_ids is not None else (q, q, limit))).fetchall()
        out["sources"] = [{"source_id": str(r[0]), "title": r[1], "kind": r[2],
                           "year": r[3], "rank": float(r[4])} for r in srows]
    except Exception:
        out["engine"] = "like_fallback"
    return out
