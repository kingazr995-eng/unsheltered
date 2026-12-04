"""G2-C-03：研究任务编排。

复用 B1 文件化 Workspace/Pack/Comparison/Findings/Brief；
新增：研究问题维度、证据审核 overlay、任务级 Findings、端到端执行。

边界：
- 只读数据库；不写 Knowledge/Evidence/audit/review_state；
- 人工审核决定只写文件，不冒充数据库审核；
- 未运行真实 DeepSeek 时明确标记。
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .research import (
    ResearchPackError,
    _read_json,
    _write_json,
    build_research_pack,
)
from .research_workflow import (
    add_finding,
    build_brief,
    build_comparison,
    ensure_findings,
)
from .evidence_fidelity import build_fidelity

EVIDENCE_REVIEW_STATUSES = {"pending_review", "accepted", "rejected", "needs_revision"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _base(out_root: str, research_id: str) -> str:
    from .research import _safe_research_id
    return os.path.join(os.path.abspath(out_root), _safe_research_id(research_id))


def create_workspace(*, out_root: str, research_id: str, title: Optional[str] = None,
                     research_question: Optional[str] = None,
                     scope: Optional[Dict[str, Any]] = None,
                     time_range: Optional[Dict[str, int]] = None,
                     dimensions: Optional[List[str]] = None,
                     keywords: Optional[List[str]] = None,
                     unit_codes: Optional[List[str]] = None,
                     source_ids: Optional[List[str]] = None,
                     comparison_groups: Optional[List[Dict[str, Any]]] = None,
                     known_missing_years: Optional[List[int]] = None,
                     source_publication_notes: Optional[Dict[str, str]] = None,
                     reprint_unit_codes: Optional[List[str]] = None) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, "workspace.json")
    existing = _read_json(path)
    if existing is not None:
        if str(existing.get("research_id")) != research_id:
            raise ValueError("workspace research_id 不一致")
        return existing
    if not title or not title.strip() or not research_question or not research_question.strip():
        raise ValueError("新建任务时 title 和 research_question 不能为空")
    if not keywords and not unit_codes:
        raise ValueError("新建任务时 keywords 和 unit_codes 至少提供一个")
    if not dimensions:
        raise ValueError("新建任务时 dimensions 不能为空")
    scope = scope or {}
    time_range = time_range or {}
    workspace = {
        "research_id": research_id,
        "title": title.strip(),
        "research_question": research_question.strip(),
        "geography": str(scope.get("geography") or ""),
        "scope": scope,
        "dimensions": list(dimensions),
        "time_range": time_range,
        "keywords": list(keywords or []),
        "source_ids": list(source_ids or []),
        "unit_codes": list(unit_codes or []),
        "reprint_source_ids": [],
        "reprint_unit_codes": list(reprint_unit_codes or []),
        "known_missing_years": list(known_missing_years or []),
        "source_publication_notes": dict(source_publication_notes or {}),
        "comparison_groups": list(comparison_groups or []),
        "status": "scoping",
        "created_at": _now(),
        "updated_at": _now(),
        "human_notes": "",
        "evidence_extraction": {
            "mode": "existing_persisted_ai_units",
            "real_api_called": False,
            "note": "G2-C-03 复用已有 ai_extracted 单元；未调用真实 DeepSeek",
        },
    }
    _write_json(path, workspace)
    return workspace


def ensure_evidence_review(out_root: str, research_id: str,
                           conn=None) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    pack = _read_json(os.path.join(base, "research_pack.json"))
    if not pack:
        raise ValueError("research_pack.json 不存在：请先生成 Research Pack")
    fidelity = _read_json(os.path.join(base, "evidence_fidelity.json")) or {}
    fidelity_by_id = {r.get("evidence_id"): r for r in fidelity.get("records", [])}
    path = os.path.join(base, "evidence_review.json")
    doc = _read_json(path) or {"research_id": research_id, "reviews": {}}
    reviews = doc.setdefault("reviews", {})
    pack_ids = {str(e.get("evidence_id")) for e in pack.get("evidence", [])}
    for ev in pack.get("evidence", []):
        eid = str(ev.get("evidence_id"))
        if eid not in reviews:
            reviews[eid] = {
                "evidence_id": eid,
                "unit_code": ev.get("unit_code"),
                "model_status": ev.get("review_state") or "ai_extracted",
                "human_status": "pending_review",
                "reviewer": None,
                "reason": "",
                "updated_at": _now(),
                "stale": False,
                "fidelity_status": (fidelity_by_id.get(eid) or {}).get("fidelity_status", "unknown"),
                "fidelity_issues": (fidelity_by_id.get(eid) or {}).get("issues", []),
                "history": [],
            }
        else:
            reviews[eid]["stale"] = eid not in pack_ids
    for eid in reviews:
        if eid not in pack_ids:
            reviews[eid]["stale"] = True
    try:
        from .evidence_store import review_map
        db_reviews = review_map(conn, list(pack_ids)) if conn is not None else {}
    except Exception:
        db_reviews = {}
    for eid, db in db_reviews.items():
        if eid in reviews:
            reviews[eid].update({
                "human_status": db["decision"],
                "reviewer": db.get("reviewer"),
                "reason": db.get("reason") or "",
                "db_review": db,
            })
    _write_json(path, doc)
    return doc


def set_evidence_review(out_root: str, research_id: str, *, evidence_id: str,
                        status: str, reviewer: str, reason: str = "",
                        conn=None) -> Dict[str, Any]:
    if status not in EVIDENCE_REVIEW_STATUSES:
        raise ValueError("非法 Evidence 审核状态：%s" % status)
    if not reviewer.strip():
        raise ValueError("reviewer 不能为空；不得伪造人工审核")
    base = _base(out_root, research_id)
    doc = ensure_evidence_review(out_root, research_id, conn=conn)
    if evidence_id not in doc["reviews"]:
        raise ValueError("evidence_id 不在当前 Research Pack：%s" % evidence_id)
    db_review_id = None
    if conn is not None and status != "pending_review":
        try:
            from .evidence_store import record_review, table_exists
            if table_exists(conn, "evidence_reviews"):
                db_review_id = record_review(
                    conn, evidence_id, status, reviewer, reason)
        except Exception:
            # 文件 overlay 仍保留；DB 失败不得伪造 DB 成功。
            db_review_id = None
    review = doc["reviews"][evidence_id]
    before = review.get("human_status")
    review.setdefault("history", []).append({
        "at": _now(), "before": before, "after": status,
        "reviewer": reviewer, "reason": reason,
    })
    review.update({
        "human_status": status,
        "reviewer": reviewer,
        "reason": reason,
        "updated_at": _now(),
        "db_review_id": db_review_id,
    })
    _write_json(os.path.join(base, "evidence_review.json"), doc)
    return doc["reviews"][evidence_id]


def _evidence_ids_by_unit(pack: Dict[str, Any], code: str) -> List[str]:
    return [str(e.get("evidence_id")) for e in pack.get("evidence", [])
            if e.get("unit_code") == code and e.get("evidence_id")]


def _has_finding(findings: Dict[str, Any], statement: str) -> bool:
    return any(f.get("statement") == statement for f in findings.get("findings", []))


def add_task_findings(out_root: str, research_id: str) -> Dict[str, Any]:
    """加入任务级 inference/unknown；全部 pending，不伪造人工确认。"""
    base = _base(out_root, research_id)
    pack = _read_json(os.path.join(base, "research_pack.json"))
    findings_path = os.path.join(base, "findings.json")
    doc = _read_json(findings_path) or {"research_id": research_id, "findings": []}
    findings = doc.setdefault("findings", [])
    units = {u.get("code"): u for u in pack.get("units", [])}
    added = []

    def ensure(finding_type: str, statement: str, support_codes: List[str],
               reasoning: Optional[str] = None, uncertainty: Optional[str] = None,
               alternative: Optional[str] = None) -> None:
        if support_codes and not any(code in units for code in support_codes):
            return
        if _has_finding(doc, statement):
            return
        evidence_ids = []
        for code in support_codes:
            evidence_ids.extend(_evidence_ids_by_unit(pack, code))
        result = add_finding(
            None, out_root=out_root, research_id=research_id,
            finding_type=finding_type, statement=statement,
            supporting_evidence_ids=evidence_ids,
            reasoning=reasoning, uncertainty=uncertainty,
            alternative_explanation=alternative,
            human_note="G2-C-03 task candidate; pending human review",
        )
        added.append(result["finding"])
        findings.append(result["finding"])

    # 缺年：从 Research Pack 的真实 summary 派生，不绑定特定地区。
    for year in (pack.get("summary", {}).get("missing_years") or []):
        ensure("unknown",
               "缺少 %s 年资料；在该年度证据补齐前，不能确认研究时间范围内的连续趋势。" % year,
               [], reasoning="Research Pack 将该年度列为 missing_year。")

    # 比较候选：从 comparison.json 派生，不硬编码地区或指标。
    comparison = _read_json(os.path.join(base, "comparison.json")) or {}
    for candidate in comparison.get("candidates", []):
        cid = candidate.get("candidate_id") or "unknown"
        codes = list(candidate.get("unit_codes") or [])
        ctype = candidate.get("candidate_type")
        support = [c for c in codes if c in units]
        if not support:
            continue
        if ctype == "same_year_value_difference":
            statement = ("比较候选 %s：同一统计年份的相似陈述存在数值差异；系统只标记候选，"
                         "不判定哪一版本为真。" % cid)
            reasoning = "same_year_value_difference 由同年度、相似表述、不同数值触发。"
        else:
            label = candidate.get("label") or candidate.get("indicator") or cid
            statement = ("比较候选 %s：比较组「%s」包含多个版本/来源，需核对统计口径、"
                         "时间范围与来源关系；系统不把差异自动裁定为冲突。" % (cid, label))
            reasoning = "manually_selected_comparison 或未分类候选；需要人工比较。"
        ensure("inference", statement, support,
               reasoning=reasoning, uncertainty="high",
               alternative="差异可能来自统计口径、发布时间、修订或来源转载，而不是事实矛盾。")
    _write_json(findings_path, doc)
    return {"added": added, "finding_count": len(findings)}


def run_research_task(conn, *, out_root: str, research_id: str,
                      title: Optional[str] = None,
                      research_question: Optional[str] = None,
                      scope: Optional[Dict[str, Any]] = None,
                      time_range: Optional[Dict[str, int]] = None,
                      dimensions: Optional[List[str]] = None,
                      keywords: Optional[List[str]] = None,
                      unit_codes: Optional[List[str]] = None,
                      source_ids: Optional[List[str]] = None,
                      comparison_groups: Optional[List[Dict[str, Any]]] = None,
                      known_missing_years: Optional[List[int]] = None,
                      source_publication_notes: Optional[Dict[str, str]] = None,
                      reprint_unit_codes: Optional[List[str]] = None) -> Dict[str, Any]:
    workspace = create_workspace(
        out_root=out_root, research_id=research_id, title=title,
        research_question=research_question, scope=scope, time_range=time_range,
        dimensions=dimensions, keywords=keywords, unit_codes=unit_codes,
        source_ids=source_ids, comparison_groups=comparison_groups,
        known_missing_years=known_missing_years,
        source_publication_notes=source_publication_notes,
        reprint_unit_codes=reprint_unit_codes)
    pack = build_research_pack(conn, out_root=out_root, research_id=research_id)
    if pack.get("status") != "ok":
        return {"status": "blocked", "stage": "pack", "result": pack,
                "research_id": research_id}
    fidelity = build_fidelity(conn, out_root=out_root, research_id=research_id)
    comparison = build_comparison(conn, out_root=out_root, research_id=research_id)
    findings = ensure_findings(conn, out_root=out_root, research_id=research_id)
    task_findings = add_task_findings(out_root, research_id)
    review = ensure_evidence_review(out_root, research_id, conn=conn)
    brief = build_brief(conn, out_root=out_root, research_id=research_id)
    base = _base(out_root, research_id)
    brief_version_id = None
    try:
        from .evidence_store import persist_brief_version, table_exists
        if table_exists(conn, "research_brief_versions"):
            brief_version_id = persist_brief_version(
                conn, research_id=research_id,
                markdown=open(os.path.join(base, "research_brief.md"), encoding="utf-8").read(),
                structured=brief if isinstance(brief, dict) else {},
                evidence_snapshot={
                    "evidence_reviews": review.get("reviews", {}),
                    "fidelity": fidelity.get("summary", {}),
                },
                actor="research-task")
    except Exception:
        # 文件化 Brief 仍是主产物；数据库快照失败不伪造 DB 成功。
        brief_version_id = None
    return {
        "status": "ok",
        "research_id": research_id,
        "test_data": False,
        "workspace": workspace,
        "pack": pack,
        "fidelity": fidelity["summary"],
        "comparison": comparison,
        "findings": findings,
        "task_findings": task_findings,
        "evidence_review": {
            "path": os.path.join(base, "evidence_review.json"),
            "total": len(review.get("reviews", {})),
            "statuses": _review_counts(review),
        },
        "brief": brief,
        "brief_version_id": brief_version_id,
        "files": sorted(os.listdir(base)),
        "limitations": [
            "本轮未调用真实 DeepSeek；证据来自现有持久化 ai_extracted 单元，不是新模型提取。",
            "所有 Evidence 人工状态为 pending_review；没有伪造人工审核。",
            "2023 年州级资料缺失；2024 结构存在双版本；结论只到 pending inference/unknown。",
            "未写入 research_reports/claims；成果为文件化 Brief。",
        ],
    }



def list_research(out_root: str = "data/research") -> Dict[str, Any]:
    root = os.path.abspath(out_root)
    if not os.path.isdir(root):
        return {"status": "ok", "count": 0, "tasks": []}
    tasks = []
    for name in sorted(os.listdir(root)):
        base = os.path.join(root, name)
        ws = _read_json(os.path.join(base, "workspace.json"))
        if not ws:
            continue
        review = _read_json(os.path.join(base, "evidence_review.json")) or {}
        pack = _read_json(os.path.join(base, "research_pack.json")) or {}
        tasks.append({
            "research_id": ws.get("research_id", name),
            "title": ws.get("title"),
            "status": ws.get("status"),
            "dimensions": ws.get("dimensions", []),
            "units": pack.get("summary", {}).get("unit_count", 0),
            "evidence": pack.get("summary", {}).get("evidence_count", 0),
            "review_statuses": _review_counts(review),
            "has_brief": os.path.exists(os.path.join(base, "research_brief.md")),
        })
    return {"status": "ok", "count": len(tasks), "tasks": tasks}


def task_summary(out_root: str, research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    ws = _read_json(os.path.join(base, "workspace.json"))
    if not ws:
        raise ValueError("research task 不存在：%s" % research_id)
    pack = _read_json(os.path.join(base, "research_pack.json")) or {}
    comparison = _read_json(os.path.join(base, "comparison.json")) or {}
    findings = _read_json(os.path.join(base, "findings.json")) or {}
    review = _read_json(os.path.join(base, "evidence_review.json")) or {}
    brief = _read_json(os.path.join(base, "research_brief.json")) or {}
    return {
        "research_id": research_id,
        "title": ws.get("title"),
        "question": ws.get("research_question"),
        "scope": ws.get("scope"),
        "dimensions": ws.get("dimensions"),
        "status": ws.get("status"),
        "pack": pack.get("summary", {}),
        "comparison_count": len(comparison.get("candidates", [])),
        "findings_count": len(findings.get("findings", [])),
        "review_statuses": _review_counts(review),
        "fidelity": (_read_json(os.path.join(base, "evidence_fidelity.json")) or {}).get("summary", {}),
        "brief_summary": brief.get("summary"),
        "files": sorted(os.listdir(base)),
    }

def _review_counts(doc: Dict[str, Any]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for review in doc.get("reviews", {}).values():
        status = review.get("human_status") or "pending_review"
        counts[status] = counts.get(status, 0) + 1
    return counts
