#!/usr/bin/env python3
"""C1-2A-B8：S1 六项能力评估器（chunking v2 语义）。

与旧版差异：
- C1 用 chunk.ranges 逐区间校验（多区间 chunk 也能精确回溯）；
- C2 用 chunk 顺序（而非页文本顺序）判断阅读顺序；
- C4 除页文本外，还检查 page_artifacts 里的页脚分类与角色；
- C6 用 level=1/2/3 判断三级标题。

用法：
    python scripts/eval_s1.py --runs-root artifacts/b8/s1 --gt env/evidence/s1-gt.json \
        --out env/evidence/b8-s1-results.json --input-sha256 <sha>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from typing import Any, Dict, List


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _sha(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verdict(ok: bool, partial: bool = False) -> str:
    if ok:
        return "PARTIAL" if partial else "PASS"
    return "PARTIAL" if partial else "FAIL"


def _pages(run_dir: str) -> Dict[int, str]:
    normalized = _load(os.path.join(run_dir, "normalized", "normalized.json"))
    return {p["page"]: p.get("text", "") for p in normalized.get("pages", [])}


def _chunks(run_dir: str) -> List[Dict[str, Any]]:
    return _load(os.path.join(run_dir, "chunks", "chunks.json"))["chunks"]


def eval_c1(pages: Dict[int, str], chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    text = pages.get(1, "")
    missing = [m for m in gt["markers"] if m not in text]
    bad_ranges = []
    for chunk in chunks:
        page_text = pages.get(chunk["page_start"], "")
        pieces = []
        for start, end in chunk["ranges"]:
            pieces.append(page_text[start:end])
        if "\n".join(pieces) != chunk["text"]:
            bad_ranges.append(chunk["ordinal"])
    fffd = sum(pages[p].count("\ufffd") for p in pages)
    ok = not missing and not bad_ranges and fffd == 0
    return {"verdict": _verdict(ok), "missing_markers": missing,
            "range_mismatch_chunks": bad_ranges, "chunk_count": len(chunks),
            "multi_range_chunks": sum(1 for c in chunks if len(c["ranges"]) > 1),
            "replacement_chars": fffd}


def eval_c2(chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    order = []
    for marker in gt["left"] + gt["right"]:
        for chunk in chunks:
            if marker in chunk["text"]:
                order.append(marker)
                break
    missing = [m for m in gt["left"] + gt["right"] if m not in order]
    left_pos = [order.index(m) for m in gt["left"] if m in order]
    right_pos = [order.index(m) for m in gt["right"] if m in order]
    left_first = bool(left_pos) and bool(right_pos) and max(left_pos) < min(right_pos)
    ok = not missing and left_first
    return {"verdict": _verdict(ok, partial=not missing and not left_first),
            "missing_markers": missing, "chunk_order": order,
            "left_before_right": left_first}


def eval_c3(pages: Dict[int, str], tables_raw: List[Dict[str, Any]],
            chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    page_text = pages.get(3, "")
    body_missing = [m for m in gt["body"] if not any(m in c["text"] for c in chunks)]
    gt_cells = gt["table_cells"]
    matching = [t for t in tables_raw if t.get("cells") == gt_cells]
    table_chunks = [c for c in chunks if all(cell in c["text"] for row in gt_cells for cell in row)]
    duplicate = []
    for row in gt_cells:
        for cell in row:
            count = page_text.count(cell)
            if count != 1:
                duplicate.append({"cell": cell, "count": count})
    # 表格文本不得混入正文 chunk（与 body 标记同 chunk 视为混入）
    body_contaminated = [c["ordinal"] for c in chunks
                         if any(m in c["text"] for m in gt["body"])
                         and any(cell in c["text"] for row in gt_cells for cell in row)]
    ok = (not body_missing and bool(matching) and bool(table_chunks)
          and not duplicate and not body_contaminated)
    return {"verdict": _verdict(ok), "missing_body": body_missing,
            "table_matches_in_raw": len(matching),
            "table_chunks": len(table_chunks),
            "duplicate_cells": duplicate,
            "body_contaminated_chunks": body_contaminated}


def eval_c4(pages: Dict[int, str], chunks: List[Dict[str, Any]],
            page_artifacts: Dict[str, Any], gt: Dict[str, Any]) -> Dict[str, Any]:
    header_pages = [p for p in sorted(pages) if gt["header"] in pages[p]]
    footer_raw = [p for p in sorted(pages) if ("Page %d" % p) in pages[p]]
    header_chunks = [c["ordinal"] for c in chunks if c.get("role") == "header"]
    footer_chunks = [c for c in chunks if c["text"].strip().startswith("Page ")]
    footnote_chunks = [c["ordinal"] for c in chunks if gt["footnote"] in c["text"]]
    footer_artifacts = [p for p, art in page_artifacts.items() if art.get("footer")]
    ok = (len(header_pages) == 6 and len(footer_raw) == 6 and len(header_chunks) >= 6
          and not footer_chunks and len(footer_artifacts) == 6 and bool(footnote_chunks))
    return {"verdict": _verdict(ok, partial=(not ok) and len(header_pages) == 6 and not footer_chunks),
            "header_pages": header_pages, "header_chunks": len(header_chunks),
            "footer_in_raw_pages": footer_raw, "footer_artifacts_pages": sorted(footer_artifacts),
            "footer_chunks": [c["text"][:20] for c in footer_chunks],
            "footnote_chunks": footnote_chunks}


def eval_c5(chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    def find(marker):
        return next((c for c in chunks if marker in c["text"]), None)

    p1, p2 = find(gt["part1"]), find(gt["part2"])
    merged = [c for c in chunks if c["page_start"] != c["page_end"]]
    ok = (p1 is not None and p2 is not None
          and p1["page_start"] == 4 and p2["page_start"] == 5
          and p1["ordinal"] < p2["ordinal"] and not merged)
    return {"verdict": _verdict(ok, partial=(not ok) and p1 is not None and p2 is not None),
            "part1_page": p1["page_start"] if p1 else None,
            "part2_page": p2["page_start"] if p2 else None,
            "order_ok": bool(p1 and p2 and p1["ordinal"] < p2["ordinal"]),
            "merged_chunks": len(merged),
            "continuation_link": bool((p1 or {}).get("continued_by") or (p2 or {}).get("continuation_of"))}


def eval_c6(chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    chapter = [c for c in chunks if c.get("level") == 1 and gt["chapter"] in c["text"]]
    section = [c for c in chunks if c.get("level") == 2 and gt["section"] in c["text"]]
    subsection = [c for c in chunks if c.get("level") == 3 and gt["subsection"] in c["text"]]
    paras = [c for c in chunks if gt["paragraph"] in c["text"] and not c.get("level")]
    ok = bool(chapter) and bool(section) and bool(subsection) and bool(paras)
    return {"verdict": _verdict(ok),
            "chapter_chunks": len(chapter), "section_chunks": len(section),
            "subsection_chunks": len(subsection), "paragraph_chunks": len(paras)}


def evaluate(parser_dir: str, gt: Dict[str, Any]) -> Dict[str, Any]:
    runs = sorted(d for d in os.listdir(parser_dir) if d.startswith("run"))
    per_run = []
    for run in runs:
        run_dir = os.path.join(parser_dir, run)
        chunks_data = _load(os.path.join(run_dir, "chunks", "chunks.json"))
        pages = _pages(run_dir)
        tables_raw = _load(os.path.join(run_dir, "raw", "tables.json"))["tables"]
        chunks = chunks_data["chunks"]
        per_run.append({
            "run": run,
            "normalized_sha256": open(os.path.join(run_dir, "normalized", "sha256.txt")).read().strip(),
            "chunk_sha256": open(os.path.join(run_dir, "chunks", "sha256.txt")).read().strip(),
            "reading_order": chunks_data.get("reading_order_strategy"),
            "capabilities": {
                "C1_cjk_offsets": eval_c1(pages, chunks, gt["capabilities"]["C1_cjk_offsets"]),
                "C2_column_order": eval_c2(chunks, gt["capabilities"]["C2_column_order"]),
                "C3_table_body": eval_c3(pages, tables_raw, chunks, gt["capabilities"]["C3_table_body"]),
                "C4_header_footer_note": eval_c4(pages, chunks, chunks_data.get("page_artifacts", {}),
                                                 gt["capabilities"]["C4_header_footer_note"]),
                "C5_cross_page": eval_c5(chunks, gt["capabilities"]["C5_cross_page"]),
                "C6_heading_levels": eval_c6(chunks, gt["capabilities"]["C6_heading_levels"]),
            },
        })
    stable_norm = len({r["normalized_sha256"] for r in per_run}) == 1
    stable_chunk = len({r["chunk_sha256"] for r in per_run}) == 1
    final = {}
    for cap in per_run[0]["capabilities"] if per_run else {}:
        verdicts = [r["capabilities"][cap]["verdict"] for r in per_run]
        worst = "FAIL" if "FAIL" in verdicts else ("PARTIAL" if "PARTIAL" in verdicts else "PASS")
        final[cap] = {"verdict": worst, "per_run": verdicts,
                      "detail": per_run[0]["capabilities"][cap]}
    return {"runs": len(per_run), "normalized_3of3": stable_norm, "chunk_3of3": stable_chunk,
            "capabilities": final, "per_run": per_run}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="S1 六能力评估（v2）")
    parser.add_argument("--runs-root", required=True)
    parser.add_argument("--gt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--input-sha256", default=None)
    args = parser.parse_args(argv)
    gt = _load(args.gt)
    results = {"schema": "c1-2a-b8-s1-results/v1", "sample": "S1",
               "chunking_rules": "v2", "input_sha256": args.input_sha256,
               "gt_sha256": _sha(args.gt), "parsers": {}}
    for name in ("pymupdf", "pdfplumber"):
        directory = os.path.join(args.runs_root, name)
        results["parsers"][name] = evaluate(directory, gt) if os.path.isdir(directory) else {"error": "no runs"}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    for name, data in results["parsers"].items():
        print("[%s] normalized 3/3=%s chunk 3/3=%s" % (name, data.get("normalized_3of3"), data.get("chunk_3of3")))
        for cap, info in data.get("capabilities", {}).items():
            print("   %-24s %s" % (cap, info["verdict"]))
    print("written:", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
