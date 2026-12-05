"""R4：Findings → Report 快照、影响分析、冲突裁决与论证结构。"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional

from . import projects as proj
from .findings import FindingError, finding_detail
from .project_sources import ProjectBindingError, assert_evidence, assert_finding, source_ids


class ReportBuildError(RuntimeError):
    pass


def _snapshot_hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def parse_report_markdown(markdown: str) -> List[Dict[str, Any]]:
    """Deterministic section/paragraph structure; no Markdown library needed."""
    sections: List[Dict[str, Any]] = []
    current = None
    para: List[str] = []
    def flush_para():
        nonlocal para
        if current is not None and any(x.strip() for x in para):
            text = "\n".join(para).strip()
            current["paragraphs"].append({
                "paragraph_id": "%s-P%d" % (current["section_id"], len(current["paragraphs"]) + 1),
                "text": text,
            })
        para = []
    for line in (markdown or "").splitlines():
        if line.startswith("## ") and not line.startswith("### "):
            flush_para()
            current = {"section_id": "S-%02d" % (len(sections) + 1),
                       "heading": line[3:].strip(), "paragraphs": []}
            sections.append(current)
        elif line.startswith("# ") and not line.startswith("## "):
            flush_para(); current = None
        elif not line.strip():
            flush_para()
        elif current is not None:
            para.append(line)
    flush_para()
    return sections


def compare_report_structures(a: str, b: str) -> Dict[str, Any]:
    sa, sb = parse_report_markdown(a), parse_report_markdown(b)
    ah = [x["heading"] for x in sa]; bh = [x["heading"] for x in sb]
    added_sections = [h for h in bh if h not in ah]
    removed_sections = [h for h in ah if h not in bh]
    changed_sections, changed_paragraphs = [], []
    for sec_a in sa:
        sec_b = next((x for x in sb if x["heading"] == sec_a["heading"]), None)
        if not sec_b:
            continue
        pa = [x["text"] for x in sec_a["paragraphs"]]
        pb = [x["text"] for x in sec_b["paragraphs"]]
        if pa != pb:
            changed_sections.append(sec_a["heading"])
            for i in range(max(len(pa), len(pb))):
                left = pa[i] if i < len(pa) else None
                right = pb[i] if i < len(pb) else None
                if left != right:
                    changed_paragraphs.append({"section": sec_a["heading"],
                                               "paragraph_index": i + 1,
                                               "before": left, "after": right})
    bmap = {x["heading"]: x for x in sb}
    amap = {x["heading"]: x for x in sa}
    for h in added_sections:
        for i, par in enumerate(bmap[h]["paragraphs"], 1):
            if par["text"].strip():
                changed_paragraphs.append({"section": h, "paragraph_index": i,
                                           "before": None, "after": par["text"]})
    for h in removed_sections:
        for i, par in enumerate(amap[h]["paragraphs"], 1):
            if par["text"].strip():
                changed_paragraphs.append({"section": h, "paragraph_index": i,
                                           "before": par["text"], "after": None})
    return {"sections": {"added": added_sections, "removed": removed_sections,
                         "changed": changed_sections},
            "paragraphs": changed_paragraphs,
            "section_count": {"before": len(sa), "after": len(sb)},
            "paragraph_count": {"before": sum(len(x["paragraphs"]) for x in sa),
                                "after": sum(len(x["paragraphs"]) for x in sb)}}


def _finding_snapshot(conn, finding_id: str) -> Dict[str, Any]:
    f = finding_detail(conn, finding_id)
    evidence = []
    for e in f["evidences"]:
        evidence.append({
            "evidence_id": e["evidence_id"], "relation": e["relation"],
            "quote": e["quote"], "source_title": e["source_title"],
            "locator": e["locator"], "document_id": e["document_id"],
            "chunk_id": e["chunk_id"], "knowledge_unit_id": e["knowledge_unit_id"],
            "source_id": e.get("source_id"), "latest_review": e.get("latest_review"),
        })
    payload = {"finding_id": f["id"], "research_id": f["research_id"],
               "finding_type": f["finding_type"], "statement": f["statement"],
               "status": f["status"], "reviewer": f["reviewer"],
               "human_note": f["human_note"], "evidence": evidence,
               "evidence_reviews": [{"evidence_id": e["evidence_id"],
                                     "latest_review": e.get("latest_review")}
                                    for e in f["evidences"]]}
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
        supports = [e for e in snap["evidence"] if e["relation"] == "supports"]
        if not supports:
            raise ReportBuildError("Finding 没有 supporting Evidence：%s" % fid)
        for e in snap["evidence"]:
            decision = (e.get("latest_review") or {}).get("decision")
            if decision == "rejected":
                raise ReportBuildError("Finding 的 Evidence 已被拒绝，报告不能使用：%s" % e["evidence_id"])
        if not any((e.get("latest_review") or {}).get("decision") == "accepted" for e in supports):
            raise ReportBuildError("Finding 没有 accepted supporting Evidence：%s" % fid)
        try:
            assert_finding(conn, project_id, fid)
            assert_evidence(conn, project_id,
                            [e["evidence_id"] for e in snap["evidence"]])
        except ProjectBindingError as exc:
            raise ReportBuildError(str(exc)) from None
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
        for relation, label in (("supports", "支持证据"),
                                ("refutes", "反驳证据"),
                                ("context", "背景证据")):
            subset = [e for e in s["evidence"] if e.get("relation") == relation]
            if relation == "supports" and not subset:
                raise ReportBuildError("Finding 没有 accepted supporting Evidence：%s" % s["finding_id"])
            if not subset:
                continue
            lines += ["", "**%s**" % label]
            for e in subset:
                review = (e.get("latest_review") or {}).get("decision")
                lines += ["", "> %s" % e["quote"], "",
                          "— %s · %s · evidence_id=%s · review=%s" % (
                              e["source_title"], e["locator"], e["evidence_id"], review or "pending")]
        if any(e.get("relation") == "refutes" for e in s["evidence"]):
            lines += ["", "**该 Finding 存在反证，结论不是单边支持。**"]
    lines += ["", "## 冲突与裁决", ""]
    if not conflicts:
        lines += ["- 无"]
    for c in conflicts:
        lines += ["", "### [%s] %s" % (c.get("id"), c.get("issue")),
                  "- claim_a: %s" % c.get("claim_a"),
                  "- claim_b: %s" % c.get("claim_b"),
                  "- type: %s" % c.get("type"),
                  "- status: %s" % c.get("status"),
                  "- source_a: %s" % (c.get("source_a") or ""),
                  "- source_b: %s" % (c.get("source_b") or ""),
                  "- evidence_a: %s" % (c.get("evidence_a_id") or ""),
                  "- evidence_b: %s" % (c.get("evidence_b_id") or ""),
                  "- resolution: %s" % (c.get("resolution") or ""),
                  "- reviewer: %s" % (c.get("resolved_by") or ""),
                  "- reason: %s" % (c.get("resolution_reason") or c.get("note") or "")]
        for h in c.get("history", []):
            lines.append("- history: %s → %s · %s · %s · %s" % (
                h.get("from"), h.get("to"), h.get("resolution"),
                h.get("reviewer"), h.get("reason")))
    lines += ["", "## 限制", "- 报告只使用 confirmed Finding；未审核/拒绝内容不合并。",
              "- 引用由程序从 Evidence 快照生成；无 Evidence 的 Finding 不得进入报告。",
              "- 未解决冲突保留在报告中，不静默消除。"]
    for idx, snap in enumerate(snapshots, 1):
        snap["section_id"] = "F-%02d" % idx
        snap["section_heading"] = snap["statement"]
        snap["paragraph_ids"] = ["F-%02d-P%d" % (idx, j + 1)
                                 for j in range(len(snap["evidence"]) * 2 + 1)]
    markdown = "\n".join(lines) + "\n"
    structured = {
        "kind": "findings_report", "status": "draft", "title": title or p["name"],
        "research_id": research_id, "project_id": project_id,
        "finding_snapshot": snapshots,
        "sections": parse_report_markdown(markdown),
        "conflict_snapshot": conflicts,
        "generated_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(),
        "snapshot_sha256": _snapshot_hash(snapshots),
    }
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
        old_reviews = {x.get("evidence_id"): (x.get("latest_review") or {}).get("decision")
                       for x in old.get("evidence_reviews", [])}
        current_reviews = {x["evidence_id"]: (x.get("latest_review") or {}).get("decision")
                           for x in current.get("evidence_reviews", [])}
        if old_reviews != current_reviews:
            reasons.append("evidence_review_changed")
        if reasons:
            affected.append({"finding_id": fid, "reasons": reasons,
                             "section": old.get("statement"),
                             "section_id": old.get("section_id"),
                             "section_heading": old.get("section_heading"),
                             "paragraph_ids": old.get("paragraph_ids") or [],
                             "successor_finding_id": str(successor[0]) if successor else None})
    return {"project_id": project_id, "version": version,
            "finding_count": len(snapshot), "affected": affected,
            "affected_count": len(affected), "stale": bool(affected),
            "report_snapshot_sha256": structured.get("snapshot_sha256")}


def edit_report_markdown(project_id: str, version: int, *, markdown: str,
                         actor: str = "human", root: Optional[str] = None) -> Dict[str, Any]:
    old = proj.get_report(project_id, version, root)
    if not markdown.strip():
        raise ReportBuildError("报告正文不能为空")
    structured = dict(old.get("structured") or {})
    structured["edited_from"] = int(version)
    structured["manual_edit"] = True
    structured["sections"] = parse_report_markdown(markdown)
    structured["status"] = "draft"
    proj.save_report(project_id, markdown=markdown, structured=structured,
                     actor=actor, root=root)
    return proj.get_project(project_id, root)


def compare_report_versions(project_id: str, a: int, b: int, *,
                            root: Optional[str] = None) -> Dict[str, Any]:
    ra = proj.get_report(project_id, a, root); rb = proj.get_report(project_id, b, root)
    diff = compare_report_structures(ra.get("markdown", ""), rb.get("markdown", ""))
    sa = {x["finding_id"]: x for x in (ra.get("structured") or {}).get("finding_snapshot", [])}
    sb = {x["finding_id"]: x for x in (rb.get("structured") or {}).get("finding_snapshot", [])}
    diff["findings"] = {"added": sorted(set(sb) - set(sa)),
                         "removed": sorted(set(sa) - set(sb)),
                         "changed": sorted(k for k in set(sa) & set(sb)
                                           if sa[k].get("snapshot_hash") != sb[k].get("snapshot_hash"))}
    diff["snapshot_sha256"] = {"a": (ra.get("structured") or {}).get("snapshot_sha256"),
                               "b": (rb.get("structured") or {}).get("snapshot_sha256")}
    return diff


def resolve_conflict(project_id: str, conflict_id: str, *, status: str,
                     resolution: str, reviewer: str, reason: str,
                     actor: str = "human", root: Optional[str] = None) -> Dict[str, Any]:
    if status not in ("resolved", "retained", "needs_investigation", "unresolved"):
        raise ReportBuildError("非法 conflict status")
    if not reviewer.strip() or not reason.strip():
        raise ReportBuildError("reviewer 与 reason 不能为空")
    with proj.mutate_project(project_id, root) as p:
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
        target["resolution_reason"] = reason
        target["resolved_by"] = reviewer
        target["resolved_at"] = history[-1]["at"]
    return target


def add_argument(project_id: str, *, claim: str, finding_ids: List[str],
                 evidence_ids: List[str], parent_id: Optional[str] = None,
                 relation: str = "supports", uncertainty: str = "",
                 root: Optional[str] = None, actor: str = "human",
                 conn=None) -> Dict[str, Any]:
    if not claim.strip():
        raise ReportBuildError("claim 不能为空")
    if relation not in ("supports", "refutes", "premise", "condition", "inference"):
        raise ReportBuildError("非法 argument relation")
    with proj.mutate_project(project_id, root) as p:
        args = p.setdefault("arguments", [])
        if parent_id and not any(a.get("id") == parent_id for a in args):
            raise ReportBuildError("parent argument 不存在")
        _validate_argument(conn, p, project_id, finding_ids, evidence_ids)
        aid = "A-" + hashlib.sha256((claim + str(len(args))).encode()).hexdigest()[:10]
        args.append({
            "id": aid, "claim": claim, "parent_id": parent_id, "relation": relation,
            "finding_ids": sorted(set(str(x) for x in finding_ids)),
            "evidence_ids": sorted(set(str(x) for x in evidence_ids)),
            "uncertainty": uncertainty, "created_at": __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc).isoformat(), "actor": actor,
        })
        return args[-1]


def _validate_argument(conn, p, project_id, finding_ids, evidence_ids):
    if conn is None:
        return
    for fid in finding_ids:
        row = conn.execute("SELECT research_id FROM research_findings WHERE id=%s", (fid,)).fetchone()
        if not row or row[0] != project_id:
            raise ReportBuildError("Argument 关联了跨项目/不存在的 Finding：%s" % fid)
    sids = {str(x.get("source_id")) for x in p.get("sources", []) if x.get("source_id")}
    for eid in evidence_ids:
        row = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                              JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                              WHERE e.id=%s""", (eid,)).fetchone()
        if not row or str(row[0]) not in sids:
            raise ReportBuildError("Argument 关联了跨项目/不存在的 Evidence：%s" % eid)
