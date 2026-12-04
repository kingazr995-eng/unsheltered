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
