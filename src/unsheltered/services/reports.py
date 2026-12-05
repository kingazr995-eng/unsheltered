"""A3 unified Report/Version/Section/Paragraph service. DB is authoritative."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from .project_sources import ProjectBindingError, assert_evidence, assert_finding, assert_project

TYPES = {"research", "evidence", "findings", "other"}
STATUSES = {"draft", "in_review", "published", "archived"}
RELATIONS = {"supports", "refutes", "context", "claim", "inference"}
E_RELATIONS = {"supports", "refutes", "context"}


class ReportError(RuntimeError):
    pass


def _canon(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash(value: Any) -> str:
    return hashlib.sha256(_canon(value).encode("utf-8")).hexdigest()


def create_report(conn, *, project_id: str, title: str, report_type: str = "research",
                  actor: str = "human", legacy_key: Optional[str] = None) -> Dict[str, Any]:
    if not (project_id or "").strip() or not (title or "").strip():
        raise ReportError("project_id/title 不能为空")
    if report_type not in TYPES:
        raise ReportError("非法 report_type")
    try:
        assert_project(conn, project_id)
    except ProjectBindingError as exc:
        raise ReportError(str(exc)) from None
    with conn.transaction():
        rid = str(conn.execute("""INSERT INTO reports
                                  (project_id,title,legacy_key,report_type,created_by)
                                  VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                               (project_id, title.strip(), legacy_key, report_type, actor)).fetchone()[0])
    return get_report(conn, rid, project_id=project_id)


def get_report(conn, report_id: str, *, project_id: Optional[str] = None) -> Dict[str, Any]:
    row = conn.execute("""SELECT id,project_id,title,report_type,status,current_version,
                                 created_by,created_at,updated_at,legacy_key FROM reports WHERE id=%s""",
                       (report_id,)).fetchone()
    if not row:
        raise ReportError("Report 不存在")
    if project_id and row[1] != project_id:
        raise ReportError("Report 不属于项目")
    return {"id": str(row[0]), "project_id": row[1], "title": row[2],
            "report_type": row[3], "status": row[4], "current_version": row[5],
            "created_by": row[6], "created_at": row[7].isoformat(),
            "updated_at": row[8].isoformat(), "legacy_key": row[9]}


