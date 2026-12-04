"""review_items：列出与人工决策（只改复核状态，不改 chunks）。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

ALLOWED = {"accepted", "rejected", "resolved"}


class ReviewError(RuntimeError):
    pass


def list_reviews(conn, document_id: Optional[str] = None,
                 status: Optional[str] = None) -> List[Dict[str, Any]]:
    clauses, params = [], []
    if document_id:
        clauses.append("document_id=%s")
        params.append(document_id)
    if status:
        clauses.append("status=%s")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        """SELECT id, stable_id, document_id, parsing_run_id, page_start, element_type,
                  source_ranges, reason, status, reviewer, reviewed_at, notes, text_preview
           FROM review_items%s ORDER BY page_start, id""" % where, tuple(params)).fetchall()
    return [{"id": str(r[0]), "stable_id": r[1], "document_id": str(r[2]),
             "parsing_run_id": str(r[3]) if r[3] else None, "page": r[4],
             "element_type": r[5], "source_ranges": r[6], "reason": r[7],
             "status": r[8], "reviewer": r[9],
             "reviewed_at": r[10].isoformat() if r[10] else None,
             "notes": r[11], "text_preview": r[12]} for r in rows]


def decide_review(conn, review_id: str, status: str, reviewer: str,
                  notes: Optional[str] = None, actor: str = "cli") -> Dict[str, Any]:
    if status not in ALLOWED:
        raise ReviewError("非法复核状态：%s" % status)
    if not reviewer.strip():
        raise ReviewError("reviewer 不能为空")
    row = conn.execute(
        "SELECT status, stable_id, document_id FROM review_items WHERE id=%s",
        (review_id,)).fetchone()
    if not row:
        raise ReviewError("review_item 不存在：%s" % review_id)
    before = row[0]
    conn.execute(
        """UPDATE review_items SET status=%s, reviewer=%s, reviewed_at=now(), notes=%s
           WHERE id=%s""", (status, reviewer, notes, review_id))
    conn.execute(
        """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
           VALUES (%s, 'review.decide', 'review_items', %s, %s)""",
        (actor, review_id, json.dumps({"before": before, "after": status,
                                       "reviewer": reviewer, "notes": notes},
                                      ensure_ascii=False)))
    return {"id": review_id, "stable_id": row[1], "document_id": str(row[2]),
            "status": status, "reviewer": reviewer}
