"""Formal Project-Source binding (A1). DB table is the security boundary."""
from __future__ import annotations

from typing import Iterable, List, Optional


class ProjectBindingError(RuntimeError):
    pass


def bind_source(conn, project_id: str, source_id: str, actor: str = "system") -> None:
    project_id = (project_id or "").strip()
    if not project_id:
        raise ProjectBindingError("project_id 不能为空")
    with conn.transaction():
        conn.execute("""INSERT INTO project_sources (project_id,source_id,bound_by)
                        VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                     (project_id, source_id, actor))


def unbind_source(conn, project_id: str, source_id: str) -> None:
    with conn.transaction():
        conn.execute("DELETE FROM project_sources WHERE project_id=%s AND source_id=%s",
                     (project_id, source_id))


def source_ids(conn, project_id: str) -> List[str]:
    return [str(r[0]) for r in conn.execute(
        "SELECT source_id FROM project_sources WHERE project_id=%s ORDER BY source_id",
        (project_id,)).fetchall()]


def assert_project(conn, project_id: str) -> None:
    if not project_id:
        raise ProjectBindingError("project_id 不能为空")
    if not conn.execute("SELECT 1 FROM project_sources WHERE project_id=%s LIMIT 1",
                        (project_id,)).fetchone():
        raise ProjectBindingError("项目没有绑定任何 Source：%s" % project_id)


def assert_source(conn, project_id: str, source_id: str) -> None:
    if not project_id:
        raise ProjectBindingError("project_id 不能为空")
    row = conn.execute("""SELECT 1 FROM project_sources
                          WHERE project_id=%s AND source_id=%s""",
                       (project_id, source_id)).fetchone()
    if not row:
        raise ProjectBindingError("Source 未绑定到项目：%s" % source_id)


def assert_evidence(conn, project_id: str, evidence_ids: Iterable[str]) -> None:
    if not project_id:
        raise ProjectBindingError("project_id 不能为空")
    ids = sorted({str(x) for x in evidence_ids if x})
    if not ids:
        return
    rows = conn.execute("""SELECT e.id,u.source_id FROM knowledge_evidence e
                           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                           WHERE e.id=ANY(%s)""", (ids,)).fetchall()
    found = {str(r[0]): str(r[1]) for r in rows}
    if len(found) != len(ids):
        raise ProjectBindingError("Evidence 不存在或归属不完整")
    for eid in ids:
        assert_source(conn, project_id, found[eid])


def assert_finding(conn, project_id: str, finding_id: str,
                   strict_research: bool = False) -> None:
    row = conn.execute("SELECT project_id,research_id FROM research_findings WHERE id=%s",
                       (finding_id,)).fetchone()
    if not row:
        raise ProjectBindingError("Finding 不存在")
    if row[0] != project_id:
        raise ProjectBindingError("Finding 不属于项目")
    if strict_research and row[1] != project_id:
        raise ProjectBindingError("Finding research_id 与 project_id 不一致")


def backfill_project(conn, project: dict, actor: str = "backfill") -> int:
    """Bind source IDs from existing project metadata. Explicit, idempotent."""
    count = 0
    for item in project.get("sources", []) or []:
        sid = item.get("source_id")
        if not sid:
            continue
        bind_source(conn, project["project_id"], sid, actor=actor)
        count += 1
    return count


def backfill_preview(conn, project: dict) -> dict:
    """A1 backfill dry-run：只读，列出项目 JSON 中存在但尚未正式绑定的 Source。"""
    items, bound = [], 0
    for item in project.get("sources", []) or []:
        sid = item.get("source_id")
        if not sid:
            continue
        exists = conn.execute(
            """SELECT 1 FROM project_sources WHERE project_id=%s AND source_id=%s""",
            (project["project_id"], str(sid))).fetchone()
        if exists:
            bound += 1
        items.append({"source_id": str(sid), "title": item.get("title"),
                      "already_bound": bool(exists)})
    return {"project_id": project["project_id"], "items": items,
            "total": len(items), "already_bound": bound,
            "would_bind": len(items) - bound, "dry_run": True}
