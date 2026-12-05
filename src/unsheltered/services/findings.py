"""Findings：独立的研究发现对象，关联 Evidence，人工确认，不自动成为事实。"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional

KINDS = {"evidence_lead", "verified_fact", "inference", "unknown", "research_hypothesis"}
STATUSES = {"pending_review", "confirmed", "rejected", "needs_evidence"}


class FindingError(RuntimeError):
    pass


def create_finding(conn, *, research_id: str, statement: str, finding_type: str,
                   project_id: Optional[str] = None,
                   evidence_ids: Optional[Iterable[str]] = None,
                   relation: str = "supports", actor: str = "human",
                   project_source_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    research_id = (research_id or "").strip()
    statement = (statement or "").strip()
    if not research_id:
        raise FindingError("research_id 不能为空")
    if not statement:
        raise FindingError("statement 不能为空")
    if finding_type not in KINDS:
        raise FindingError("非法 finding_type：%s" % finding_type)
    if relation not in ("supports", "refutes", "context"):
        raise FindingError("非法 evidence relation")
    with conn.transaction():
        fid = str(conn.execute(
            """INSERT INTO research_findings
               (research_id,project_id,finding_type,statement,status,created_by)
               VALUES (%s,%s,%s,%s,'pending_review',%s) RETURNING id""",
            (research_id, project_id, finding_type, statement, actor)).fetchone()[0])
        allowed = {str(x) for x in project_source_ids} if project_source_ids else None
        for eid in sorted(set(str(x) for x in (evidence_ids or []))):
            _link_evidence(conn, fid, eid, relation, allowed_source_ids=allowed)
        conn.execute(
            """INSERT INTO finding_revisions
               (finding_id,status,statement,detail)
               VALUES (%s,'pending_review',%s,%s)""",
            (fid, statement, json.dumps({"action": "create", "actor": actor})))
    return finding_detail(conn, fid)


def latest_review(conn, evidence_id: str):
    row = conn.execute(
        """SELECT decision,reviewer,reason,created_at FROM v_evidence_latest_review
           WHERE evidence_id=%s""", (evidence_id,)).fetchone()
    if not row:
        return None
    return {"decision": row[0], "reviewer": row[1], "reason": row[2],
            "created_at": row[3].isoformat() if row[3] else None}


def _link_evidence(conn, finding_id: str, evidence_id: str,
                   relation: str = "supports",
                   allowed_source_ids=None) -> None:
    if relation not in ("supports", "refutes", "context"):
        raise FindingError("非法 evidence relation")
    row = conn.execute("SELECT 1 FROM knowledge_evidence WHERE id=%s", (evidence_id,)).fetchone()
    if not row:
        raise FindingError("Evidence 不存在：%s" % evidence_id)
    review = latest_review(conn, evidence_id)
    if review and review["decision"] == "rejected":
        raise FindingError("已拒绝的 Evidence 不能关联 Finding：%s" % evidence_id)
    if allowed_source_ids is not None:
        source = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                                 JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                                 WHERE e.id=%s""", (evidence_id,)).fetchone()
        if not source or str(source[0]) not in {str(x) for x in allowed_source_ids}:
            raise FindingError("Evidence 不属于当前项目来源：%s" % evidence_id)
    conn.execute(
        """INSERT INTO finding_evidence (finding_id,evidence_id,relation)
           VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
        (finding_id, evidence_id, relation))


def add_evidence(conn, finding_id: str, evidence_id: str,
                 relation: str = "supports", actor: str = "human",
                 project_source_ids=None) -> Dict[str, Any]:
    with conn.transaction():
        row = conn.execute("SELECT status FROM research_findings WHERE id=%s FOR UPDATE",
                           (finding_id,)).fetchone()
        if not row:
            raise FindingError("Finding 不存在")
        if row[0] in ("confirmed", "rejected"):
            raise FindingError("已确认/已拒绝 的 Finding 不能修改证据；请创建修订")
        _link_evidence(conn, finding_id, evidence_id, relation,
                       allowed_source_ids=project_source_ids)
        conn.execute(
            """INSERT INTO finding_revisions
               (finding_id,status,statement,detail)
               SELECT id,status,statement,%s::jsonb FROM research_findings WHERE id=%s""",
            (json.dumps({"action": "add_evidence", "evidence_id": evidence_id,
                         "relation": relation, "actor": actor}), finding_id))
    return finding_detail(conn, finding_id)


def confirm_finding(conn, finding_id: str, *, reviewer: str, human_note: str = "",
                    actor: str = "human") -> Dict[str, Any]:
    reviewer = (reviewer or "").strip()
    human_note = (human_note or "").strip()
    if not reviewer:
        raise FindingError("reviewer 不能为空")
    with conn.transaction():
        row = conn.execute(
            """SELECT research_id,status,finding_type,statement FROM research_findings
               WHERE id=%s FOR UPDATE""", (finding_id,)).fetchone()
        if not row:
            raise FindingError("Finding 不存在")
        if row[1] == "confirmed":
            return finding_detail(conn, finding_id)
        if row[1] not in ("pending_review", "needs_evidence"):
            raise FindingError("当前状态不能确认：%s" % row[1])
        support_rows = conn.execute(
            """SELECT fe.evidence_id FROM finding_evidence fe
               JOIN knowledge_evidence e ON e.id=fe.evidence_id
               WHERE fe.finding_id=%s AND fe.relation='supports'""",
            (finding_id,)).fetchall()
        if not support_rows:
            raise FindingError("Finding 确认必须有 supporting Evidence")
        accepted = [r[0] for r in support_rows
                    if (latest_review(conn, str(r[0])) or {}).get("decision") == "accepted"]
        if not accepted:
            raise FindingError("Finding 的 supporting Evidence 没有 accepted 最新审核")
        if row[2] == "verified_fact" and not human_note:
            raise FindingError("verified_fact 确认必须提供 human_note")
        conn.execute(
            """UPDATE research_findings
               SET status='confirmed', reviewer=%s, human_note=%s, updated_at=now()
               WHERE id=%s""", (reviewer, human_note or None, finding_id))
        conn.execute(
            """INSERT INTO finding_revisions
               (finding_id,status,statement,reviewer,human_note,detail)
               VALUES (%s,'confirmed',%s,%s,%s,%s)""",
            (finding_id, row[3], reviewer, human_note or None,
             json.dumps({"action": "confirm", "actor": actor})))
        conn.execute(
            """INSERT INTO audit_log (actor,action,entity,entity_id,detail)
               VALUES (%s,'finding.confirm','research_findings',%s,%s)""",
            (actor, finding_id, json.dumps({"research_id": row[0], "reviewer": reviewer},
                                           ensure_ascii=False)))
    return finding_detail(conn, finding_id)


def set_status(conn, finding_id: str, status: str, *, reviewer: str,
               reason: str, actor: str = "human") -> Dict[str, Any]:
    if status not in ("needs_evidence", "rejected"):
        raise FindingError("set_status 只支持 needs_evidence / rejected")
    if not reviewer.strip() or not reason.strip():
        raise FindingError("reviewer 与 reason 不能为空")
    with conn.transaction():
        row = conn.execute("SELECT status,statement FROM research_findings WHERE id=%s FOR UPDATE",
                           (finding_id,)).fetchone()
        if not row:
            raise FindingError("Finding 不存在")
        conn.execute("""UPDATE research_findings SET status=%s, reviewer=%s, updated_at=now()
                        WHERE id=%s""", (status, reviewer, finding_id))
        conn.execute("""INSERT INTO finding_revisions
                        (finding_id,status,statement,reviewer,human_note,detail)
                        VALUES (%s,%s,%s,%s,%s,%s)""",
                     (finding_id, status, row[1], reviewer, reason,
                      json.dumps({"action": "status", "reason": reason, "actor": actor})))
    return finding_detail(conn, finding_id)


def revise_finding(conn, finding_id: str, *, statement: str, reviewer: str,
                   reason: str, actor: str = "human",
                   evidence_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    statement = (statement or "").strip()
    if not statement or not reviewer.strip() or not reason.strip():
        raise FindingError("statement/reviewer/reason 不能为空")
    with conn.transaction():
        old = conn.execute(
            """SELECT research_id,project_id,finding_type FROM research_findings
               WHERE id=%s FOR UPDATE""", (finding_id,)).fetchone()
        if not old:
            raise FindingError("Finding 不存在")
        new_id = str(conn.execute(
            """INSERT INTO research_findings
               (research_id,project_id,finding_type,statement,status,created_by,
                supersedes_finding_id)
               VALUES (%s,%s,%s,%s,'pending_review',%s,%s) RETURNING id""",
            (old[0], old[1], old[2], statement, actor, finding_id)).fetchone()[0])
        for eid in sorted(set(str(x) for x in (evidence_ids or []))):
            _link_evidence(conn, new_id, eid)
        conn.execute(
            """INSERT INTO finding_revisions
               (finding_id,status,statement,detail)
               VALUES (%s,'pending_review',%s,%s)""",
            (new_id, statement, json.dumps({"action": "revise", "reason": reason,
                                            "supersedes": finding_id, "actor": actor})))
    return finding_detail(conn, new_id)


def relate_finding(conn, from_id: str, to_id: str, relation: str,
                   note: str = "", actor: str = "human") -> Dict[str, Any]:
    if relation not in ("supports", "contradicts", "refines", "derived_from"):
        raise FindingError("非法 finding relation")
    if from_id == to_id:
        raise FindingError("Finding 关系不能自引用")
    with conn.transaction():
        rid = conn.execute(
            """INSERT INTO finding_relations (from_finding,to_finding,relation,note)
               VALUES (%s,%s,%s,%s) RETURNING id""",
            (from_id, to_id, relation, note or None)).fetchone()[0]
    return {"status": "ok", "relation_id": str(rid), "from": from_id,
            "to": to_id, "relation": relation}


def list_findings(conn, *, research_id: Optional[str] = None,
                  status: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    clauses, params = [], []
    if research_id:
        clauses.append("f.research_id=%s"); params.append(research_id)
    if status:
        if status not in STATUSES:
            raise FindingError("非法 status")
        clauses.append("f.status=%s"); params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        """SELECT f.id,f.research_id,f.project_id,f.finding_type,f.statement,f.status,
                  f.reviewer,f.human_note,f.created_at,f.updated_at,f.supersedes_finding_id,
                  (SELECT count(*) FROM finding_evidence fe WHERE fe.finding_id=f.id),
                  (SELECT count(*) FROM finding_evidence fe WHERE fe.finding_id=f.id
                   AND fe.relation='supports')
           FROM research_findings f%s ORDER BY f.created_at DESC LIMIT %%s""" % where,
        tuple(params + [limit])).fetchall()
    return [{"id": str(r[0]), "research_id": r[1], "project_id": r[2],
             "finding_type": r[3], "statement": r[4], "status": r[5],
             "reviewer": r[6], "human_note": r[7],
             "created_at": r[8].isoformat() if r[8] else None,
             "updated_at": r[9].isoformat() if r[9] else None,
             "supersedes_finding_id": str(r[10]) if r[10] else None,
             "evidence_count": int(r[11]), "supports_count": int(r[12])}
            for r in rows]


def finding_detail(conn, finding_id: str) -> Dict[str, Any]:
    r = conn.execute(
        """SELECT id,research_id,project_id,finding_type,statement,status,reviewer,
                  human_note,reasoning,uncertainty,alternative_explanation,
                  created_at,updated_at,supersedes_finding_id
           FROM research_findings WHERE id=%s""", (finding_id,)).fetchone()
    if not r:
        raise FindingError("Finding 不存在")
    evidences = conn.execute(
        """SELECT fe.evidence_id,fe.relation,e.quote,e.locator,e.chunk_id,e.knowledge_unit_id,
                  s.title,c.document_id,u.source_id
           FROM finding_evidence fe
           JOIN knowledge_evidence e ON e.id=fe.evidence_id
           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           JOIN sources s ON s.id=u.source_id
           JOIN chunks c ON c.id=e.chunk_id
           WHERE fe.finding_id=%s ORDER BY fe.relation, fe.evidence_id""",
        (finding_id,)).fetchall()
    relations = conn.execute(
        """SELECT from_finding,to_finding,relation,note FROM finding_relations
           WHERE from_finding=%s OR to_finding=%s ORDER BY created_at""",
        (finding_id, finding_id)).fetchall()
    revisions = conn.execute(
        """SELECT status,reviewer,human_note,detail,created_at FROM finding_revisions
           WHERE finding_id=%s ORDER BY created_at""", (finding_id,)).fetchall()
    return {
        "id": str(r[0]), "research_id": r[1], "project_id": r[2],
        "finding_type": r[3], "statement": r[4], "status": r[5],
        "reviewer": r[6], "human_note": r[7], "reasoning": r[8],
        "uncertainty": r[9], "alternative_explanation": r[10],
        "created_at": r[11].isoformat() if r[11] else None,
        "updated_at": r[12].isoformat() if r[12] else None,
        "supersedes_finding_id": str(r[13]) if r[13] else None,
        "evidences": [{"evidence_id": str(e[0]), "relation": e[1], "quote": e[2],
                       "locator": e[3], "chunk_id": str(e[4]),
                       "knowledge_unit_id": str(e[5]), "source_title": e[6],
                       "document_id": str(e[7]), "source_id": str(e[8]),
                       "latest_review": latest_review(conn, str(e[0]))} for e in evidences],
        "relations": [{"from": str(x[0]), "to": str(x[1]), "relation": x[2],
                       "note": x[3]} for x in relations],
        "revisions": [{"status": x[0], "reviewer": x[1], "human_note": x[2],
                       "detail": x[3], "created_at": x[4].isoformat() if x[4] else None}
                      for x in revisions],
    }
