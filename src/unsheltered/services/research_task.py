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

EVIDENCE_REVIEW_STATUSES = {"pending_review", "accepted", "rejected", "needs_revision"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _base(out_root: str, research_id: str) -> str:
    from .research import _safe_research_id
    return os.path.join(os.path.abspath(out_root), _safe_research_id(research_id))


def create_workspace(*, out_root: str, research_id: str, title: str,
                     research_question: str, scope: Dict[str, Any],
                     time_range: Dict[str, int], dimensions: List[str],
                     keywords: Optional[List[str]] = None,
                     unit_codes: Optional[List[str]] = None,
                     source_ids: Optional[List[str]] = None,
                     comparison_groups: Optional[List[Dict[str, Any]]] = None,
                     known_missing_years: Optional[List[int]] = None,
                     source_publication_notes: Optional[Dict[str, str]] = None,
                     reprint_unit_codes: Optional[List[str]] = None) -> Dict[str, Any]:
    if not title.strip() or not research_question.strip():
        raise ValueError("title 和 research_question 不能为空")
    if not keywords and not unit_codes:
        raise ValueError("keywords 和 unit_codes 至少提供一个")
    if not dimensions:
        raise ValueError("dimensions 不能为空")
    base = _base(out_root, research_id)
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, "workspace.json")
    existing = _read_json(path)
    if existing is not None:
        if str(existing.get("research_id")) != research_id:
            raise ValueError("workspace research_id 不一致")
        return existing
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


def ensure_evidence_review(out_root: str, research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    pack = _read_json(os.path.join(base, "research_pack.json"))
    if not pack:
        raise ValueError("research_pack.json 不存在：请先生成 Research Pack")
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
            }
        else:
            reviews[eid]["stale"] = eid not in pack_ids
    for eid in reviews:
        if eid not in pack_ids:
            reviews[eid]["stale"] = True
    _write_json(path, doc)
    return doc


def set_evidence_review(out_root: str, research_id: str, *, evidence_id: str,
                        status: str, reviewer: str, reason: str = "") -> Dict[str, Any]:
    if status not in EVIDENCE_REVIEW_STATUSES:
        raise ValueError("非法 Evidence 审核状态：%s" % status)
    if not reviewer.strip():
        raise ValueError("reviewer 不能为空；不得伪造人工审核")
    base = _base(out_root, research_id)
    doc = ensure_evidence_review(out_root, research_id)
    if evidence_id not in doc["reviews"]:
        raise ValueError("evidence_id 不在当前 Research Pack：%s" % evidence_id)
    doc["reviews"][evidence_id].update({
        "human_status": status,
        "reviewer": reviewer,
        "reason": reason,
        "updated_at": _now(),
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

    # 真实数据中的已知缺口/双版本；只提出候选，不判定最终真相。
    ensure("unknown",
           "甘南州2023年州级GDP与三次产业结构在现有资料中缺失，无法确认2022—2025连续州级增长轨迹。",
           [])
    ensure("inference",
           "2024年三次产业结构存在两个口径版本：2024年公报为16.9:17.0:66.1，2025年公报回溯为17.0:17.0:66.0；两者不能合并成单一事实。",
           ["SRC-FACT-GN2024-STRUCT", "SRC-FACT-GN2025-STRUCT"],
           reasoning="同一统计年度在两个公报中出现不同结构比例；需核对统计口径、发布时间和修订关系。",
           uncertainty="high",
           alternative="2025年公报的回溯值可能采用了修订后的口径，而不是2024年公报原始值。")
    ensure("inference",
           "现有资料可给出2022、2024、2025年名义GDP与当年实际增速，但不足以单独证明2022—2025连续实际增长趋势。",
           ["SRC-FACT-GN2022-GDP", "SRC-FACT-GN2024-GDP", "SRC-FACT-GN2025-GDP"],
           reasoning="2023年州级数据缺失，且名义总量、不变价增速、公报发布时间混合；不能直接拼接为连续序列。",
           uncertainty="high",
           alternative="可能存在未获取的2023年统计公报或年鉴，可补全连续序列。")
    _write_json(findings_path, doc)
    return {"added": added, "finding_count": len(findings)}


def run_research_task(conn, *, out_root: str, research_id: str,
                      title: str, research_question: str,
                      scope: Dict[str, Any], time_range: Dict[str, int],
                      dimensions: List[str], keywords: Optional[List[str]] = None,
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
    comparison = build_comparison(conn, out_root=out_root, research_id=research_id)
    findings = ensure_findings(conn, out_root=out_root, research_id=research_id)
    task_findings = add_task_findings(out_root, research_id)
    review = ensure_evidence_review(out_root, research_id)
    brief = build_brief(conn, out_root=out_root, research_id=research_id)
    base = _base(out_root, research_id)
    return {
        "status": "ok",
        "research_id": research_id,
        "test_data": False,
        "workspace": workspace,
        "pack": pack,
        "comparison": comparison,
        "findings": findings,
        "task_findings": task_findings,
        "evidence_review": {
            "path": os.path.join(base, "evidence_review.json"),
            "total": len(review.get("reviews", {})),
            "statuses": _review_counts(review),
        },
        "brief": brief,
        "files": sorted(os.listdir(base)),
        "limitations": [
            "本轮未调用真实 DeepSeek；证据来自现有持久化 ai_extracted 单元，不是新模型提取。",
            "所有 Evidence 人工状态为 pending_review；没有伪造人工审核。",
            "2023 年州级资料缺失；2024 结构存在双版本；结论只到 pending inference/unknown。",
            "未写入 research_reports/claims；成果为文件化 Brief。",
        ],
    }


def _review_counts(doc: Dict[str, Any]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for review in doc.get("reviews", {}).values():
        status = review.get("human_status") or "pending_review"
        counts[status] = counts.get(status, 0) + 1
    return counts
