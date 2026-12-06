"""A2: formal Conflict service. DB is the single source of truth."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .project_sources import ProjectBindingError, assert_evidence, assert_finding, assert_project

STATUSES = {"unresolved", "retained", "resolved", "needs_investigation"}
TYPES = {"definition", "period", "unit", "geography", "source_quality",
         "causal_interpretation", "statistical_scope", "value", "other"}
SIDES = {"a", "b", "support", "refute", "context"}


class ConflictError(RuntimeError):
    pass


def _check(project_id, issue, claim_a, claim_b, conflict_type, status):
    if not (project_id or "").strip():
        raise ConflictError("project_id 不能为空")
    if not (issue or "").strip() or not (claim_a or "").strip() or not (claim_b or "").strip():
        raise ConflictError("issue/claim_a/claim_b 不能为空")
    if conflict_type not in TYPES:
        raise ConflictError("非法 conflict_type")
    if status not in STATUSES:
        raise ConflictError("非法 conflict status")


def create_conflict(conn, *, project_id: str, issue: str, claim_a: str, claim_b: str,
                    conflict_type: str = "definition", description: str = "",
                    status: str = "unresolved", resolution: str = "",
                    resolution_reason: str = "", actor: str = "human",
                    legacy_key: Optional[str] = None,
                    evidence: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    _check(project_id, issue, claim_a, claim_b, conflict_type, status)
    if status != "unresolved" and not (resolution_reason or "").strip():
        raise ConflictError("直接创建裁决状态必须提供裁决理由")
    try:
        assert_project(conn, project_id)
    except ProjectBindingError as exc:
        raise ConflictError(str(exc)) from None
    with conn.transaction():
        row = conn.execute("""INSERT INTO conflicts
            (project_id,legacy_key,issue,description,claim_a,claim_b,conflict_type,
             status,resolution,resolution_reason,resolved_by,resolved_at,created_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                    CASE WHEN %s='unresolved' THEN NULL ELSE now() END,%s)
            RETURNING id""",
            (project_id, legacy_key, issue.strip(), description, claim_a, claim_b,
             conflict_type, status, resolution or None, resolution_reason or None,
             actor if status != "unresolved" else None, status, actor)).fetchone()[0]
        cid = str(row)
        conn.execute("""INSERT INTO conflict_history
            (conflict_id,action,from_status,to_status,resolution,reason,reviewer,actor)
            VALUES (%s,'create',NULL,%s,%s,%s,%s,%s)""",
            (cid, status, resolution or None, resolution_reason or None,
             actor if status != "unresolved" else None, actor))
        for item in evidence or []:
            _add_evidence(conn, cid, item["evidence_id"], item.get("side", "a"),
                          item.get("finding_id"), item.get("note", ""), actor,
                          expected_project=project_id)
    return get_conflict(conn, cid, project_id=project_id)


def _add_evidence(conn, conflict_id: str, evidence_id: str, side: str,
                  finding_id: Optional[str], note: str, actor: str,
                  expected_project: Optional[str] = None) -> None:
    if side not in SIDES:
        raise ConflictError("非法 conflict evidence side")
    row = conn.execute("SELECT project_id FROM conflicts WHERE id=%s", (conflict_id,)).fetchone()
    if not row:
        raise ConflictError("Conflict 不存在")
    project_id = row[0]
    if expected_project and expected_project != project_id:
        raise ConflictError("Conflict 项目不一致")
    try:
        assert_evidence(conn, project_id, [evidence_id])
        if finding_id:
            assert_finding(conn, project_id, finding_id)
    except ProjectBindingError as exc:
        raise ConflictError(str(exc)) from None
    source = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                             JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                             WHERE e.id=%s""", (evidence_id,)).fetchone()[0]
    conn.execute("""INSERT INTO conflict_evidence
        (conflict_id,evidence_id,finding_id,source_id,side,note)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (conflict_id, evidence_id, finding_id, source, side, note or None))


def add_conflict_evidence(conn, conflict_id: str, evidence_id: str, *,
                          side: str = "a", finding_id: Optional[str] = None,
                          note: str = "", actor: str = "human",
                          project_id: Optional[str] = None) -> Dict[str, Any]:
    with conn.transaction():
        row = conn.execute("""SELECT project_id,status,version FROM conflicts
                              WHERE id=%s FOR UPDATE""", (conflict_id,)).fetchone()
        if not row:
            raise ConflictError("Conflict 不存在")
        if project_id and row[0] != project_id:
            raise ConflictError("Conflict 不属于项目")
        _add_evidence(conn, conflict_id, evidence_id, side, finding_id, note, actor,
                      expected_project=row[0])
        conn.execute("UPDATE conflicts SET version=version+1,updated_at=now() WHERE id=%s",
                     (conflict_id,))
        conn.execute("""INSERT INTO conflict_history
            (conflict_id,action,from_status,to_status,reviewer,actor,detail)
            VALUES (%s,'add_evidence',%s,%s,%s,%s,%s)""",
            (conflict_id, row[1], row[1], actor, actor,
             json.dumps({"evidence_id": evidence_id, "side": side,
                         "finding_id": finding_id}, ensure_ascii=False)))
    return get_conflict(conn, conflict_id, project_id=project_id)


def remove_conflict_evidence(conn, conflict_id: str, evidence_id: str, *,
                             side: str, actor: str = "human",
                             project_id: Optional[str] = None) -> Dict[str, Any]:
    with conn.transaction():
        row = conn.execute("SELECT project_id,status FROM conflicts WHERE id=%s FOR UPDATE",
                           (conflict_id,)).fetchone()
        if not row:
            raise ConflictError("Conflict 不存在")
        if project_id and row[0] != project_id:
            raise ConflictError("Conflict 不属于项目")
        deleted = conn.execute("""DELETE FROM conflict_evidence
            WHERE conflict_id=%s AND evidence_id=%s AND side=%s RETURNING id""",
            (conflict_id, evidence_id, side)).fetchone()
        if not deleted:
            raise ConflictError("ConflictEvidence 不存在")
        conn.execute("UPDATE conflicts SET version=version+1,updated_at=now() WHERE id=%s",
                     (conflict_id,))
        conn.execute("""INSERT INTO conflict_history
            (conflict_id,action,from_status,to_status,reviewer,actor,detail)
            VALUES (%s,'remove_evidence',%s,%s,%s,%s,%s)""",
            (conflict_id, row[1], row[1], actor, actor,
             json.dumps({"evidence_id": evidence_id, "side": side}, ensure_ascii=False)))
    return get_conflict(conn, conflict_id, project_id=project_id)


def resolve_conflict(conn, conflict_id: str, *, status: str, resolution: str,
                     reason: str, reviewer: str, actor: str = "human",
                     expected_version: Optional[int] = None,
                     project_id: Optional[str] = None) -> Dict[str, Any]:
    if status not in {"resolved", "retained", "needs_investigation"}:
        raise ConflictError("裁决状态非法")
    if not (reviewer or "").strip() or not (reason or "").strip():
        raise ConflictError("reviewer 与 reason 不能为空")
    with conn.transaction():
        row = conn.execute("""SELECT project_id,status,version FROM conflicts
                              WHERE id=%s FOR UPDATE""", (conflict_id,)).fetchone()
        if not row:
            raise ConflictError("Conflict 不存在")
        if project_id and row[0] != project_id:
            raise ConflictError("Conflict 不属于项目")
        if expected_version is not None and int(row[2]) != int(expected_version):
            raise ConflictError("版本冲突：expected %s actual %s" % (expected_version, row[2]))
        if row[1] in ("resolved", "retained") and status != "resolved":
            raise ConflictError("已裁决 Conflict 只能重新打开或改判 resolved")
        conn.execute("""UPDATE conflicts SET status=%s,resolution=%s,resolution_reason=%s,
                        resolved_by=%s,resolved_at=now(),version=version+1,updated_at=now()
                        WHERE id=%s""",
                     (status, resolution or None, reason, reviewer, conflict_id))
        conn.execute("""INSERT INTO conflict_history
            (conflict_id,action,from_status,to_status,resolution,reason,reviewer,actor,detail)
            VALUES (%s,'resolve',%s,%s,%s,%s,%s,%s,%s)""",
            (conflict_id, row[1], status, resolution or None, reason, reviewer, actor,
             json.dumps({"expected_version": expected_version}, ensure_ascii=False)))
    return get_conflict(conn, conflict_id, project_id=project_id)


def reopen_conflict(conn, conflict_id: str, *, reason: str, reviewer: str,
                    actor: str = "human", project_id: Optional[str] = None) -> Dict[str, Any]:
    if not (reason or "").strip() or not (reviewer or "").strip():
        raise ConflictError("reason 与 reviewer 不能为空")
    with conn.transaction():
        row = conn.execute("SELECT project_id,status FROM conflicts WHERE id=%s FOR UPDATE",
                           (conflict_id,)).fetchone()
        if not row:
            raise ConflictError("Conflict 不存在")
        if project_id and row[0] != project_id:
            raise ConflictError("Conflict 不属于项目")
        if row[1] not in ("resolved", "retained"):
            raise ConflictError("只有已裁决 Conflict 可以重新打开")
        conn.execute("""UPDATE conflicts SET status='unresolved',resolution=NULL,
                        resolution_reason=NULL,resolved_by=NULL,resolved_at=NULL,
                        version=version+1,updated_at=now() WHERE id=%s""", (conflict_id,))
        conn.execute("""INSERT INTO conflict_history
            (conflict_id,action,from_status,to_status,reason,reviewer,actor)
            VALUES (%s,'reopen',%s,'unresolved',%s,%s,%s)""",
            (conflict_id, row[1], reason, reviewer, actor))
    return get_conflict(conn, conflict_id, project_id=project_id)


def list_conflicts(conn, project_id: str, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
    clauses, params = ["project_id=%s"], [project_id]
    if status:
        clauses.append("status=%s"); params.append(status)
    rows = conn.execute("""SELECT id,project_id,legacy_key,issue,description,conflict_type,
                                  status,version,created_at,updated_at,resolved_by,resolved_at,
                                  claim_a,claim_b,resolution,resolution_reason
                           FROM conflicts WHERE %s ORDER BY created_at DESC""" % " AND ".join(clauses),
                        tuple(params)).fetchall()
    return [{"id": str(r[0]), "project_id": r[1], "legacy_key": r[2], "issue": r[3],
             "description": r[4], "conflict_type": r[5], "status": r[6],
             "version": r[7], "created_at": r[8].isoformat(),
             "updated_at": r[9].isoformat(), "resolved_by": r[10],
             "resolved_at": r[11].isoformat() if r[11] else None,
             "claim_a": r[12], "claim_b": r[13], "resolution": r[14],
             "resolution_reason": r[15]} for r in rows]


def get_conflict(conn, conflict_id: str, *, project_id: Optional[str] = None) -> Dict[str, Any]:
    r = conn.execute("""SELECT id,project_id,legacy_key,issue,description,claim_a,claim_b,
                               conflict_type,status,resolution,resolution_reason,resolved_by,
                               resolved_at,created_by,created_at,updated_at,version
                        FROM conflicts WHERE id=%s""", (conflict_id,)).fetchone()
    if not r:
        raise ConflictError("Conflict 不存在")
    if project_id and r[1] != project_id:
        raise ConflictError("Conflict 不属于项目")
    ev = conn.execute("""SELECT ce.id,ce.evidence_id,ce.finding_id,ce.source_id,ce.side,ce.note,
                                e.quote,e.locator,s.title,c.document_id,c.id
                         FROM conflict_evidence ce
                         JOIN knowledge_evidence e ON e.id=ce.evidence_id
                         JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                         JOIN sources s ON s.id=u.source_id
                         JOIN chunks c ON c.id=e.chunk_id
                         WHERE ce.conflict_id=%s ORDER BY ce.side,ce.created_at""",
                      (conflict_id,)).fetchall()
    hist = conn.execute("""SELECT action,from_status,to_status,resolution,reason,reviewer,actor,
                                  detail,created_at FROM conflict_history
                           WHERE conflict_id=%s ORDER BY seq""",
                        (conflict_id,)).fetchall()
    return {"id": str(r[0]), "project_id": r[1], "legacy_key": r[2], "issue": r[3],
            "description": r[4], "claim_a": r[5], "claim_b": r[6], "conflict_type": r[7],
            "status": r[8], "resolution": r[9], "resolution_reason": r[10],
            "resolved_by": r[11], "resolved_at": r[12].isoformat() if r[12] else None,
            "created_by": r[13], "created_at": r[14].isoformat(),
            "updated_at": r[15].isoformat(), "version": r[16],
            "evidence": [{"conflict_evidence_id": str(x[0]), "evidence_id": str(x[1]),
                          "finding_id": str(x[2]) if x[2] else None,
                          "source_id": str(x[3]), "side": x[4], "note": x[5],
                          "quote": x[6], "locator": x[7], "source_title": x[8],
                          "document_id": str(x[9]), "chunk_id": str(x[10])} for x in ev],
            "history": [{"action": x[0], "from_status": x[1], "to_status": x[2],
                         "resolution": x[3], "reason": x[4], "reviewer": x[5],
                         "actor": x[6], "detail": x[7],
                         "created_at": x[8].isoformat()} for x in hist]}


def import_legacy_project(conn, project: Dict[str, Any], *, actor: str = "backfill",
                          dry_run: bool = False) -> Dict[str, Any]:
    """Idempotent JSON→DB backfill. Original JSON is left untouched."""
    project_id = project["project_id"]
    created, skipped, failures = 0, 0, []
    for c in project.get("conflicts", []) or []:
        legacy = str(c.get("id") or "")
        try:
            if not legacy:
                raise ConflictError("legacy conflict 缺少 id")
            exists = conn.execute("""SELECT id FROM conflicts
                                     WHERE project_id=%s AND legacy_key=%s""",
                                  (project_id, legacy)).fetchone()
            if exists:
                skipped += 1
                continue
            if dry_run:
                created += 1
                continue
            status = c.get("status") or "unresolved"
            if status == "partially_resolved":
                status = "retained"
            if status == "not_comparable":
                status = "needs_investigation"
            if status not in STATUSES:
                status = "unresolved"
            evidence = []
            for side, key in (("a", "evidence_a_id"), ("b", "evidence_b_id")):
                eid = c.get(key)
                if eid:
                    evidence.append({"evidence_id": str(eid), "side": side})
            created_conflict = create_conflict(
                conn, project_id=project_id, issue=c.get("issue") or "legacy conflict",
                claim_a=c.get("claim_a") or "", claim_b=c.get("claim_b") or "",
                conflict_type=c.get("type") if c.get("type") in TYPES else "other",
                description=c.get("note") or "",
                status=status,
                resolution=c.get("resolution") or "",
                resolution_reason=c.get("resolution_reason") or c.get("note") or "",
                actor=c.get("actor") or actor, legacy_key=legacy, evidence=evidence)
            for h in c.get("history", []) or []:
                conn.execute("""INSERT INTO conflict_history
                    (conflict_id,action,from_status,to_status,resolution,reason,reviewer,actor,detail)
                    VALUES (%s,'status',%s,%s,%s,%s,%s,%s,%s)""",
                    (created_conflict["id"], h.get("from"), h.get("to"),
                     h.get("resolution"), h.get("reason"), h.get("reviewer"),
                     h.get("actor") or actor, json.dumps({"legacy_history": True})))
            created += 1
        except Exception as exc:  # noqa: BLE001
            failures.append({"legacy_id": legacy, "error": "%s: %s" % (type(exc).__name__, exc)})
    return {"project_id": project_id, "created": created, "skipped": skipped,
            "failures": failures, "dry_run": dry_run}