def list_reports(conn, project_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute("""SELECT id,title,report_type,status,current_version,updated_at
                           FROM reports WHERE project_id=%s ORDER BY updated_at DESC""",
                        (project_id,)).fetchall()
    return [{"id": str(r[0]), "title": r[1], "report_type": r[2], "status": r[3],
             "current_version": r[4], "updated_at": r[5].isoformat()} for r in rows]


def create_version(conn, report_id: str, *, sections: List[Dict[str, Any]],
                   actor: str = "human", change_summary: str = "",
                   status: str = "draft", parent_version_id: Optional[str] = None,
                   conflicts: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    if status not in {"draft", "final", "archived"}:
        raise ReportError("非法 version status")
    if not sections:
        raise ReportError("至少一个章节")
    report = get_report(conn, report_id)
    project_id = report["project_id"]
    try:
        assert_project(conn, project_id)
    except ProjectBindingError as exc:
        raise ReportError(str(exc)) from None
    normalized = []
    all_findings, all_evidence = set(), set()
    for si, sec in enumerate(sections, 1):
        title = (sec.get("title") or "").strip()
        if not title:
            raise ReportError("section title 不能为空")
        paras = []
        for pi, par in enumerate(sec.get("paragraphs") or [], 1):
            body = par.get("body") or par.get("text") or ""
            if not (body or "").strip():
                raise ReportError("paragraph body 不能为空")
            fid = par.get("finding_id")
            eid = par.get("evidence_id")
            rel = par.get("relation")
            if rel and rel not in RELATIONS:
                raise ReportError("非法 paragraph relation")
            if fid:
                all_findings.add(str(fid))
            if eid:
                all_evidence.add(str(eid))
            paras.append({"ordinal": pi, "body": body, "finding_id": str(fid) if fid else None,
                          "evidence_id": str(eid) if eid else None,
                          "relation": rel, "locator": par.get("locator")})
        normalized.append({"ordinal": si, "title": title, "paragraphs": paras})
    try:
        for fid in all_findings:
            assert_finding(conn, project_id, fid)
        assert_evidence(conn, project_id, all_evidence)
    except ProjectBindingError as exc:
        raise ReportError(str(exc)) from None
    with conn.transaction():
        # parent defaults to current version; ensure parent belongs to same report
        if parent_version_id is None and report["current_version"]:
            row = conn.execute("SELECT id FROM report_versions WHERE report_id=%s AND version=%s",
                               (report_id, report["current_version"])).fetchone()
            parent_version_id = str(row[0]) if row else None
        if parent_version_id:
            p = conn.execute("SELECT report_id FROM report_versions WHERE id=%s",
                             (parent_version_id,)).fetchone()
            if not p or str(p[0]) != report_id:
                raise ReportError("parent_version 不属于该 Report")
        version = conn.execute("SELECT coalesce(max(version),0)+1 FROM report_versions WHERE report_id=%s",
                               (report_id,)).fetchone()[0]
        snapshot = {"report_id": report_id, "project_id": project_id,
                    "title": report["title"], "sections": normalized,
                    "conflicts": conflicts or [],
                    "findings": sorted(all_findings), "evidence": sorted(all_evidence)}
        vid = str(conn.execute("""INSERT INTO report_versions
            (report_id,version,snapshot,change_summary,created_by,parent_version_id,status)
            VALUES (%s,%s,%s::jsonb,%s,%s,%s,%s) RETURNING id""",
            (report_id, version, _canon(snapshot), change_summary, actor,
             parent_version_id, status)).fetchone()[0])
        for sec in normalized:
            sid = str(conn.execute("""INSERT INTO report_sections
                (report_version_id,ordinal,title) VALUES (%s,%s,%s) RETURNING id""",
                (vid, sec["ordinal"], sec["title"])).fetchone()[0])
            for par in sec["paragraphs"]:
                conn.execute("""INSERT INTO report_paragraphs
                    (section_id,ordinal,body,finding_id,evidence_id,relation,locator)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (sid, par["ordinal"], par["body"], par["finding_id"],
                     par["evidence_id"], par["relation"], par["locator"]))
        for fid in sorted(all_findings):
            conn.execute("""INSERT INTO report_findings (report_version_id,finding_id,relation)
                            VALUES (%s,%s,'supports') ON CONFLICT DO NOTHING""", (vid, fid))
        for eid in sorted(all_evidence):
            conn.execute("""INSERT INTO report_evidence (report_version_id,evidence_id,relation)
                            VALUES (%s,%s,'supports') ON CONFLICT DO NOTHING""", (vid, eid))
        for c in conflicts or []:
            cid = c.get("conflict_id") or c.get("id")
            if cid:
                role = c.get("role") or "context"
                if role not in {"unresolved", "resolved", "retained", "context"}:
                    role = "context"
                conn.execute("""INSERT INTO report_conflicts (report_version_id,conflict_id,role)
                                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", (vid, cid, role))
        conn.execute("""UPDATE reports SET current_version=%s,status='draft',updated_at=now()
                        WHERE id=%s""", (version, report_id))
    return get_version(conn, vid)


def get_version(conn, version_id: str) -> Dict[str, Any]:
    r = conn.execute("""SELECT id,report_id,version,snapshot,change_summary,created_by,
                               created_at,parent_version_id,status
                        FROM report_versions WHERE id=%s""", (version_id,)).fetchone()
    if not r:
        raise ReportError("ReportVersion 不存在")
    sections = conn.execute("""SELECT id,ordinal,title FROM report_sections
                               WHERE report_version_id=%s ORDER BY ordinal""",
                            (version_id,)).fetchall()
    out_sections = []
    for s in sections:
        paragraphs = conn.execute("""SELECT id,ordinal,body,finding_id,evidence_id,relation,locator
                                     FROM report_paragraphs WHERE section_id=%s ORDER BY ordinal""",
                                  (s[0],)).fetchall()
        out_sections.append({"id": str(s[0]), "ordinal": s[1], "title": s[2],
                             "paragraphs": [{"id": str(p[0]), "ordinal": p[1], "body": p[2],
                                             "finding_id": str(p[3]) if p[3] else None,
                                             "evidence_id": str(p[4]) if p[4] else None,
                                             "relation": p[5], "locator": p[6]} for p in paragraphs]})
    refs_f = conn.execute("SELECT finding_id,relation FROM report_findings WHERE report_version_id=%s",
                          (version_id,)).fetchall()
    refs_e = conn.execute("SELECT evidence_id,finding_id,relation FROM report_evidence WHERE report_version_id=%s",
                          (version_id,)).fetchall()
    refs_c = conn.execute("SELECT conflict_id,role FROM report_conflicts WHERE report_version_id=%s",
                          (version_id,)).fetchall()
    return {"id": str(r[0]), "report_id": str(r[1]), "version": r[2], "snapshot": r[3],
            "change_summary": r[4], "created_by": r[5], "created_at": r[6].isoformat(),
            "parent_version_id": str(r[7]) if r[7] else None, "status": r[8],
            "sections": out_sections,
            "findings": [{"finding_id": str(x[0]), "relation": x[1]} for x in refs_f],
            "evidence": [{"evidence_id": str(x[0]), "finding_id": str(x[1]) if x[1] else None,
                          "relation": x[2]} for x in refs_e],
            "conflicts": [{"conflict_id": str(x[0]), "role": x[1]} for x in refs_c]}


def list_versions(conn, report_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute("""SELECT id,version,change_summary,created_by,created_at,parent_version_id,status
                           FROM report_versions WHERE report_id=%s ORDER BY version""",
                        (report_id,)).fetchall()
    return [{"id": str(r[0]), "version": r[1], "change_summary": r[2], "created_by": r[3],
             "created_at": r[4].isoformat(), "parent_version_id": str(r[5]) if r[5] else None,
             "status": r[6]} for r in rows]


def compare_versions(conn, a_id: str, b_id: str) -> Dict[str, Any]:
    a, b = get_version(conn, a_id), get_version(conn, b_id)
    def sec_map(v):
        return {s["title"]: [p["body"] for p in s["paragraphs"]] for s in v["sections"]}
    am, bm = sec_map(a), sec_map(b)
    added = [x for x in bm if x not in am]; removed = [x for x in am if x not in bm]
    changed_sections, changed_paras = [], []
    for title in set(am) & set(bm):
        if am[title] != bm[title]:
            changed_sections.append(title)
            for i in range(max(len(am[title]), len(bm[title]))):
                x = am[title][i] if i < len(am[title]) else None
                y = bm[title][i] if i < len(bm[title]) else None
                if x != y:
                    changed_paras.append({"section": title, "paragraph": i + 1,
                                          "before": x, "after": y})
    af = {x["finding_id"] for x in a["findings"]}; bf = {x["finding_id"] for x in b["findings"]}
    ae = {x["evidence_id"] for x in a["evidence"]}; be = {x["evidence_id"] for x in b["evidence"]}
    return {"a": a["id"], "b": b["id"], "sections": {"added": added, "removed": removed,
            "changed": changed_sections}, "paragraphs": changed_paras,
            "findings": {"added": sorted(bf - af), "removed": sorted(af - bf)},
            "evidence": {"added": sorted(be - ae), "removed": sorted(ae - be)}}


def restore_version(conn, version_id: str, *, actor: str = "human",
                    change_summary: str = "restore") -> Dict[str, Any]:
    old = get_version(conn, version_id)
    sections = [{"title": s["title"], "paragraphs": [
        {"body": p["body"], "finding_id": p["finding_id"], "evidence_id": p["evidence_id"],
         "relation": p["relation"], "locator": p["locator"]} for p in s["paragraphs"]]}
        for s in old["sections"]]
    return create_version(conn, old["report_id"], sections=sections, actor=actor,
                          change_summary=change_summary,
                          conflicts=[{"conflict_id": c["conflict_id"], "role": c["role"]}
                                     for c in old["conflicts"]])


def impact_analysis(conn, version_id: str) -> Dict[str, Any]:
    v = get_version(conn, version_id)
    affected = []
    for e in v["evidence"]:
        eid = e["evidence_id"]
        row = conn.execute("""SELECT coalesce(r.decision,'pending_review') FROM v_evidence_latest_review r
                              WHERE r.evidence_id=%s""", (eid,)).fetchone()
        decision = row[0] if row else "pending_review"
        if decision != "accepted":
            affected.append({"evidence_id": eid, "reason": "evidence_review_" + decision,
                             "paragraph_ids": [p["id"] for s in v["sections"] for p in s["paragraphs"]
                                               if p["evidence_id"] == eid]})
    for f in v["findings"]:
        fid = f["finding_id"]
        row = conn.execute("SELECT status FROM research_findings WHERE id=%s", (fid,)).fetchone()
        if not row or row[0] != "confirmed":
            affected.append({"finding_id": fid,
                             "reason": "finding_not_confirmed" if row else "finding_missing",
                             "paragraph_ids": [p["id"] for s in v["sections"] for p in s["paragraphs"]
                                               if p["finding_id"] == fid]})
    return {"version_id": version_id, "affected": affected,
            "affected_count": len(affected), "stale": bool(affected)}


def import_legacy_project(conn, project: Dict[str, Any], *, actor: str = "backfill",
                          dry_run: bool = False) -> Dict[str, Any]:
    """JSON report_versions -> formal Report/Version. Original JSON is untouched."""
    project_id = project["project_id"]
    legacy_versions = project.get("report_versions", []) or []
    if not legacy_versions:
        return {"project_id": project_id, "created": 0, "skipped": 0, "failures": [], "dry_run": dry_run}
    key = "legacy-project-reports"
    existing = conn.execute("""SELECT id FROM reports WHERE project_id=%s AND legacy_key=%s""",
                            (project_id, key)).fetchone()
    if existing:
        return {"project_id": project_id, "created": 0, "skipped": len(legacy_versions),
                "failures": [], "dry_run": dry_run}
    if dry_run:
        return {"project_id": project_id, "created": len(legacy_versions), "skipped": 0,
                "failures": [], "dry_run": True}
    import os
    report = create_report(conn, project_id=project_id,
                           title=project.get("name") or project_id,
                           report_type="other", actor=actor, legacy_key=key)
    created, failures = 0, []
    for item in legacy_versions:
        try:
            path = item.get("json_path")
            if not path or not os.path.exists(path):
                raise ReportError("legacy report JSON 缺失")
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
            markdown = old.get("markdown") or ""
            structured = old.get("structured") or {}
            sections = []
            current = None
            for line in markdown.splitlines():
                if line.startswith("## "):
                    current = {"title": line[3:].strip(), "paragraphs": []}
                    sections.append(current)
                elif current is not None and line.strip() and not line.startswith("#"):
                    current["paragraphs"].append({"body": line.strip()})
            if not sections:
                sections = [{"title": "Legacy report", "paragraphs": [{"body": markdown.strip() or "(empty legacy report)"}]}]
            # Only explicit legacy IDs are carried over; no fabricated references.
            conflict_refs = []
            for c in structured.get("conflict_snapshot") or []:
                legacy_id = c.get("id") or c.get("conflict_id")
                if not legacy_id:
                    continue
                mapped = conn.execute("""SELECT id FROM conflicts
                                         WHERE project_id=%s AND legacy_key=%s""",
                                      (project_id, str(legacy_id))).fetchone()
                if mapped:
                    conflict_refs.append({"conflict_id": str(mapped[0]), "role": "context"})
            create_version(conn, report["id"], sections=sections, actor=actor,
                           change_summary="legacy JSON import: %s" % (old.get("version")),
                           conflicts=conflict_refs)
            created += 1
        except Exception as exc:  # noqa: BLE001
            failures.append({"path": item.get("json_path"),
                             "error": "%s: %s" % (type(exc).__name__, exc)})
    return {"project_id": project_id, "created": created, "skipped": 0,
            "failures": failures, "dry_run": False}
