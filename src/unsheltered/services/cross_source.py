"""Deterministic cross-source evidence catalog and scope comparison.

No model calls and no formal Conflict creation. AI may consume this output later,
but every value here is a reviewable candidate derived from stored records.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

YEAR_RE = re.compile(r"(?:19|20)\d{2}")
NUM_RE = re.compile(r"(?<![0-9.])(\d+(?:\.\d+)?)(\s*%|\s*亿元|\s*万元|\s*元|\s*万人|\s*人)?")
GEO = {"州": "prefecture", "县": "county", "省": "province", "全国": "national"}
PERIOD = ("1—7月", "1-7月", "全年", "上半年", "一季度", "二季度", "三季度", "四季度",
          "同比", "环比", "累计", "当期", "年末", "年末常住")


def scope_profile(text: str) -> Dict[str, Any]:
    text = text or ""
    years = sorted(set(int(y) for y in YEAR_RE.findall(text)))
    nums = [{"value": float(m.group(1)), "unit": (m.group(2) or "").strip()}
            for m in NUM_RE.finditer(text)]
    geo = [v for k, v in GEO.items() if k in text]
    periods = [p for p in PERIOD if p in text]
    return {"years": years, "numbers": nums, "geographies": sorted(set(geo)),
            "periods": periods}


def _keywords(text: str) -> set:
    clean = re.sub(r"[0-9%（）()、，。,:：;；\\s—\\-]", "", text or "")
    return {clean[i:i + 4] for i in range(max(0, len(clean) - 3))}



STOP_TERMS = {"年甘南州", "甘南州", "全州", "亿元", "增长", "下降", "增加", "减少",
              "同比", "环比", "全年", "年末", "上半年", "一季度", "二季度", "三季度",
              "四季度", "1—7月", "1-7月"}


def _metric_terms(text: str) -> set:
    clean = re.sub(r"[0-9%（）()、，。,:：;；\s—\-]", "", text or "")
    grams = {clean[i:i + 4] for i in range(max(0, len(clean) - 3))}
    return {g for g in grams if g not in STOP_TERMS and not any(ch.isdigit() for ch in g)}


def compare_pair(a: Dict[str, Any], b: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pa, pb = scope_profile(a.get("statement", "") + " " + a.get("quote", "")), scope_profile(
        b.get("statement", "") + " " + b.get("quote", ""))
    shared = sorted(_keywords(a.get("statement", "")) & _keywords(b.get("statement", "")))
    if not shared:
        return None
    if pa["years"] and pb["years"] and not set(pa["years"]) & set(pb["years"]):
        kind = "TIME_DIFFERENCE"
    elif pa["geographies"] and pb["geographies"] and set(pa["geographies"]) != set(pb["geographies"]):
        kind = "GEOGRAPHIC_DIFFERENCE"
    elif pa["periods"] and pb["periods"] and not set(pa["periods"]) & set(pb["periods"]):
        kind = "PERIOD_DIFFERENCE"
    elif pa["numbers"] and pb["numbers"]:
        kind = "POSSIBLE_VALUE_DIFFERENCE"
    else:
        return None
    return {"evidence_a": a["evidence_id"], "evidence_b": b["evidence_id"],
            "shared_terms": shared[:5], "years_a": pa["years"], "years_b": pb["years"],
            "geographies_a": pa["geographies"], "geographies_b": pb["geographies"],
            "periods_a": pa["periods"], "periods_b": pb["periods"],
            "classification": kind, "status": "CANDIDATE_ONLY",
            "note": "Candidate scope comparison; not a confirmed Conflict."}


def catalog(conn, project_id: str, include_unaccepted: bool = True) -> List[Dict[str, Any]]:
    rows = conn.execute("""
        SELECT e.id,u.source_id,c.document_id,e.chunk_id,e.quote,u.statement,
               e.locator,s.title,
               coalesce(r.decision,'pending_review')
        FROM project_sources ps
        JOIN knowledge_units u ON u.source_id=ps.source_id
        JOIN knowledge_evidence e ON e.knowledge_unit_id=u.id
        JOIN chunks c ON c.id=e.chunk_id
        JOIN documents d ON d.id=c.document_id
        JOIN sources s ON s.id=u.source_id
        LEFT JOIN v_evidence_latest_review r ON r.evidence_id=e.id
        WHERE ps.project_id=%s ORDER BY s.id,e.id""", (project_id,)).fetchall()
    out = []
    for r in rows:
        if not include_unaccepted and r[8] != "accepted":
            continue
        out.append({"evidence_id": str(r[0]), "source_id": str(r[1]),
                    "document_id": str(r[2]), "chunk_id": str(r[3]),
                    "quote": r[4] or "", "statement": r[5] or "", "locator": r[6],
                    "source_title": r[7], "review_status": r[8]})
    return out


def analyze(conn, project_id: str) -> Dict[str, Any]:
    items = catalog(conn, project_id)
    by_source = defaultdict(list)
    for x in items:
        by_source[x["source_id"]].append(x)
    accepted = [x for x in items if x["review_status"] == "accepted"]
    pairs = []
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            if a["source_id"] == b["source_id"]:
                continue
            p = compare_pair(a, b)
            if p:
                pairs.append(p)
    pairs.sort(key=lambda x: (x["classification"], x["evidence_a"]))
    return {"project_id": project_id, "evidence_count": len(items),
            "accepted_count": len(accepted),
            "independent_sources": len(by_source),
            "source_coverage": [{"source_id": sid, "source_title": v[0]["source_title"],
                                 "evidence_count": len(v),
                                 "accepted_count": sum(1 for x in v if x["review_status"] == "accepted")}
                                for sid, v in sorted(by_source.items())],
            "candidate_comparisons": pairs[:200],
            "candidate_comparison_count": len(pairs),
            "status": "OFFLINE_DETERMINISTIC_ONLY",
            "limitations": ["No AI semantic judgement; only scope/keyword/number candidates.",
                            "Candidates are not formal Conflicts.",
                            "Accepted Evidence is required before formal research use."]}


POS = ("增长", "增加", "上升", "提高", "加快")
NEG = ("下降", "减少", "回落", "放缓", "降低")


def counter_evidence(conn, project_id: str, finding_id: str) -> Dict[str, Any]:
    """Deterministic counter-evidence candidate search; never confirms a conflict."""
    row = conn.execute("SELECT statement FROM research_findings WHERE id=%s AND project_id=%s",
                       (finding_id, project_id)).fetchone()
    if not row:
        raise ValueError("Finding 不属于当前项目")
    statement = row[0] or ""
    want_neg = any(x in statement for x in POS)
    want_pos = any(x in statement for x in NEG)
    if not (want_neg or want_pos):
        return {"finding_id": finding_id, "status": "UNRESOLVED",
                "reason": "Finding 没有可判定的方向词", "candidates": []}
    items = catalog(conn, project_id)
    base = _keywords(statement)
    candidates = []
    linked = {str(r[0]) for r in conn.execute(
        "SELECT evidence_id FROM finding_evidence WHERE finding_id=%s", (finding_id,)).fetchall()}
    for e in items:
        if e["evidence_id"] in linked:
            continue
        text = e["statement"] + " " + e["quote"]
        opposite = (want_neg and any(x in text for x in NEG)) or (want_pos and any(x in text for x in POS))
        shared = sorted(base & _metric_terms(e["statement"]))
        if opposite and shared:
            candidates.append({"evidence_id": e["evidence_id"], "source_id": e["source_id"],
                               "source_title": e["source_title"], "quote": e["quote"],
                               "statement": e["statement"], "locator": e["locator"],
                               "shared_terms": shared[:5], "review_status": e["review_status"],
                               "status": "CANDIDATE_ONLY"})
    return {"finding_id": finding_id, "status": "COUNTER_EVIDENCE_FOUND" if candidates else
            "NO_COUNTER_EVIDENCE_IDENTIFIED", "searched_evidence": len(items),
            "candidates": candidates,
            "limitations": ["Keyword/direction heuristic; not semantic proof.",
                            "No counter-evidence found does not prove absence."]}
