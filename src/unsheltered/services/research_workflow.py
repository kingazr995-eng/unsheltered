"""B1-2：研究工作流（Comparison / Findings / Brief / Workspace）。

全部为文件化 Workspace；只读知识库，不写 knowledge/evidence/audit。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .research import (
    ResearchPackError,
    _write_json,
    _read_json,
    _safe_research_id,
    build_research_pack,
)


class ResearchWorkflowError(ResearchPackError):
    pass


COMPARISON_STATUSES = {
    "unresolved", "confirmed_difference", "same_value", "scope_difference",
    "price_basis_difference", "historical_revision", "publication_version_difference",
    "not_comparable", "missing", "stale", "unknown",
}
FINDING_TYPES = {"evidence_lead", "verified_fact", "inference", "unknown", "research_hypothesis"}
FINDING_STATUSES = {"ai_extracted", "pending_review", "confirmed", "unavailable", "stale"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _base(out_root: str, research_id: str) -> str:
    rid = _safe_research_id(research_id)
    return os.path.join(os.path.abspath(out_root), rid)


def _load_workspace(base: str) -> Dict[str, Any]:
    path = os.path.join(base, "workspace.json")
    value = _read_json(path)
    if value is None:
        raise ResearchWorkflowError("workspace.json 不存在：请先运行 research-pack")
    return value


def _update_workspace(base: str, *, updates: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    path = os.path.join(base, "workspace.json")
    workspace = _load_workspace(base)
    # 只更新生成字段；保留 human_notes 等未知字段
    for key, value in updates.items():
        workspace[key] = value
    history = workspace.get("history")
    if not isinstance(history, list):
        history = []
    history.append({"at": _now(), **event})
    workspace["history"] = history[-200:]
    workspace["updated_at"] = _now()
    _write_json(path, workspace)
    return workspace


def _load_pack(base: str) -> Dict[str, Any]:
    path = os.path.join(base, "research_pack.json")
    pack = _read_json(path)
    if pack is None:
        raise ResearchWorkflowError("research_pack.json 不存在：请先运行 research pack / research-pack")
    if not isinstance(pack.get("units"), list):
        raise ResearchWorkflowError("research_pack.json 缺少 units")
    return pack


def _load_findings(base: str, research_id: str) -> Dict[str, Any]:
    path = os.path.join(base, "findings.json")
    value = _read_json(path)
    if value is None:
        value = {"research_id": research_id, "findings": []}
        _write_json(path, value)
    if not isinstance(value.get("findings"), list):
        raise ResearchWorkflowError("findings.json 的 findings 必须是数组")
    return value


def _pack_evidence(pack: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(e.get("evidence_id")): e for e in pack.get("evidence", [])}


def _pack_units(pack: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(u.get("code")): u for u in pack.get("units", [])}


def _numbers(statement: str) -> List[str]:
    return re.findall(r"\d+(?:\.\d+)?", statement or "")


def _indicator(statement: str) -> str:
    text = re.sub(r"\d+(?:\.\d+)?", "", statement or "")
    text = re.sub(r"^[0-9—\-至到年]+", "", text)
    return text.strip()[:80] or "unknown"


def _stable_id(prefix: str, *parts: Any) -> str:
    raw = "|".join(str(x) for x in parts)
    return "%s-%s" % (prefix, hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16])


def _candidate_from_pack(pair: Dict[str, Any], pack: Dict[str, Any]) -> Dict[str, Any]:
    units = _pack_units(pack)
    codes = [c for c in pair.get("unit_codes", []) if c in units]
    selected = [units[c] for c in codes]
    ev_by_unit = {}
    for ev in pack.get("evidence", []):
        ev_by_unit.setdefault(ev.get("unit_code"), []).append(str(ev.get("evidence_id")))
    evidence_ids = sorted({eid for c in codes for eid in ev_by_unit.get(c, []) if eid})
    source_ids = sorted({str(u.get("source_id")) for u in selected if u.get("source_id")})
    values = [{"unit_code": u["code"], "value": _numbers(u.get("statement", "")),
               "statement": u.get("statement")} for u in selected]
    pair_kind = pair.get("kind")
    if pair_kind == "auto_candidate":
        candidate_type = "same_year_value_difference"
    elif pair_kind == "manual_group":
        candidate_type = "manually_selected_comparison"
    else:
        candidate_type = pair_kind or "unclassified_candidate"
    candidate_id = _stable_id("CMP", candidate_type, codes, evidence_ids)
    return {
        "candidate_id": candidate_id,
        "candidate_type": candidate_type,
        "unit_codes": codes,
        "evidence_ids": evidence_ids,
        "source_ids": source_ids,
        "statistical_year": pair.get("statistical_year"),
        "statistical_years": pair.get("statistical_years") or sorted(
            {u.get("statistical_year") for u in selected if u.get("statistical_year") is not None}),
        "indicator": _indicator(selected[0].get("statement", "")) if selected else "unknown",
        "label": pair.get("label") or (_indicator(selected[0].get("statement", "")) if selected else "unknown"),
        "values": values,
        "reason_for_flag": pair.get("note") or "系统候选差异",
        "resolution_status": "unresolved",
        "human_note": "",
    }


def build_comparison(conn, *, out_root: str = "data/research", research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    workspace = _load_workspace(base)
    pack = _load_pack(base)
    candidates = [_candidate_from_pack(p, pack) for p in pack.get("possible_conflicts", [])]
    review_path = os.path.join(base, "comparison_review.json")
    review_doc = _read_json(review_path) or {"research_id": research_id, "reviews": {}}
    reviews = review_doc.get("reviews") if isinstance(review_doc.get("reviews"), dict) else {}
    evidence_map = _pack_evidence(pack)
    known_candidates = set()
    stale_reviews = []
    for c in candidates:
        cid = c["candidate_id"]
        known_candidates.add(cid)
        missing = [eid for eid in c["evidence_ids"] if eid not in evidence_map]
        if missing:
            c["resolution_status"] = "stale"
            c["reason_for_flag"] = (c["reason_for_flag"] + "；Evidence 缺失：" + ",".join(missing))
        r = reviews.get(cid)
        if isinstance(r, dict):
            c["resolution_status"] = str(r.get("status") or c["resolution_status"])
            c["human_note"] = str(r.get("note") or "")
    for cid in reviews:
        if cid not in known_candidates:
            stale_reviews.append({"candidate_id": cid,
                                  "review": reviews[cid],
                                  "reason": "candidate_not_in_latest_pack"})
    comparison = {
        "version": 1,
        "research_id": research_id,
        "generated_at": _now(),
        "candidates": candidates,
        "stale_reviews": stale_reviews,
        "summary": {
            "candidate_count": len(candidates),
            "unresolved_count": sum(1 for c in candidates if c["resolution_status"] == "unresolved"),
            "stale_count": sum(1 for c in candidates if c["resolution_status"] == "stale"),
        },
    }
    comparison_path = os.path.join(base, "comparison.json")
    _write_json(comparison_path, comparison)
    _update_workspace(base, updates={
        "comparison_ids": [c["candidate_id"] for c in candidates],
        "status": "comparison",
    }, event={"action": "comparison.generate", "output": "comparison.json",
              "version": comparison["version"], "sha256": _file_sha(comparison_path),
              "candidate_count": len(candidates)})
    return {"status": "ok", "research_id": research_id, "out_dir": base,
            "comparison": comparison, "review_file": review_path}


def review_comparison(conn, *, out_root: str = "data/research", research_id: str,
                      candidate_id: str, status: str, note: str,
                      reviewer: str) -> Dict[str, Any]:
    if status not in COMPARISON_STATUSES:
        raise ResearchWorkflowError("非法比较状态：%s" % status)
    if not reviewer.strip():
        raise ResearchWorkflowError("reviewer 不能为空")
    base = _base(out_root, research_id)
    comparison = _read_json(os.path.join(base, "comparison.json"))
    if comparison is None:
        raise ResearchWorkflowError("comparison.json 不存在：请先生成比较")
    ids = {c["candidate_id"] for c in comparison.get("candidates", [])}
    if candidate_id not in ids:
        raise ResearchWorkflowError("candidate_id 不在当前比较中：%s" % candidate_id)
    path = os.path.join(base, "comparison_review.json")
    doc = _read_json(path) or {"research_id": research_id, "reviews": {}}
    doc.setdefault("reviews", {})[candidate_id] = {
        "status": status,
        "note": note,
        "reviewer": reviewer,
        "updated_at": _now(),
    }
    _write_json(path, doc)
    _update_workspace(base, updates={"status": "comparison"},
                      event={"action": "comparison.review", "candidate_id": candidate_id,
                             "status": status})
    return {"status": "ok", "candidate_id": candidate_id, "review": doc["reviews"][candidate_id]}


def _lead_id(unit_code: str, evidence_id: str) -> str:
    return _stable_id("LEAD", unit_code, evidence_id)


def _auto_leads(pack: Dict[str, Any], existing: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id = {str(f.get("finding_id")): f for f in existing}
    leads = []
    units = _pack_units(pack)
    evidence = pack.get("evidence", [])
    for unit in units.values():
        evs = [e for e in evidence if e.get("unit_code") == unit.get("code")]
        if not evs:
            fid = _lead_id(unit.get("code"), "")
            if fid not in by_id:
                leads.append({
                    "finding_id": fid,
                    "research_id": pack["research"]["research_id"],
                    "finding_type": "evidence_lead",
                    "statement": unit.get("statement"),
                    "supporting_evidence_ids": [],
                    "supporting_finding_ids": [],
                    "contradicting_evidence_ids": [],
                    "confidence": "low",
                    "status": "unavailable",
                    "human_note": "",
                    "created_at": _now(),
                    "updated_at": _now(),
                })
            continue
        for ev in evs:
            eid = str(ev.get("evidence_id") or "")
            fid = _lead_id(unit.get("code"), eid)
            if fid in by_id:
                continue
            leads.append({
                "finding_id": fid,
                "research_id": pack["research"]["research_id"],
                "finding_type": "evidence_lead",
                "statement": unit.get("statement"),
                "supporting_evidence_ids": [eid] if eid else [],
                "supporting_finding_ids": [],
                "contradicting_evidence_ids": [],
                "confidence": "low",
                "status": "ai_extracted" if unit.get("review_state") == "ai_extracted" else "pending_review",
                "human_note": "",
                "created_at": _now(),
                "updated_at": _now(),
            })
    return leads


def ensure_findings(conn, *, out_root: str = "data/research", research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    pack = _load_pack(base)
    findings_doc = _load_findings(base, research_id)
    existing = findings_doc["findings"]
    leads = _auto_leads(pack, existing)
    findings_doc["findings"] = existing + leads
    # 标记 evidence 失效的人工/finding 引用，不修改其判断内容
    evidence_map = _pack_evidence(pack)
    for f in findings_doc["findings"]:
        missing = [eid for eid in f.get("supporting_evidence_ids", []) if eid not in evidence_map]
        if missing:
            f["missing_evidence_ids"] = missing
            f["status"] = "stale"
    findings_path = os.path.join(base, "findings.json")
    _write_json(findings_path, findings_doc)
    _update_workspace(base, updates={
        "finding_ids": [f["finding_id"] for f in findings_doc["findings"]],
        "status": "synthesis",
    }, event={"action": "findings.ensure", "count": len(findings_doc["findings"]),
              "sha256": _file_sha(findings_path)})
    return {"status": "ok", "research_id": research_id, "out_dir": base,
            "findings": findings_doc["findings"], "added": len(leads)}


def add_finding(conn, *, out_root: str = "data/research", research_id: str,
                finding_type: str, statement: str, supporting_evidence_ids: List[str],
                confidence: str = "medium", reviewer: Optional[str] = None,
                human_note: str = "", reasoning: Optional[str] = None,
                uncertainty: Optional[str] = None,
                alternative_explanation: Optional[str] = None) -> Dict[str, Any]:
    if finding_type not in FINDING_TYPES - {"evidence_lead"}:
        raise ResearchWorkflowError("非法 finding_type：%s" % finding_type)
    if not statement.strip():
        raise ResearchWorkflowError("statement 不能为空")
    base = _base(out_root, research_id)
    pack = _load_pack(base)
    ev_map = _pack_evidence(pack)
    missing = [eid for eid in supporting_evidence_ids if eid not in ev_map]
    if missing:
        raise ResearchWorkflowError("Evidence 不存在或不属于当前 pack：%s" % ",".join(missing))
    if finding_type == "verified_fact":
        if not supporting_evidence_ids:
            raise ResearchWorkflowError("verified_fact 必须至少有一条 supporting evidence")
        if not reviewer or not reviewer.strip():
            raise ResearchWorkflowError("verified_fact 必须有 reviewer")
        status = "confirmed"
    else:
        status = "pending_review"
    if finding_type == "verified_fact" and not human_note.strip():
        raise ResearchWorkflowError("verified_fact 必须提供 human_note")
    if finding_type == "inference" and not (reasoning and uncertainty and alternative_explanation):
        raise ResearchWorkflowError("inference 必须提供 reasoning、uncertainty 和 alternative_explanation")
    doc = _load_findings(base, research_id)
    finding = {
        "finding_id": str(uuid.uuid4()),
        "research_id": research_id,
        "finding_type": finding_type,
        "statement": statement.strip(),
        "supporting_evidence_ids": list(supporting_evidence_ids),
        "supporting_finding_ids": [],
        "contradicting_evidence_ids": [],
        "confidence": confidence,
        "status": status,
        "human_note": human_note,
        "reviewer": reviewer,
        "reasoning": reasoning,
        "uncertainty": uncertainty,
        "alternative_explanation": alternative_explanation,
        "created_at": _now(),
        "updated_at": _now(),
    }
    doc["findings"].append(finding)
    findings_path = os.path.join(base, "findings.json")
    _write_json(findings_path, doc)
    _update_workspace(base, updates={
        "status": "synthesis",
        "finding_ids": [f["finding_id"] for f in doc["findings"]],
    }, event={"action": "finding.add", "finding_id": finding["finding_id"],
              "finding_type": finding_type, "sha256": _file_sha(findings_path)})
    return {"status": "ok", "finding": finding}


def _cite(ev: Dict[str, Any]) -> str:
    return "[%s|%s]" % (ev.get("unit_code"), ev.get("evidence_id"))


def build_brief(conn, *, out_root: str = "data/research", research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    pack = _load_pack(base)
    workspace = _load_workspace(base)
    comparison = _read_json(os.path.join(base, "comparison.json")) or {"candidates": []}
    findings_doc = _load_findings(base, research_id)
    findings = findings_doc.get("findings", [])
    ev_map = _pack_evidence(pack)
    review_doc = _read_json(os.path.join(base, "evidence_review.json")) or {}
    evidence_reviews = review_doc.get("reviews") if isinstance(review_doc.get("reviews"), dict) else {}
    fidelity_doc = _read_json(os.path.join(base, "evidence_fidelity.json")) or {}
    fidelity_by_id = {r.get("evidence_id"): r for r in fidelity_doc.get("records", [])}
    try:
        from .evidence_store import review_map
        evidence_ids = [str(e.get("evidence_id")) for e in pack.get("evidence", [])]
        db_reviews = review_map(conn, evidence_ids)
    except Exception:
        db_reviews = {}
    for eid, db in db_reviews.items():
        cur = evidence_reviews.setdefault(eid, {
            "evidence_id": eid, "model_status": "ai_extracted",
            "human_status": "pending_review", "reviewer": None, "reason": "",
        })
        cur.update({"human_status": db["decision"], "reviewer": db.get("reviewer"),
                    "reason": db.get("reason") or "", "db_review": db})
    verified = [f for f in findings if f.get("finding_type") == "verified_fact" and f.get("status") == "confirmed"]
    leads = [f for f in findings if f.get("finding_type") == "evidence_lead"]
    inferences = [f for f in findings if f.get("finding_type") == "inference"]
    unknowns = [f for f in findings if f.get("finding_type") == "unknown"]
    hypotheses = [f for f in findings if f.get("finding_type") == "research_hypothesis"]
    citations = []
    seen = set()
    for ev in pack.get("evidence", []):
        key = ev.get("evidence_id")
        if key in seen:
            continue
        seen.add(key)
        citations.append({
            "unit_code": ev.get("unit_code"), "evidence_id": ev.get("evidence_id"),
            "source_id": ev.get("source_id"), "source_title": ev.get("source_title"),
            "document_id": ev.get("document_id"), "chunk_id": ev.get("chunk_id"),
            "locator": ev.get("locator"), "quote": ev.get("quote"),
            "review_state": ev.get("review_state"), "source_reprint": ev.get("source_reprint"),
            "evidence_review": evidence_reviews.get(str(ev.get("evidence_id")), {
                "human_status": "pending_review", "reviewer": None, "reason": "",
            }),
            "fidelity": fidelity_by_id.get(str(ev.get("evidence_id")), {
                "fidelity_status": "unknown", "issues": [],
            }),
        })
    brief = {
        "version": 1,
        "research_id": research_id,
        "generated_at": _now(),
        "research": workspace,
        "summary": pack.get("summary", {}),
        "sources": pack.get("sources", []),
        "comparison": comparison,
        "verified_facts": verified,
        "evidence_leads": leads,
        "inferences": inferences,
        "unknowns": unknowns,
        "hypotheses": hypotheses,
        "citations": citations,
        "evidence_reviews": evidence_reviews,
        "evidence_fidelity": fidelity_doc.get("summary", {}),
        "warnings": pack.get("warnings", []),
    }
    _write_json(os.path.join(base, "research_brief.json"), brief)
    lines = [
        "# %s" % workspace.get("title", research_id),
        "",
        "> 自动生成的研究初稿；不构成人工确认结论。",
        "",
        "## 1. 研究问题",
        "",
        workspace.get("research_question", ""),
        "",
        "## 2. 研究范围",
        "",
        "地理范围：%s；时间范围：%s。" % (
            workspace.get("geography", ""), workspace.get("time_range")),
        "",
        "## 3. 数据与资料来源",
        "",
    ]
    for s in pack.get("sources", []):
        lines.append("- %s（%s，year=%s，published_at=%s，source_id=%s）" % (
            s.get("source_title"), s.get("publisher"), s.get("statistical_year"),
            s.get("published_at"), s.get("source_id")))
    lines += ["", "## 4. 主要数据", ""]
    for u in pack.get("units", []):
        lines.append("- %s：%s（%s，%s）" % (
            u.get("code"), u.get("statement"), u.get("source_title"), u.get("statistical_year")))
    lines += ["", "## 5. 历史变化", ""]
    years = sorted({u.get("statistical_year") for u in pack.get("units", [])
                    if u.get("statistical_year") is not None})
    lines.append("- 已覆盖统计年度：%s" % (years or "unknown"))
    lines.append("- 缺失年份：%s" % (pack.get("summary", {}).get("missing_years") or "none"))
    lines += ["", "## 6. 跨来源比较", ""]
    for c in comparison.get("candidates", []):
        lines.append("- %s：%s；状态=%s；%s" % (
            c.get("candidate_id"), c.get("indicator"), c.get("resolution_status"),
            c.get("reason_for_flag")))
    lines += ["", "## 7. 已人工确认事实", ""]
    if verified:
        for f in verified:
            refs = " ".join(_cite(ev_map[eid]) for eid in f.get("supporting_evidence_ids", [])
                            if eid in ev_map)
            lines.append("- %s %s（reviewer=%s）" % (f["statement"], refs, f.get("reviewer")))
    else:
        lines.append("- 当前没有人工确认事实。")
    lines += ["", "## 8. 待复核事实线索", ""]
    for f in leads:
        refs = " ".join(_cite(ev_map[eid]) for eid in f.get("supporting_evidence_ids", [])
                        if eid in ev_map)
        fids = [fidelity_by_id.get(str(eid), {}).get("fidelity_status", "unknown")
                for eid in f.get("supporting_evidence_ids", [])]
        lines.append("- %s %s [fidelity=%s]" % (
            f.get("statement"), refs, ",".join(fids) if fids else "unknown"))
    lines += ["", "### Evidence 审核状态", ""]
    if evidence_reviews:
        for eid, review in evidence_reviews.items():
            lines.append("- evidence=%s · model=%s · human=%s · reviewer=%s · reason=%s" % (
                eid, review.get("model_status"), review.get("human_status"),
                review.get("reviewer"), review.get("reason") or ""))
    else:
        lines.append("- 未建立 Evidence 审核 overlay；所有候选按待复核处理。")
    lines += ["", "### Evidence 引用忠实性", ""]
    fs = fidelity_doc.get("summary", {}) if fidelity_doc else {}
    if fs:
        lines.append("- total=%s · direct=%s · derived=%s · unsupported=%s · unavailable=%s · reprint=%s" % (
            fs.get("total"), fs.get("direct"), fs.get("derived"),
            fs.get("unsupported"), fs.get("unavailable"), fs.get("source_reprint")))
        for r in fidelity_doc.get("records", []):
            if r.get("fidelity_status") != "direct":
                lines.append("- evidence=%s · %s · issues=%s · derived=%s" % (
                    r.get("evidence_id"), r.get("fidelity_status"),
                    r.get("issues"), r.get("derived_values")))
    else:
        lines.append("- 未建立引用忠实性审计；不能把 Evidence 数字当作已核验。")
    lines += ["", "## 9. 研究推断", ""]
    if inferences:
        for f in inferences:
            refs = " ".join(_cite(ev_map[eid]) for eid in f.get("supporting_evidence_ids", [])
                            if eid in ev_map)
            lines.append("- %s %s（不确定性：%s；替代解释：%s；推理：%s）" % (
                f.get("statement"), refs, f.get("uncertainty"),
                f.get("alternative_explanation"), f.get("reasoning")))
    else:
        lines.append("- 当前没有人工研究推断。")
    lines += ["", "## 10. 未知与数据缺口", ""]
    if unknowns:
        for f in unknowns:
            lines.append("- %s" % f.get("statement"))
    else:
        lines.append("- 当前没有已登记的未知事项。")
    if pack.get("summary", {}).get("missing_years"):
        lines.append("- 数据缺口年份：%s" % pack["summary"]["missing_years"])
    lines += ["", "## 11. 主要风险和限制", ""]
    for w in pack.get("warnings", []):
        if w.get("warning") in ("missing_year", "source_reprint", "single_source") or w.get("scope") == "comparison":
            lines.append("- %s" % json.dumps(w, ensure_ascii=False))
    lines += ["", "## 12. 初步结论", ""]
    lines.append("- 本报告是自动证据组织初稿；没有人工确认事实时，不能把 ai_extracted 内容当作已核实事实。")
    lines += ["", "## 13. Evidence 引用索引", ""]
    for c in citations:
        lines.append("- %s | evidence=%s | source=%s | doc=%s | chunk=%s | %s | %s" % (
            c["unit_code"], c["evidence_id"], c["source_id"], c["document_id"],
            c["chunk_id"], c["locator"], c["quote"]))
    _atomic_write_text(os.path.join(base, "research_brief.md"), "\n".join(lines) + "\n")
    _update_workspace(base, updates={
        "status": "brief_ready",
        "report_refs": ["research_brief.md", "research_brief.json"],
    }, event={"action": "brief.generate", "output": "research_brief.md",
              "sha256": _file_sha(os.path.join(base, "research_brief.md")),
              "json_sha256": _file_sha(os.path.join(base, "research_brief.json")),
              "verified_fact_count": len(verified), "lead_count": len(leads)})
    return {"status": "ok", "research_id": research_id, "out_dir": base,
            "files": [os.path.join(base, "research_brief.md"),
                      os.path.join(base, "research_brief.json")],
            "summary": {"verified_facts": len(verified), "evidence_leads": len(leads),
                        "inferences": len(inferences), "unknowns": len(unknowns),
                        "citations": len(citations)}}


def _atomic_write_text(path: str, content: str) -> None:
    from .research import _atomic_write
    _atomic_write(path, content)


def show_research(conn, *, out_root: str = "data/research", research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    workspace = _load_workspace(base)
    pack = _read_json(os.path.join(base, "research_pack.json")) or {}
    comparison = _read_json(os.path.join(base, "comparison.json")) or {}
    findings = _read_json(os.path.join(base, "findings.json")) or {}
    return {
        "status": "ok",
        "research_id": research_id,
        "workspace": workspace,
        "summary": pack.get("summary", {}),
        "files": sorted(os.listdir(base)),
        "comparison_count": len(comparison.get("candidates", [])),
        "finding_count": len(findings.get("findings", [])),
    }


def history_research(conn, *, out_root: str = "data/research", research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    workspace = _load_workspace(base)
    return {"status": "ok", "research_id": research_id,
            "history": workspace.get("history", [])}
