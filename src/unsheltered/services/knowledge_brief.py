"""G2-B-B2-6：只读知识证据简报。

用途：把已有 knowledge_units + evidence 组织成带引用的证据包。
边界：
- 只读；不写 knowledge_units/knowledge_evidence/audit_log；
- 不做因果推断、不生成跨源共识、不调用 LLM；
- ai_extracted 一律标注为“待人工复核线索”，不冒充确认事实。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .knowledge_search import get_knowledge, search_knowledge


def build_knowledge_brief(conn, code: Optional[str] = None,
                          kind: Optional[str] = None,
                          query: Optional[str] = None,
                          limit: int = 20) -> Dict[str, Any]:
    search = search_knowledge(conn, code=code, kind=kind, query=query, limit=limit)
    if search["status"] != "ok":
        return search

    findings: List[Dict[str, Any]] = []
    problems: List[str] = []
    review_states: Dict[str, int] = {}
    kinds: Dict[str, int] = {}
    sources = set()
    evidence_total = supports_total = context_total = 0
    excluded_rejected = excluded_draft = 0

    for rec in search["records"]:
        review_states[rec["review_state"]] = review_states.get(rec["review_state"], 0) + 1
    # rejected/draft 默认不进入正常证据简报；也不读取其 evidence/source，避免污染统计。
    for rec in search["records"]:
        if rec["review_state"] == "rejected":
            excluded_rejected += 1
            continue
        if rec["review_state"] == "draft":
            excluded_draft += 1
            continue
        detail = get_knowledge(conn, rec["code"])
        kinds[rec["kind"]] = kinds.get(rec["kind"], 0) + 1
        finding = {
            "code": rec["code"],
            "kind": rec["kind"],
            "statement": rec["statement"],
            "provenance": rec["provenance"],
            "review_state": rec["review_state"],
            "evidence_status": rec["evidence_status"],
            "source_id": rec["source_id"],
            "locator": rec["locator"],
            "cautions": [],
            "evidence": [],
        }
        if detail["status"] != "ok":
            finding["cautions"].append("evidence_unavailable")
            finding["problems"] = detail.get("problems", [])
            problems.extend("%s:%s" % (rec["code"], p) for p in finding["problems"])
            findings.append(finding)
            continue

        review_state = rec["review_state"]
        if review_state == "ai_extracted":
            finding["cautions"].append("unreviewed")
        elif review_state == "needs_evidence":
            finding["cautions"].append("needs_evidence")
        if rec["evidence_status"] != "cross_checked":
            finding["cautions"].append("single_source")
        if rec["supports_count"] == 0:
            finding["cautions"].append("context_only")

        for ev in detail["evidence"]:
            source = ev["source"] or {}
            sources.add(str(rec["source_id"]))
            evidence_total += 1
            if ev["stance"] == "supports":
                supports_total += 1
            elif ev["stance"] == "context":
                context_total += 1
            finding["evidence"].append({
                "stance": ev["stance"],
                "chunk_id": ev["chunk_id"],
                "document_id": ev["chunk"]["document_id"] if ev["chunk"] else None,
                "locator": ev["locator"],
                "quote": ev["quote"],
                "page_start": ev["chunk"]["page_start"] if ev["chunk"] else None,
                "page_end": ev["chunk"]["page_end"] if ev["chunk"] else None,
                "source_title": source.get("title"),
                "source_id": source.get("id"),
            })
        findings.append(finding)

    limitations = [
        "本简报只汇总已持久化知识，不生成新的因果结论或跨源共识。",
        "关键词命中的知识不能证明研究问题已被充分回答。",
    ]
    if any(f["review_state"] == "ai_extracted" for f in findings):
        limitations.append("存在 ai_extracted 知识；它们只是待人工复核线索，不能作为已确认事实引用。")
    if any(f["review_state"] == "needs_evidence" for f in findings):
        limitations.append("存在 needs_evidence 知识；这些条目需补充证据后才能确认。")
    if excluded_rejected or excluded_draft:
        limitations.append(
            "已从正常证据统计中排除 rejected=%d、draft=%d；其 evidence/source 未计入本简报。"
            % (excluded_rejected, excluded_draft))
    if findings and len(sources) <= 1:
        limitations.append("当前结果仅来自单一来源（single source），尚未完成跨来源验证。")
    if any("context_only" in f["cautions"] for f in findings):
        limitations.append("部分条目只有 context evidence，缺少直接 supports 证据。")

    status = "evidence_unavailable" if problems else "ok"
    return {
        "status": status,
        "query": {"code": code, "kind": kind, "query": query, "limit": limit},
        "summary": {
            "unit_count": len(findings),
            "evidence_total": evidence_total,
            "supports_total": supports_total,
            "context_total": context_total,
            "kinds": kinds,
            "review_states": review_states,
            "source_count": len(sources),
            "excluded_rejected": excluded_rejected,
            "excluded_draft": excluded_draft,
            "problems": problems,
        },
        "findings": findings,
        "limitations": limitations,
        "note": "这是证据组织，不是最终研究结论；ai_extracted 条目需人工复核。",
    }


def render_text(brief: Dict[str, Any]) -> str:
    lines = ["# Knowledge Evidence Brief (read-only)", ""]
    q = brief.get("query", {})
    lines.append("查询：code=%s kind=%s query=%s limit=%s"
                 % (q.get("code"), q.get("kind"), q.get("query"), q.get("limit")))
    lines.append("状态：%s" % brief["status"])
    if brief["status"] != "ok":
        return "\n".join(lines)
    s = brief["summary"]
    lines += ["", "## 摘要",
              "- 知识条目：%d" % s["unit_count"],
              "- 证据：%d（supports %d / context %d）"
              % (s["evidence_total"], s["supports_total"], s["context_total"]),
              "- 来源数：%d" % s["source_count"],
              "- 复核状态：%s" % s["review_states"],
              "- 已排除：rejected=%d / draft=%d"
              % (s.get("excluded_rejected", 0), s.get("excluded_draft", 0)),
              "", "## 证据条目"]
    for f in brief["findings"]:
        lines.append("")
        lines.append("### %s · %s · %s" % (f["code"], f["kind"], f["review_state"]))
        lines.append("陈述：%s" % f["statement"])
        if f["cautions"]:
            lines.append("注意：%s" % ", ".join(f["cautions"]))
        for ev in f["evidence"]:
            lines.append("- [%s] locator=%s source=%s page=%s"
                         % (ev["stance"], ev["locator"], ev["source_title"], ev["page_start"]))
            lines.append("  > %s" % (ev["quote"] or "").replace("\n", " "))
    lines += ["", "## 限制"]
    lines += ["- " + x for x in brief["limitations"]]
    lines += ["", "> " + brief["note"]]
    return "\n".join(lines)
