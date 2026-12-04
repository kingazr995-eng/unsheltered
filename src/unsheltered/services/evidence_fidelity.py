"""G2-C-04：Evidence 引用忠实性审计。

只读数据库，结果写入文件化研究工作区。
它回答的是：
  statement 的数字/单位/年份是否能由对应 Evidence quote 支持？
不回答：
  statement 在语义上是否正确；
  Evidence 是否经人工审核。
"""
from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from .research import _read_json, _write_json

NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?")
SCALES = (Decimal("10000"), Decimal("100000000"), Decimal("1000"),
          Decimal("100"), Decimal("10"), Decimal("0.01"), Decimal("0.001"))


def _base(out_root: str, research_id: str) -> str:
    from .research import _safe_research_id
    return os.path.join(os.path.abspath(out_root), _safe_research_id(research_id))


def _numbers(text: str) -> List[Dict[str, Any]]:
    result = []
    source = text or ""
    for match in NUMBER_RE.finditer(source):
        raw = match.group(0)
        before = source[match.start() - 1:match.start()]
        after = source[match.end():match.end() + 1]
        # 1—7月 / 1日 中的月份、日期不是统计数值；年份单独处理。
        if after in ("月", "日") or (before == "年" and after in ("—", "-", "～", "至")):
            continue
        try:
            value = Decimal(raw)
        except InvalidOperation:
            continue
        result.append({"text": raw, "value": value,
                       "year": value == value.to_integral_value()
                       and 1900 <= int(value) <= 2200})
    return result


def _is_derived(value: Decimal, quote_numbers: List[Decimal]) -> Optional[Dict[str, Any]]:
    """识别常见单位换算/四舍五入派生，如 342689 万元 -> 34.27 亿元。"""
    for source in quote_numbers:
        for scale in SCALES:
            candidate = (source / scale).quantize(Decimal("0.01"))
            if abs(candidate - value) <= Decimal("0.01"):
                return {"source_value": str(source), "scale": str(scale),
                        "result": str(candidate), "kind": "unit_conversion"}
        for scale in SCALES:
            candidate = (source * scale).quantize(Decimal("0.01"))
            if abs(candidate - value) <= Decimal("0.01"):
                return {"source_value": str(source), "scale": str(scale),
                        "result": str(candidate), "kind": "unit_conversion"}
    return None


def audit_evidence(conn, pack: Dict[str, Any]) -> List[Dict[str, Any]]:
    """逐条 Evidence 计算引用忠实性；只读数据库。"""
    evidence = pack.get("evidence", [])
    if not evidence:
        return []
    ids = [str(e.get("evidence_id")) for e in evidence if e.get("evidence_id")]
    rows = conn.execute(
        """SELECT e.id,e.chunk_id,c.body,d.source_id,s.year
           FROM knowledge_evidence e
           JOIN chunks c ON c.id=e.chunk_id
           JOIN documents d ON d.id=c.document_id
           LEFT JOIN sources s ON s.id=d.source_id
           WHERE e.id = ANY(%s)""", (ids,)).fetchall()
    bodies = {str(r[0]): {"chunk_id": str(r[1]), "body": r[2],
                          "source_id": str(r[3]), "source_year": r[4]} for r in rows}
    units = {u.get("code"): u for u in pack.get("units", [])}
    records = []
    for ev in evidence:
        eid = str(ev.get("evidence_id"))
        db = bodies.get(eid)
        unit = units.get(ev.get("unit_code")) or {}
        statement = unit.get("statement") or ev.get("statement") or ""
        quote = ev.get("quote") or ""
        result = {
            "evidence_id": eid,
            "unit_code": ev.get("unit_code"),
            "statement": statement,
            "quote": quote,
            "citation_status": "direct_quote",
            "fidelity_status": "direct",
            "issues": [],
            "derived_values": [],
            "unmatched_numbers": [],
            "metadata_years": [],
            "source_reprint": bool(ev.get("source_reprint")),
            "requires_human_review": True,
            "semantic_verification_required": True,
        }
        if db is None or not quote or quote not in (db["body"] or ""):
            result.update({
                "citation_status": "unavailable",
                "fidelity_status": "unavailable",
                "issues": ["evidence_unavailable_or_quote_not_in_chunk"],
            })
            records.append(result)
            continue
        quote_nums = [x["value"] for x in _numbers(quote)]
        for item in _numbers(statement):
            token = item["text"]
            if item["year"]:
                if token in quote:
                    continue
                if db.get("source_year") == int(item["value"]):
                    result["metadata_years"].append(token)
                else:
                    result["issues"].append("year_not_in_quote:%s" % token)
                continue
            if token in quote:
                continue
            derived = _is_derived(item["value"], quote_nums)
            if derived:
                derived["statement_value"] = token
                result["derived_values"].append(derived)
            else:
                result["unmatched_numbers"].append(token)
                result["issues"].append("number_not_in_quote:%s" % token)
        if result["unmatched_numbers"] or any(
                issue.startswith("year_not_in_quote") for issue in result["issues"]):
            result["citation_status"] = "unsupported"
            result["fidelity_status"] = "unsupported"
        elif result["derived_values"]:
            result["citation_status"] = "derived_unit"
            result["fidelity_status"] = "derived"
        else:
            result["citation_status"] = "direct_quote"
            result["fidelity_status"] = "direct"
        if result["source_reprint"]:
            result["issues"].append("source_reprint_not_independent")
        records.append(result)
    return records


def build_fidelity(conn, *, out_root: str = "data/research",
                   research_id: str) -> Dict[str, Any]:
    base = _base(out_root, research_id)
    pack = _read_json(os.path.join(base, "research_pack.json"))
    if not pack:
        raise ValueError("research_pack.json 不存在")
    records = audit_evidence(conn, pack)
    summary: Dict[str, int] = {}
    for r in records:
        summary[r["fidelity_status"]] = summary.get(r["fidelity_status"], 0) + 1
    doc = {
        "research_id": research_id,
        "summary": {
            "total": len(records),
            "by_status": summary,
            "unsupported": sum(1 for r in records if r["fidelity_status"] == "unsupported"),
            "derived": sum(1 for r in records if r["fidelity_status"] == "derived"),
            "direct": sum(1 for r in records if r["fidelity_status"] == "direct"),
            "unavailable": sum(1 for r in records if r["fidelity_status"] == "unavailable"),
            "source_reprint": sum(1 for r in records if r["source_reprint"]),
        },
        "records": records,
        "note": "这是引用忠实性审计，不是语义真伪或人工审核；所有记录仍需人工复核。",
    }
    _write_json(os.path.join(base, "evidence_fidelity.json"), doc)
    return doc
