"""Evidence Brief：模板生成 + 引用自动回切校验（无 LLM）。"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from ..storage import sha256_file
from .search import search_chunks

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ARTIFACTS = os.path.join(ROOT, "artifacts", "g2a")


class BriefError(RuntimeError):
    pass


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        c in "0123456789abcdef" for c in value)


def _normalized_pages(conn, parsing_run_id: str) -> Dict[int, str]:
    """读取并校验 parsing_run 的规范化证据（C1：manifest 哈希必须匹配）。"""
    row = conn.execute(
        "SELECT evidence_manifest FROM parsing_runs WHERE id=%s", (parsing_run_id,)).fetchone()
    if not row:
        raise BriefError("parsing_run 不存在：%s" % parsing_run_id)
    manifest = row[0] or {}
    rel = manifest.get("normalized/normalized.json")
    if not rel or not isinstance(rel, str):
        raise BriefError("parsing_run 缺 normalized 证据：%s" % parsing_run_id)
    run_dir = os.path.join(ARTIFACTS, parsing_run_id)
    path = os.path.join(run_dir, "normalized", "normalized.json")
    # 防止 manifest 路径穿越
    if os.path.commonpath([os.path.realpath(path), os.path.realpath(run_dir)]) != os.path.realpath(run_dir):
        raise BriefError("manifest 路径越界：%s" % rel)
    if not _valid_sha256(rel):
        raise BriefError("manifest 哈希格式非法：%s" % rel)
    if not os.path.isfile(path):
        raise BriefError("规范化证据文件缺失：%s" % path)
    actual = sha256_file(path)[0]
    if actual != rel:
        raise BriefError("manifest 哈希不匹配：期望 %s，实际 %s" % (rel, actual))
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise BriefError("规范化证据无法读取：%s" % exc) from None
    return {int(p["page"]): p["text"] for p in data.get("pages", [])}


def _valid_ranges(ranges: Any, text_len: int) -> Optional[List[Tuple[int, int]]]:
    """B1/B2：严格校验区间 0 <= s < e <= len(text)，禁止切片自动截断。"""
    if not isinstance(ranges, list) or not ranges:
        return None
    checked: List[Tuple[int, int]] = []
    for item in ranges:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        start, end = item
        if type(start) is not int or type(end) is not int:
            return None
        if start < 0 or end <= start or end > text_len:
            return None
        checked.append((start, end))
    return checked


def verify_hit(conn, hit: Dict[str, Any]) -> bool:
    try:
        parsing_run_id = hit["parsing_run_id"]
        page = hit["page_start"]
        quote = hit["quote"]
    except (KeyError, TypeError):
        return False
    if not isinstance(parsing_run_id, str) or not parsing_run_id:
        return False
    if type(page) is not int:
        return False
    if not isinstance(quote, str):
        return False
    # 证据文件/清单损坏属于 C1 的硬错误，必须向上抛出，不能降级为"不匹配"
    pages = _normalized_pages(conn, parsing_run_id)
    text = pages.get(page)
    if text is None or not isinstance(text, str):
        return False
    try:
        ranges = _valid_ranges(hit.get("ranges"), len(text))
    except (TypeError, ValueError):
        return False
    if ranges is None:
        return False
    sliced = "\n".join(text[start:end] for start, end in ranges)
    return sliced == quote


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
