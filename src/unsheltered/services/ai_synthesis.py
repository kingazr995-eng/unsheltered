"""AI Research Synthesis: DeepSeek drafts a report from reviewed evidence.

This is separate from the deterministic report builder. It never upgrades
evidence/finding status, never invents IDs, and rejects citations that do not
belong to the project. A real call requires the normal audit/budget Gateway.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional

from .evidence_extract import build_gateway
from .findings import finding_detail, list_findings
from .project_sources import assert_evidence, assert_project
from .reports import create_report, create_version, get_report

PROMPT_VERSION = "research-synthesis-v1"
SYSTEM_PROMPT = """你是 UNSHELTERED 的研究综合器。你只能使用用户提供的、已经过人工审核的 Evidence 和 confirmed Findings。
不得编造来源、引用、页码、数据或结论。必须区分事实、解释、推断和不确定性。
返回严格 JSON，不要 Markdown 代码围栏：
{
  "summary": "执行摘要，<=800字",
  "sections": [
    {"title": "章节标题", "paragraphs": [
      {"body": "段落正文", "finding_ids": ["..."], "evidence_ids": ["..."],
       "relation": "claim|inference|context|supports|refutes"}
    ]}
  ],
  "limitations": ["..."],
  "further_questions": ["..."]
}
每个事实性段落必须引用输入中存在的 evidence_id 或 finding_id；不确定的内容用 relation=inference。
不要返回任何输入中不存在的 ID。"""


class SynthesisError(RuntimeError):
    pass


def _evidence_rows(conn, project_id: str, finding_ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    ids = list(finding_ids or [])
    rows = []
    for f in list_findings(conn, project_id=project_id, limit=1000):
        if ids and f["id"] not in ids:
            continue
        if f["status"] != "confirmed":
            continue
        d = finding_detail(conn, f["id"], project_id=project_id)
        accepted = []
        for e in d["evidences"]:
            review = e.get("latest_review") or {}
            if review.get("decision") != "accepted":
                continue
            accepted.append({"evidence_id": e["evidence_id"], "quote": e["quote"],
                             "locator": e.get("locator"), "source_title": e.get("source_title"),
                             "source_id": e.get("source_id"), "relation": e.get("relation"),
                             "review": "accepted"})
        if accepted:
            rows.append({"finding_id": d["id"], "statement": d["statement"],
                         "finding_type": d["finding_type"], "evidences": accepted})
    return rows


def build_input(conn, project_id: str, finding_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    assert_project(conn, project_id)
    findings = _evidence_rows(conn, project_id, finding_ids)
    if not findings:
        raise SynthesisError("没有 confirmed Finding 可供 AI 综合")
    source_ids = sorted({e.get("source_id") for f in findings for e in f["evidences"]
                         if e.get("source_id")})
    return {"project_id": project_id, "findings": findings, "source_ids": source_ids}


def _prompt(data: Dict[str, Any]) -> str:
    return json.dumps({"project_id": data["project_id"], "confirmed_findings": data["findings"]},
                      ensure_ascii=False, separators=(",", ":"))


def validate_output(obj: Any, data: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        raise SynthesisError("AI 输出不是 JSON object")
    summary = (obj.get("summary") or "").strip()
    if not summary:
        raise SynthesisError("AI 输出缺少 summary")
    known_f = {f["finding_id"] for f in data["findings"]}
    known_e = {e["evidence_id"]: e.get("relation") for f in data["findings"]
               for e in f["evidences"]}
    sections = obj.get("sections")
    if not isinstance(sections, list) or not sections:
        raise SynthesisError("AI 输出缺少 sections")
    out_sections = []
    for sec in sections:
        if not isinstance(sec, dict) or not (sec.get("title") or "").strip():
            raise SynthesisError("section 非法")
        paras = []
        for p in sec.get("paragraphs") or []:
            if not isinstance(p, dict) or not (p.get("body") or "").strip():
                raise SynthesisError("paragraph 非法")
            fid = p.get("finding_ids") or []
            eid = p.get("evidence_ids") or []
            if not isinstance(fid, list) or not isinstance(eid, list):
                raise SynthesisError("引用字段必须是数组")
            if any(x not in known_f for x in fid) or any(x not in known_e for x in eid):
                raise SynthesisError("AI 引用了不存在或不属于本项目的 ID")
            rel = p.get("relation") or ("claim" if fid or eid else "inference")
            if rel not in {"claim", "inference", "context", "supports", "refutes"}:
                raise SynthesisError("非法 relation")
            # Only an explicit supports/refutes claim must match the evidence
            # relation. "claim", "context" and "inference" are presentation
            # relations and may legitimately use an accepted evidence item.
            if rel in {"supports", "refutes"}:
                for x in eid:
                    if known_e[x] != rel:
                        raise SynthesisError("报告 relation 与 Evidence 关系不一致")
            paras.append({"body": p["body"].strip(), "finding_ids": fid,
                          "evidence_ids": eid, "relation": rel})
        out_sections.append({"title": sec["title"].strip(), "paragraphs": paras})
    return {"summary": summary, "sections": out_sections,
            "limitations": [str(x) for x in (obj.get("limitations") or [])],
            "further_questions": [str(x) for x in (obj.get("further_questions") or [])]}


def persist_validated(conn, *, project_id: str, title: str, output: Any,
                      finding_ids: Optional[Iterable[str]] = None,
                      actor: str = "ai-synthesis", report_id: Optional[str] = None,
                      change_summary: str = "") -> Dict[str, Any]:
    """Persist an already validated AI output without making another paid call."""
    data = build_input(conn, project_id, finding_ids)
    validated = validate_output(output, data)
    if report_id is None:
        report = create_report(conn, project_id=project_id, title=title, actor=actor,
                               report_type="research")
        report_id = report["id"]
    quote_by_id = {e["evidence_id"]: e for f in data["findings"] for e in f["evidences"]}
    expanded_sections = []
    for sec in validated["sections"]:
        out_paras = []
        for par in sec["paragraphs"]:
            fids = par.get("finding_ids") or ([par["finding_id"]] if par.get("finding_id") else [])
            eids = par.get("evidence_ids") or ([par["evidence_id"]] if par.get("evidence_id") else [])
            first = (fids[0] if fids else None, eids[0] if eids else None)
            out_paras.append({"body": par["body"],
                              "finding_id": first[0], "evidence_id": first[1],
                              "relation": par.get("relation"),
                              "locator": quote_by_id.get(first[1], {}).get("locator")})
            for eid in eids[1:]:
                e = quote_by_id.get(eid, {})
                out_paras.append({"body": "补充引用证据：%s — %s（%s）" % (
                    e.get("quote", ""), e.get("source_title", ""), e.get("locator", "")),
                    "finding_id": fids[0] if fids else None, "evidence_id": eid,
                    "relation": "context", "locator": e.get("locator")})
            for fid in fids[1:]:
                out_paras.append({"body": "补充 Finding 引用：%s" % fid,
                                  "finding_id": fid, "evidence_id": None,
                                  "relation": "context"})
        expanded_sections.append({"title": sec["title"], "paragraphs": out_paras})
    sections = [{"title": "AI 执行摘要", "paragraphs": [{"body": validated["summary"],
                "relation": "inference"}]}] + expanded_sections
    if validated["limitations"]:
        sections.append({"title": "AI 识别的研究限制",
                         "paragraphs": [{"body": x, "relation": "inference"}
                                        for x in validated["limitations"]]})
    if validated["further_questions"]:
        sections.append({"title": "进一步研究问题",
                         "paragraphs": [{"body": x, "relation": "inference"}
                                        for x in validated["further_questions"]]})
    version = create_version(conn, report_id, sections=sections, actor=actor,
                             change_summary=change_summary or "validated AI synthesis")
    return {"status": "ok", "report_id": report_id, "version_id": version["id"],
            "version": version["version"], "sections": len(sections)}


def synthesize(conn, *, project_id: str, title: str,
               finding_ids: Optional[Iterable[str]] = None, actor: str = "ai-synthesis",
               transport=None, env: Optional[Dict[str, str]] = None,
               report_id: Optional[str] = None, enable_budget: bool = True,
               gateway=None) -> Dict[str, Any]:
    """Call DeepSeek (or an injected test transport) and persist a report version."""
    if gateway is None and not getattr(conn, "autocommit", False):
        raise SynthesisError("AI synthesis requires autocommit=True")
    data = build_input(conn, project_id, finding_ids)
    if gateway is None:
        from .source_rights import assert_external_ai_allowed
        assert_external_ai_allowed(conn, data["source_ids"])
        gateway = build_gateway(conn, actor=actor, env=env, transport=transport,
                                project_id=project_id, enable_budget=enable_budget)
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _prompt(data)}]
    result = gateway.call(messages, params={"max_tokens": 4096, "temperature": 0.2},
                          prompt_version_id=None,
                          prompt_sha256=hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest())
    if result.status != "success" or not result.completion:
        raise SynthesisError("AI 调用失败：%s" % (result.error or result.status))
    text = result.completion.text or ""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SynthesisError("AI 输出不是合法 JSON：%s" % exc) from None
    saved = persist_validated(conn, project_id=project_id, title=title, output=raw,
                              finding_ids=finding_ids, actor=actor, report_id=report_id,
                              change_summary="AI synthesis %s request=%s" % (
                                  PROMPT_VERSION, result.request_id))
    saved.update({"request_id": result.request_id, "model": gateway.model_name,
                  "prompt_version": PROMPT_VERSION,
                  "usage": (result.completion.usage.__dict__
                            if result.completion.usage else None)})
    return saved
