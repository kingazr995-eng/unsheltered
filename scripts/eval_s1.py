#!/usr/bin/env python3
"""C1-2A-B5-R3-S1：六项能力评估器。

读取 frozen 控制层产出的 run 目录（raw/normalized/chunks），对照 S1 GT，
逐项给出 PASS / PARTIAL / FAIL，并计算两个解析器各自的 3/3 稳定性。

用法：
    python scripts/eval_s1.py --runs-root artifacts/s1 --gt env/evidence/s1-gt.json \
        --out env/evidence/s1-results.json

不修改任何 frozen 代码；只读产物、写一个结果 JSON。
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


def _page_texts(normalized: Dict[str, Any]) -> Dict[int, str]:
    return {p["page"]: p.get("text", "") for p in normalized.get("pages", [])}


def _chunks(run_dir: str) -> List[Dict[str, Any]]:
    return _load(os.path.join(run_dir, "chunks", "chunks.json"))["chunks"]


def _verdict(ok: bool, partial: bool = False) -> str:
    """PASS 只在"完全满足且无已知缺口"时给出；有缺口即 PARTIAL，未满足为 FAIL。"""
    if ok:
        return "PARTIAL" if partial else "PASS"
    return "PARTIAL" if partial else "FAIL"


def eval_c1(pages: Dict[int, str], chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    text = pages.get(1, "")
    missing = [m for m in gt["markers"] if m not in text]
    slice_ok, slice_bad = 0, []
    for chunk in chunks:
        page_text = pages.get(chunk["page_start"], "")
        start, end = chunk["char_start"], chunk["char_end"]
        if page_text[start:end] == chunk["text"]:
            slice_ok += 1
        else:
            slice_bad.append({"ordinal": chunk["ordinal"], "expected": chunk["text"][:40],
                              "actual": page_text[start:end][:40]})
    fffd = sum(pages[p].count("\ufffd") for p in pages)
    ok = not missing and not slice_bad and fffd == 0
    return {"verdict": _verdict(ok), "missing_markers": missing,
            "chunk_slice_ok": slice_ok, "chunk_slice_bad": slice_bad[:5],
            "replacement_chars": fffd}


def eval_c2(pages: Dict[int, str], gt: Dict[str, Any]) -> Dict[str, Any]:
    text = pages.get(2, "")
    order = []
    for marker in gt["left"] + gt["right"]:
        idx = text.find(marker)
        order.append((marker, idx))
    missing = [m for m, i in order if i < 0]
    present = [(m, i) for m, i in order if i >= 0]
    present.sort(key=lambda x: x[1])
    seq = [m for m, _ in present]
    left_idx = [i for m, i in present if m in gt["left"]]
    right_idx = [i for m, i in present if m in gt["right"]]
    left_first = bool(left_idx) and bool(right_idx) and max(left_idx) < min(right_idx)
    ok = not missing and left_first
    return {"verdict": _verdict(ok, partial=not missing and not left_first),
            "missing_markers": missing, "observed_order": seq,
            "left_before_right": left_first}


def eval_c3(pages: Dict[int, str], tables: List[Dict[str, Any]], chunks: List[Dict[str, Any]],
            gt: Dict[str, Any]) -> Dict[str, Any]:
    text = pages.get(3, "")
    body_missing = [m for m in gt["body"] if m not in text]
    gt_cells = gt["table_cells"]
    matching = [t for t in tables if t.get("cells") == gt_cells]
    # 只在"页文本"上统计重复：chunks 派生自页文本，混在一起会把同一内容算两次
    page_only = "\n".join(pages.values())
    duplicate = []
    for row in gt_cells:
        for cell in row:
            count = page_only.count(cell)
            if count != 1:
                duplicate.append({"cell": cell, "count": count})
    ok = not body_missing and bool(matching) and not duplicate
    return {"verdict": _verdict(ok), "missing_body": body_missing,
            "table_matches": len(matching), "table_apis": sorted({t.get("api") for t in matching}),
            "duplicate_cells": duplicate}


def eval_c4(pages: Dict[int, str], chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    header_pages = [p for p in sorted(pages) if gt["header"] in pages[p]]
    footer_in_raw = [p for p in sorted(pages) if ("Page %d" % p) in pages[p]]
    footer_chunks = [c for c in chunks if c["text"].strip().startswith("Page ")]
    note_in_chunks = [c["ordinal"] for c in chunks if gt["footnote"] in c["text"]]
    ok = (len(header_pages) == 6 and len(footer_in_raw) == 6
          and not footer_chunks and bool(note_in_chunks))
    return {"verdict": _verdict(ok, partial=(not ok) and len(header_pages) == 6 and not footer_chunks),
            "header_pages": header_pages, "footer_in_raw_pages": footer_in_raw,
            "footer_chunks": [c["text"][:20] for c in footer_chunks],
            "footnote_chunk_ordinals": note_in_chunks}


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
            "merged_chunks": len(merged)}


def eval_c6(chunks: List[Dict[str, Any]], gt: Dict[str, Any]) -> Dict[str, Any]:
    chapter = [c for c in chunks if c["kind"] == "chapter" and gt["chapter"] in c.get("heading", "")]
    section = [c for c in chunks if c["kind"] == "section" and gt["section"] in c.get("heading", "")]
    subsection = next((c for c in chunks if gt["subsection"] in c["text"]), None)
    para = next((c for c in chunks if gt["paragraph"] in c["text"]), None)
    subsection_as_own_level = bool(subsection and subsection["kind"] not in ("chapter", "section")
                                   and gt["subsection"] in subsection.get("text", "")[:40])
    ok = bool(chapter) and bool(section) and subsection is not None and para is not None
    # 现状：Subsection 行被并入 Section chunk（kind=section），没有独立层级 → 记为缺口
    return {"verdict": _verdict(ok, partial=ok and not subsection_as_own_level),
            "chapter_chunks": len(chapter), "section_chunks": len(section),
            "subsection_found": subsection is not None,
            "subsection_kind": subsection["kind"] if subsection else None,
            "subsection_as_own_level": subsection_as_own_level,
            "paragraph_found": para is not None,
            "known_gap": "分块规则 v1 不识别 Subsection，应记为能力缺口"}


def evaluate(parser_dir: str, gt: Dict[str, Any]) -> Dict[str, Any]:
    runs = sorted(d for d in os.listdir(parser_dir) if d.startswith("run"))
    per_run = []
    for run in runs:
        run_dir = os.path.join(parser_dir, run)
        normalized = _load(os.path.join(run_dir, "normalized", "normalized.json"))
        tables = _load(os.path.join(run_dir, "raw", "tables.json"))["tables"]
        chunks = _chunks(run_dir)
        pages = _page_texts(normalized)
        per_run.append({
            "run": run,
            "normalized_sha256": open(os.path.join(run_dir, "normalized", "sha256.txt")).read().strip(),
            "chunk_sha256": open(os.path.join(run_dir, "chunks", "sha256.txt")).read().strip(),
            "capabilities": {
                "C1_cjk_offsets": eval_c1(pages, chunks, gt["capabilities"]["C1_cjk_offsets"]),
                "C2_column_order": eval_c2(pages, gt["capabilities"]["C2_column_order"]),
                "C3_table_body": eval_c3(pages, tables, chunks, gt["capabilities"]["C3_table_body"]),
                "C4_header_footer_note": eval_c4(pages, chunks, gt["capabilities"]["C4_header_footer_note"]),
                "C5_cross_page": eval_c5(chunks, gt["capabilities"]["C5_cross_page"]),
                "C6_heading_levels": eval_c6(chunks, gt["capabilities"]["C6_heading_levels"]),
            },
        })
    stable_norm = len({r["normalized_sha256"] for r in per_run}) == 1
    stable_chunk = len({r["chunk_sha256"] for r in per_run}) == 1
    # 每项能力取三轮中最差判定
    final: Dict[str, Any] = {}
    for cap in per_run[0]["capabilities"] if per_run else {}:
        verdicts = [r["capabilities"][cap]["verdict"] for r in per_run]
        worst = "FAIL" if "FAIL" in verdicts else ("PARTIAL" if "PARTIAL" in verdicts else "PASS")
        final[cap] = {"verdict": worst, "per_run": verdicts,
                      "detail": per_run[0]["capabilities"][cap]}
    return {"runs": len(per_run), "normalized_3of3": stable_norm, "chunk_3of3": stable_chunk,
            "capabilities": final, "per_run": per_run}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="S1 六能力评估")
    parser.add_argument("--runs-root", required=True)
    parser.add_argument("--gt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--input-sha256", default=None)
    args = parser.parse_args(argv)

    gt = _load(args.gt)
    results = {"schema": "c1-2a-b5-r3-s1-results/v1", "sample": "S1",
               "input_sha256": args.input_sha256,
               "gt_sha256": _sha(args.gt), "parsers": {}}
    for parser_name in ("pymupdf", "pdfplumber"):
        directory = os.path.join(args.runs_root, parser_name)
        if not os.path.isdir(directory):
            results["parsers"][parser_name] = {"error": "no runs"}
            continue
        results["parsers"][parser_name] = evaluate(directory, gt)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    for parser_name, data in results["parsers"].items():
        caps = data.get("capabilities", {})
        print("[%s] normalized 3/3=%s chunk 3/3=%s" % (
            parser_name, data.get("normalized_3of3"), data.get("chunk_3of3")))
        for name, info in caps.items():
            print("   %-24s %s" % (name, info["verdict"]))
    print("written:", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
