"""G2-B-B2-7：知识人工复核工作流。

边界：
- 只修改 knowledge_units 的 review_state/reviewed_by/reviewed_at 与 audit_log；
- 不修改/删除 knowledge_evidence、chunks、documents；
- 不自动审核、不批量审核、不调用模型；
- 审核人/理由/决定全部进入 audit_log，数据库 state_log 继续保留。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .knowledge_search import get_knowledge

STATES = ("draft", "ai_extracted", "reviewed", "approved", "rejected", "needs_evidence")
KINDS = {"concept", "theory", "fact", "case", "opinion", "method"}
DECISIONS = ("confirm", "approve", "reject", "need_evidence")

# decision -> current_state -> target_state
TRANSITIONS = {
    "confirm": {"ai_extracted": "reviewed", "needs_evidence": "reviewed"},
    "approve": {"reviewed": "approved"},
    "reject": {"ai_extracted": "rejected", "reviewed": "rejected",
               "needs_evidence": "rejected"},
    "need_evidence": {"ai_extracted": "needs_evidence", "reviewed": "needs_evidence",
                      "rejected": "needs_evidence"},
}
REASON_REQUIRED = {"reject", "need_evidence"}


class ReviewError(RuntimeError):
    pass


def _unit_by_code(conn, code: str):
    if not isinstance(code, str) or not code.strip():
        raise ReviewError("code 不能为空")
    row = conn.execute(
        """SELECT id, code, kind, statement, review_state,
                  reviewed_by, reviewed_at
           FROM knowledge_units WHERE code=%s AND deleted_at IS NULL""",
        (code.strip(),)).fetchone()
    if row is None:
        raise ReviewError("知识不存在：%s" % code)
    return row


def list_review_queue(conn, state: Optional[str] = "ai_extracted",
                      kind: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
    if state is not None and state not in STATES:
        raise ReviewError("非法 review_state：%s" % state)
    if kind is not None and kind not in KINDS:
        raise ReviewError("非法 kind：%s" % kind)
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 200):
        raise ReviewError("limit 必须是 1–200 的整数")
    clauses = ["u.deleted_at IS NULL"]
    params: List[Any] = []
    if state is not None:
        clauses.append("u.review_state=%s")
        params.append(state)
    if kind is not None:
        clauses.append("u.kind=%s")
        params.append(kind)
    rows = conn.execute("""SELECT u.id,u.code,u.kind,u.statement,u.review_state,
                                  u.reviewed_by,u.reviewed_at,u.source_id,u.locator,
                                  count(e.id) AS evidence_count
                           FROM knowledge_units u
                           LEFT JOIN knowledge_evidence e ON e.knowledge_unit_id=u.id
                           WHERE %s
                           GROUP BY u.id
                           ORDER BY u.code
                           LIMIT %%s""" % " AND ".join(clauses),
                        tuple(params + [limit])).fetchall()
    records = []
    for r in rows:
        records.append({
            "id": str(r[0]), "code": r[1], "kind": r[2], "statement": r[3],
            "review_state": r[4], "reviewed_by": r[5],
            "reviewed_at": r[6].isoformat() if r[6] else None,
            "source_id": str(r[7]), "locator": r[8],
            "evidence_count": int(r[9]),
        })
    return {"status": "ok", "count": len(records), "state": state, "records": records}


def review_history(conn, code: str) -> Dict[str, Any]:
    row = _unit_by_code(conn, code)
    unit_id = row[0]
    rows = conn.execute(
        """SELECT id,at,actor,action,detail FROM audit_log
           WHERE entity='knowledge_units' AND entity_id=%s
             AND action IN ('knowledge.review.decide','review_state_change')
           ORDER BY at,id""", (unit_id,)).fetchall()
    history = [{"id": int(r[0]), "at": r[1].isoformat(), "actor": r[2],
                "action": r[3], "detail": r[4]} for r in rows]
    return {"status": "ok", "code": row[1], "history": history}


def get_review(conn, code: str) -> Dict[str, Any]:
    detail = get_knowledge(conn, code)
    if detail.get("status") != "ok":
        return detail
    history = review_history(conn, code)
    detail["review_history"] = history["history"]
    return detail


def decide_review(conn, code: str, decision: str, reviewer: str,
                  reason: Optional[str] = None, actor: Optional[str] = None) -> Dict[str, Any]:
    if decision not in DECISIONS:
        raise ReviewError("非法决定：%s" % decision)
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise ReviewError("reviewer 不能为空")
    reason = (reason or "").strip() or None
    if decision in REASON_REQUIRED and not reason:
        raise ReviewError("%s 必须提供 reason" % decision)
    row = _unit_by_code(conn, code)
    unit_id, unit_code, _kind, _stmt, before, _old_by, _old_at = row
    target = TRANSITIONS[decision].get(before)
    if target is None:
        raise ReviewError("非法状态转换：%s → %s（decision=%s）"
                          % (before, target if target is not None else "?", decision))
    evidence_rows = conn.execute(
        "SELECT id FROM knowledge_evidence WHERE knowledge_unit_id=%s ORDER BY id",
        (unit_id,)).fetchall()
    evidence_ids = [str(r[0]) for r in evidence_rows]
    with conn.transaction():
        updated = conn.execute(
            """UPDATE knowledge_units
               SET review_state=%s, reviewed_by=%s, reviewed_at=now()
               WHERE id=%s AND review_state=%s
               RETURNING review_state""",
            (target, reviewer, unit_id, before)).fetchone()
        if updated is None:
            raise ReviewError("审核状态已被并发修改：%s" % unit_code)
        detail = {
            "code": unit_code, "decision": decision, "before": before,
            "after": target, "reviewer": reviewer, "reason": reason,
            "evidence_ids": evidence_ids, "evidence_count": len(evidence_ids),
        }
        audit_id = conn.execute(
            """INSERT INTO audit_log (actor,action,entity,entity_id,detail)
               VALUES (%s,'knowledge.review.decide','knowledge_units',%s,%s)
               RETURNING id""",
            (actor or reviewer, unit_id,
             json.dumps(detail, ensure_ascii=False))).fetchone()[0]
    return {"status": "ok", "code": unit_code, "decision": decision,
            "before": before, "after": target, "reviewer": reviewer,
            "reason": reason, "evidence_ids": evidence_ids,
            "evidence_count": len(evidence_ids), "audit_id": int(audit_id)}
