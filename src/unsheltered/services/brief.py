"""Evidence Brief：模板生成 + 引用自动回切校验（无 LLM）。"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List

from .search import search_chunks

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ARTIFACTS = os.path.join(ROOT, "artifacts", "g2a")


class BriefError(RuntimeError):
    pass


def _normalized_pages(conn, parsing_run_id: str) -> Dict[int, str]:
    row = conn.execute(
        "SELECT evidence_manifest FROM parsing_runs WHERE id=%s", (parsing_run_id,)).fetchone()
    if not row:
        raise BriefError("parsing_run 不存在：%s" % parsing_run_id)
    manifest = row[0] or {}
    rel = manifest.get("normalized/normalized.json")
    if not rel:
        raise BriefError("parsing_run 缺 normalized 证据：%s" % parsing_run_id)
    path = os.path.join(ARTIFACTS, parsing_run_id, "normalized", "normalized.json")
    data = json.load(open(path, encoding="utf-8"))
    return {int(p["page"]): p["text"] for p in data.get("pages", [])}


def verify_hit(conn, hit: Dict[str, Any]) -> bool:
    pages = _normalized_pages(conn, hit["parsing_run_id"])
    text = pages.get(int(hit["page_start"]))
    if text is None:
        return False
    ranges = hit["ranges"] or []
    if not ranges:
        return False
    try:
        sliced = "\n".join(text[int(s):int(e)] for s, e in ranges)
    except (TypeError, ValueError):
        return False
    return sliced == hit["quote"]


def build_brief(conn, query: str, limit: int = 5, max_citations: int = 3) -> Dict[str, Any]:
    hits = search_chunks(conn, query, limit=limit)
    citations: List[Dict[str, Any]] = []
    verified: List[Dict[str, Any]] = []
    seen = set()
    for hit in hits:
        if len(citations) >= max_citations:
            break
        if hit["chunk_id"] in seen:
            continue
        seen.add(hit["chunk_id"])
        ok = verify_hit(conn, hit)
        citation = {"source_id": hit["source_id"], "document_id": hit["document_id"],
                    "source_file_sha256": hit["source_file_sha256"],
                    "page_start": hit["page_start"], "ranges": hit["ranges"],
                    "quote": hit["quote"], "locator": hit["locator"],
                    "verified": ok}
        citations.append(citation)
        if ok:
            verified.append(citation)
    if len(verified) < max_citations:
        raise BriefError("引用校验失败：仅 %d/%d 条可回切" % (len(verified), max_citations))
    return {"query": query, "citations": citations,
            "verified_count": len(verified), "required": max_citations}


def render_markdown(brief: Dict[str, Any]) -> str:
    lines = ["# Evidence Brief", "", "查询：%s" % brief["query"], "",
             "引用（%d 条，全部通过回切校验）：" % brief["verified_count"], ""]
    for i, c in enumerate(brief["citations"], 1):
        lines.append("%d. source=%s document=%s page=%d locator=%s"
                     % (i, c["source_id"], c["document_id"], c["page_start"], c["locator"]))
        lines.append("   > %s" % c["quote"].replace("\n", " "))
        lines.append("")
    return "\n".join(lines)
