#!/usr/bin/env python3
"""C1-2A-P1：真实版面回归评估（P1 样本）。

只读 runs 与 GT，输出能力矩阵与解析器差异，不修改任何 frozen 代码。

用法：
    python scripts/eval_p1.py --runs-root artifacts/p1 --gt env/evidence/p1-gt.json \
        --out env/evidence/p1-results.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
from typing import Any, Dict, List, Optional


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _pages(run_dir: str) -> Dict[int, str]:
    normalized = _load(os.path.join(run_dir, "normalized", "normalized.json"))
    return {p["page"]: p.get("text", "") for p in normalized.get("pages", [])}


def _chunks(run_dir: str) -> Dict[str, Any]:
    return _load(os.path.join(run_dir, "chunks", "chunks.json"))


def _cjk_count(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def _verdict(ok: bool, partial: bool = False) -> str:
    if ok:
        return "PARTIAL" if partial else "PASS"
    return "PARTIAL" if partial else "FAIL"


def eval_text(pages: Dict[int, str], gt: Dict[str, Any]) -> Dict[str, Any]:
    full = "\n".join(pages[p] for p in sorted(pages))
    norm_full = _norm(full)
    missing = [k for k in ("title", "subtitle", "author", "abstract_start",
                           "abstract_end", "keywords")
               if _norm(gt["anchors"][k]) not in norm_full]
    headings_missing = [h["text"] for h in gt["headings"] if _norm(h["text"]) not in norm_full]
    table_caption = gt["tables"]["5"]["caption"]
    caption_found = _norm(table_caption) in norm_full
    fffd = full.count("\ufffd")
    cjk = _cjk_count(full)
    ok = not missing and not headings_missing and caption_found and fffd == 0
    return {"verdict": _verdict(ok), "missing_anchors": missing,
            "missing_headings": headings_missing, "table_caption_found": caption_found,
            "cjk_chars": cjk, "replacement_chars": fffd, "pages_with_text": len(pages)}


def eval_reading_order(chunks_data: Dict[str, Any], gt: Dict[str, Any]) -> Dict[str, Any]:
    chunks = chunks_data.get("chunks", [])
    markers = [
        ("header", gt["layout"]["header_lines"][0]),
        ("title", gt["anchors"]["title"]),
        ("subtitle", gt["anchors"]["subtitle"]),
        ("author", gt["anchors"]["author"]),
        ("abstract", gt["anchors"]["abstract_start"]),
        ("keywords", gt["anchors"]["keywords"]),
    ] + [("heading:" + h["text"][:8], h["text"]) for h in gt["headings"]]
    expected = [name for name, _ in markers]
    found = []
    for name, text in markers:
        for chunk in chunks:
            if _norm(text) in _norm(chunk["text"]):
                found.append((chunk["ordinal"], name))
                break
    found.sort(key=lambda item: item[0])
    observed = [name for _, name in found]
    ok = observed == expected
    columns = chunks_data.get("columns", {})
    detected_multi = [p for p, info in columns.items() if info.get("columns", 0) >= 2]
    return {"verdict": _verdict(ok), "expected_order": expected,
            "observed_order": observed, "first_mismatch":
            next((i for i, (a, b) in enumerate(zip(expected, observed)) if a != b), None),
            "multi_column_pages_detected": detected_multi,
            "gt_columns": gt["layout"]["columns"]}


def eval_tables(tables_raw: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    results = {}
    total_ok = 0
    for page, gt_table in gt["tables"].items():
        gt_rows = [[_norm(c) if c is not None else None for c in row] for row in gt_table["rows"]]
        candidates = [t for t in tables_raw if t.get("page") == int(page) and t.get("cells")]
        best = None
        for cand in candidates:
            rows = [[_norm(c) if c is not None else None for c in row] for row in cand["cells"]]
            if rows == gt_rows:
                best = "exact"
                break
            if best is None:
                best = "mismatch"
        results[page] = {"found": len(candidates), "match": best,
                         "apis": sorted({t.get("api") for t in candidates})}
        if best == "exact":
            total_ok += 1
    return {"verdict": _verdict(total_ok == len(gt["tables"]),
                                 partial=(total_ok != len(gt["tables"])) and total_ok > 0),
            "pages": results}


def eval_header_footer(pages: Dict[int, str], chunks_data: Dict[str, Any],
                       gt: Dict[str, Any]) -> Dict[str, Any]:
    header_hits = 0
    page_number_hits = 0
    for pno, text in pages.items():
        norm = _norm(text)
        if _norm(gt["layout"]["header_lines"][0]) in norm:
            header_hits += 1
        if gt["layout"]["page_numbers"].get(str(pno)) and gt["layout"]["page_numbers"][str(pno)] in text:
            page_number_hits += 1
    chunks = chunks_data.get("chunks", [])
    footnote_chunks = [c for c in chunks if c.get("role") == "footnote"]
    footer_chunks = [c for c in chunks if c.get("role") == "footer"]
    footnote_text = "\n".join(_norm(c["text"]) for c in footnote_chunks)
    recall, total = 0, 0
    missing = []
    for page, anchors in (gt.get("footnote_anchors") or {}).items():
        for anchor in anchors:
            total += 1
            if _norm(anchor) in footnote_text:
                recall += 1
            else:
                missing.append(anchor[:20])
    review_text = "\n".join(_norm(c["text"]) for c in chunks
                             if c.get("structure_status") == "review_required")
    covered_by_review = []
    uncovered_missing = []
    for page, anchors in (gt.get("footnote_anchors") or {}).items():
        for anchor in anchors:
            if _norm(anchor) in footnote_text:
                continue
            if _norm(anchor) in review_text:
                covered_by_review.append(anchor[:20])
            else:
                uncovered_missing.append(anchor[:20])
    ok = (header_hits == len(pages) and page_number_hits == len(pages)
          and not uncovered_missing)
    return {"verdict": _verdict(ok, partial=(not ok) and header_hits == len(pages) and recall > 0),
            "header_pages": header_hits, "page_number_pages": page_number_hits,
            "footnote_chunks": len(footnote_chunks),
            "footnote_anchor_recall": "%d/%d" % (recall, total),
            "missing_footnote_anchors": missing,
            "unresolved_chunks": len([c for c in chunks
                                       if c.get("structure_status") == "review_required"]),
            "covered_by_review": covered_by_review,
            "uncovered_missing": uncovered_missing,
            "footer_role_chunks": len(footer_chunks)}


def eval_headings(chunks_data: Dict[str, Any], gt: Dict[str, Any]) -> Dict[str, Any]:
    chunks = chunks_data.get("chunks", [])
    level_counts: Dict[str, int] = {}
    recognized = []
    for chunk in chunks:
        level = chunk.get("level")
        if level:
            level_counts[level] = level_counts.get(level, 0) + 1
            recognized.append({"text": chunk["text"][:24], "level": level})
    gt_levels = {h["level"] for h in gt["headings"]}
    found_levels = set(level_counts)
    ok = gt_levels.issubset(found_levels)
    return {"verdict": _verdict(ok, partial=(not ok) and bool(found_levels)),
            "gt_levels": sorted(gt_levels), "found_levels": sorted(found_levels),
            "recognized_headings": recognized,
            "gt_headings_found": sum(1 for h in gt["headings"]
                                     if any(_norm(h["text"]) in _norm(c["text"]) for c in chunks)),
            "gt_headings_total": len(gt["headings"])}


def eval_cross_page(chunks_data: Dict[str, Any], gt: Dict[str, Any]) -> Dict[str, Any]:
    chunks = chunks_data.get("chunks", [])
    links = [c for c in chunks if c.get("continued_by") or c.get("continuation_of")]
    spec = gt["cross_page"][0]
    tail = next((c for c in chunks if spec["tail"] in c["text"]), None)
    head = next((c for c in chunks if spec["head"] in c["text"]), None)
    linked = bool(head and head.get("continuation_of") is not None)
    predecessor = next((c for c in chunks if c["ordinal"] == (head or {}).get("continuation_of")), None)
    ok = bool(tail and head and tail.get("continued_by") == head["ordinal"])
    return {"verdict": _verdict(ok, partial=(not ok) and bool(tail and head)),
            "tail_page": tail["page_start"] if tail else None,
            "head_page": head["page_start"] if head else None,
            "link_created": ok, "total_links": len(links),
            "head_linked": linked,
            "predecessor_page": predecessor["page_start"] if predecessor else None,
            "predecessor_text": (predecessor["text"][-24:] if predecessor else None)}


def evaluate(parser_dir: str, gt: Dict[str, Any]) -> Dict[str, Any]:
    runs = sorted(d for d in os.listdir(parser_dir) if d.startswith("run"))
    per_run = []
    for run in runs:
        run_dir = os.path.join(parser_dir, run)
        pages = _pages(run_dir)
        chunks_data = _chunks(run_dir)
        tables_raw = _load(os.path.join(run_dir, "raw", "tables.json"))["tables"]
        per_run.append({
            "run": run,
            "normalized_sha256": open(os.path.join(run_dir, "normalized", "sha256.txt")).read().strip(),
            "chunk_sha256": open(os.path.join(run_dir, "chunks", "sha256.txt")).read().strip(),
            "capabilities": {
                "T1_text_extraction": eval_text(pages, gt),
                "T2_reading_order": eval_reading_order(chunks_data, gt),
                "T3_tables": eval_tables(tables_raw, gt),
                "T4_header_footer": eval_header_footer(pages, chunks_data, gt),
                "T5_cross_page": eval_cross_page(chunks_data, gt),
                "T6_heading_levels": eval_headings(chunks_data, gt),
            },
        })
    stable_norm = len({r["normalized_sha256"] for r in per_run}) == 1
    stable_chunk = len({r["chunk_sha256"] for r in per_run}) == 1
    final = {}
    for cap in per_run[0]["capabilities"] if per_run else {}:
        verdicts = [r["capabilities"][cap]["verdict"] for r in per_run]
        worst = "FAIL" if "FAIL" in verdicts else ("PARTIAL" if "PARTIAL" in verdicts else "PASS")
        final[cap] = {"verdict": worst, "per_run": verdicts, "detail": per_run[0]["capabilities"][cap]}
    return {"runs": len(per_run), "normalized_3of3": stable_norm, "chunk_3of3": stable_chunk,
            "capabilities": final, "per_run": per_run}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="P1 真实版面评估")
    parser.add_argument("--runs-root", required=True)
    parser.add_argument("--gt", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    gt = _load(args.gt)
    results = {"schema": "c1-2a-p1-results/v1", "sample": "P1", "gt": args.gt,
               "parsers": {}}
    for name in ("pymupdf", "pdfplumber"):
        directory = os.path.join(args.runs_root, name)
        results["parsers"][name] = evaluate(directory, gt) if os.path.isdir(directory) else {"error": "no runs"}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    for name, data in results["parsers"].items():
        print("[%s] 3/3 norm=%s chunk=%s" % (name, data.get("normalized_3of3"), data.get("chunk_3of3")))
        for cap, info in data.get("capabilities", {}).items():
            print("   %-22s %s" % (cap, info["verdict"]))
    print("written:", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
