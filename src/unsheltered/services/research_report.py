"""R4：Findings → Report 快照、影响分析、冲突裁决与论证结构。"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional

from . import projects as proj
from .findings import FindingError, finding_detail


class ReportBuildError(RuntimeError):
    pass


def _snapshot_hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _finding_snapshot(conn, finding_id: str) -> Dict[str, Any]:
    f = finding_detail(conn, finding_id)
    evidence = []
    for e in f["evidences"]:
        evidence.append({
            "evidence_id": e["evidence_id"], "relation": e["relation"],
            "quote": e["quote"], "source_title": e["source_title"],
            "locator": e["locator"], "document_id": e["document_id"],
            "chunk_id": e["chunk_id"], "knowledge_unit_id": e["knowledge_unit_id"],
        })
    payload = {"finding_id": f["id"], "research_id": f["research_id"],
               "finding_type": f["finding_type"], "statement": f["statement"],
               "status": f["status"], "reviewer": f["reviewer"],
               "human_note": f["human_note"], "evidence": evidence}
    payload["snapshot_hash"] = _snapshot_hash(payload)
    return payload


def build_findings_report(conn, project_id: str, *, research_id: str,
                          title: str, finding_ids: Iterable[str],
                          actor: str = "human", root: Optional[str] = None) -> Dict[str, Any]:
    p = proj.get_project(project_id, root)
    ids = sorted({str(x) for x in finding_ids if x})
    if not ids:
        raise ReportBuildError("至少选择一个 Finding")
    snapshots = []
    for fid in ids:
        try:
            snap = _finding_snapshot(conn, fid)
        except FindingError as exc:
            raise ReportBuildError(str(exc)) from None
        if snap["status"] != "confirmed":
            raise ReportBuildError("报告只能使用 confirmed Finding：%s" % fid)
        if snap["research_id"] != research_id:
            raise ReportBuildError("Finding 不属于该 research_id：%s" % fid)
        if not any(e["relation"] == "supports" for e in snap["evidence"]):
            raise ReportBuildError("Finding 没有 supporting Evidence：%s" % fid)
        snapshots.append(snap)
    conflicts = [dict(c) for c in p.get("conflicts", [])]
    unresolved = [c for c in conflicts if c.get("status") == "unresolved"]
    lines = ["# " + (title or p["name"]), "", "## 研究问题", p["research_question"], "",
             "## 方法与范围", p.get("method") or "Findings → Evidence → Report", p.get("scope") or "", "",
             "## 已确认 Findings"]
    for s in snapshots:
        lines += ["", "### " + s["statement"], "",
                  "- type: %s" % s["finding_type"],
                  "- status: confirmed",
                  "- reviewer: %s" % (s["reviewer"] or ""),
                  "- human_note: %s" % (s["human_note"] or "")]
        for e in s["evidence"]:
            lines += ["", "> %s" % e["quote"], "",
                      "— %s · %s · evidence_id=%s" % (
                          e["source_title"], e["locator"], e["evidence_id"])]
    lines += ["", "## 未解决冲突", ""]
    lines += ["- [%s] %s：%s ↔ %s（%s）" % (
        c.get("id"), c.get("issue"), c.get("claim_a"), c.get("claim_b"), c.get("status"))
        for c in unresolved] or ["- 无"]
    lines += ["", "## 限制", "- 报告只使用 confirmed Finding；未审核/拒绝内容不合并。",
              "- 引用由程序从 Evidence 快照生成；无 Evidence 的 Finding 不得进入报告。",
              "- 未解决冲突保留在报告中，不静默消除。"]
    structured = {
        "kind": "findings_report", "status": "draft", "title": title or p["name"],
        "research_id": research_id, "project_id": project_id,
        "finding_snapshot": snapshots,
        "conflict_snapshot": conflicts,
        "generated_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(),
        "snapshot_sha256": _snapshot_hash(snapshots),
    }
    markdown = "\n".join(lines) + "\n"
    proj.save_report(project_id, markdown=markdown, structured=structured,
                     actor=actor, root=root)
    version = len(proj.get_project(project_id, root).get("report_versions", []))
    return {"version": version, "markdown": markdown, "structured": structured,
            "finding_ids": ids}


def impact_analysis(conn, project_id: str, version: int, *,
                    root: Optional[str] = None) -> Dict[str, Any]:
    report = proj.get_report(project_id, version, root)
    structured = report.get("structured", {})
    snapshot = structured.get("finding_snapshot") or []
    affected = []
    for old in snapshot:
        fid = old.get("finding_id")
        try:
            current = _finding_snapshot(conn, fid)
        except Exception:
            affected.append({"finding_id": fid, "reason": "missing", "section": old.get("statement")})
            continue
        successor = conn.execute(
            "SELECT id FROM research_findings WHERE supersedes_finding_id=%s",
            (fid,)).fetchone()
        reasons = []
        if current["status"] != old.get("status"):
            reasons.append("status_changed")
        if current["statement"] != old.get("statement"):
            reasons.append("statement_changed")
        if current["snapshot_hash"] != old.get("snapshot_hash"):
            reasons.append("evidence_or_metadata_changed")
        if successor:
            reasons.append("superseded_by_new_revision")
        if reasons:
            affected.append({"finding_id": fid, "reasons": reasons,
                             "section": old.get("statement"),
                             "successor_finding_id": str(successor[0]) if successor else None})
    return {"project_id": project_id, "version": version,
            "finding_count": len(snapshot), "affected": affected,
            "affected_count": len(affected),
            "report_snapshot_sha256": structured.get("snapshot_sha256")}


def resolve_conflict(project_id: str, conflict_id: str, *, status: str,
                     resolution: str, reviewer: str, reason: str,
                     actor: str = "human", root: Optional[str] = None) -> Dict[str, Any]:
    if status not in ("resolved", "retained", "needs_investigation", "unresolved"):
        raise ReportBuildError("非法 conflict status")
    if not reviewer.strip() or not reason.strip():
        raise ReportBuildError("reviewer 与 reason 不能为空")
    p = proj.get_project(project_id, root)
    target = next((c for c in p.get("conflicts", []) if c.get("id") == conflict_id), None)
    if not target:
        raise ReportBuildError("冲突不存在：%s" % conflict_id)
    history = target.setdefault("history", [])
    history.append({"at": __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc).isoformat(),
        "from": target.get("status"), "to": status, "resolution": resolution,
        "reviewer": reviewer, "reason": reason, "actor": actor})
    target["status"] = status
    target["resolution"] = resolution
    target["resolved_by"] = reviewer
    target["resolved_at"] = history[-1]["at"]
    proj.save_project(p, root)
    return target


def add_argument(project_id: str, *, claim: str, finding_ids: List[str],
                 evidence_ids: List[str], parent_id: Optional[str] = None,
                 relation: str = "supports", uncertainty: str = "",
                 root: Optional[str] = None, actor: str = "human") -> Dict[str, Any]:
    if not claim.strip():
        raise ReportBuildError("claim 不能为空")
    if relation not in ("supports", "refutes", "premise", "condition", "inference"):
        raise ReportBuildError("非法 argument relation")
    p = proj.get_project(project_id, root)
    aid = "A-" + hashlib.sha256((claim + str(len(p.get("arguments", [])))).encode()).hexdigest()[:10]
    p.setdefault("arguments", []).append({
        "id": aid, "claim": claim, "parent_id": parent_id, "relation": relation,
        "finding_ids": sorted(set(str(x) for x in finding_ids)),
        "evidence_ids": sorted(set(str(x) for x in evidence_ids)),
        "uncertainty": uncertainty, "created_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(), "actor": actor,
    })
    proj.save_project(p, root)
    return p["arguments"][-1]
