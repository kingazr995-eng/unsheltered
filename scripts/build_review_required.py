#!/usr/bin/env python3
"""C1-2A-B9B：生成 review_required.json（人工复核清单）。

只读 chunks.json，输出稳定、可追溯的待复核条目：
- unresolved / review_required 的 chunk；
- provisional 的 footnote / heading；
- layout 判定为 uncertain 的页面。

每条包含 document_id / page_number / parser / element_type / source_range /
reason / review_status / text_preview，以及基于内容的稳定 id（重复生成不产生新 id）。

用法：
    python scripts/build_review_required.py --rundir artifacts/b9b/p1/pymupdf/run1 \
        --document-id <sha256> --out artifacts/b9b/.../review_required.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Any, Dict, List


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _stable_id(parts: Dict[str, Any]) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def build(rundir: str, document_id: str, parser: str) -> Dict[str, Any]:
    data = _load(os.path.join(rundir, "chunks", "chunks.json"))
    items: List[Dict[str, Any]] = []
    seen = set()

    def add(page: int, element_type: str, ranges: List[List[int]], reason: str,
            text: str, extra: Dict[str, Any] = None) -> None:
        key = {"document_id": document_id, "parser": parser, "page": page,
               "element_type": element_type, "ranges": ranges, "reason": reason}
        item_id = _stable_id(key)
        if item_id in seen:
            return
        seen.add(item_id)
        item = dict(key)
        item.update({
            "id": item_id,
            "source_range": ranges,
            "text_preview": text.strip()[:60],
            "review_status": "pending",
        })
        if extra:
            item.update(extra)
        items.append(item)

    # layout uncertain 页面
    for page, decision in (data.get("layout_decisions") or {}).items():
        if decision.get("type") == "uncertain":
            add(int(page), "page_layout", [], "layout_uncertain:%s" % decision.get("reason"),
                "", {"layout_evidence": decision.get("evidence")})

    for chunk in data.get("chunks", []):
        status = chunk.get("structure_status")
        role = chunk.get("role")
        if status == "review_required":
            reason = chunk.get("unresolved_reason") or "unresolved_text"
            element_type = "unresolved_text" if role == "unresolved" else "unresolved_%s" % role
            add(chunk["page_start"], element_type, chunk.get("ranges", []),
                reason, chunk.get("text", ""))
        elif status == "provisional" and role in ("footnote", "heading", "table"):
            add(chunk["page_start"], "provisional_%s" % role, chunk.get("ranges", []),
                "low_confidence_classification", chunk.get("text", ""),
                {"text_sha256": chunk.get("text_sha256")})

    items.sort(key=lambda item: (item["page"], item["element_type"], item["id"]))
    return {
        "schema": "c1-2a-b9b-review-required/v1",
        "document_id": document_id,
        "parser": parser,
        "generated_from": os.path.abspath(rundir),
        "count": len(items),
        "items": items,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成 review_required.json")
    parser.add_argument("--rundir", required=True)
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--parser", choices=["pymupdf", "pdfplumber"], required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    result = build(args.rundir, args.document_id, args.parser)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    data = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(data)
    print("review_required: %d items -> %s" % (result["count"], args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
