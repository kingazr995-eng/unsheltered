#!/usr/bin/env python3
"""C1-2A-B4 统一解析入口。

用法（必须用对应解析器 venv 的解释器运行）：

    .parse-envs/pymupdf/.venv/bin/python env/control/run_parse.py \
        --parser pymupdf --input artifacts/b4/synthetic.pdf \
        --outdir artifacts/b4/synthetic/pymupdf/run1 \
        --expect-sha256 <64 hex>   # 可选：给定时校验输入

设计要点：
1. 环境钉死：TZ=UTC / LC_ALL=C / PYTHONHASHSEED=0，缺失时自动 re-exec；
2. 原始输出只写一次并 chmod 0444（raw/ 之后不可覆盖）；
3. meta.json **故意**记录时间/主机/路径/版本——用于证明 raw 哈希允许跨轮不同；
4. 表格同时记录两套 API：
   - PyMuPDF: page.find_tables() → TableFinder.tables，每表 bbox/row_count/col_count/extract()；
   - pdfplumber: page.find_tables() → Table（bbox/rows/columns/cells）+ extract_tables() 文本。
5. 只读取 PDF，不写数据库、不改任何项目文件。
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import resource
import socket
import sys
import time
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402

PINNED = {"TZ": "UTC", "LC_ALL": "C", "LC_CTYPE": "C", "PYTHONHASHSEED": "0"}


def _ensure_env() -> None:
    missing = {k: v for k, v in PINNED.items() if os.environ.get(k) != v}
    if not missing:
        return
    env = dict(os.environ)
    env.update(PINNED)
    os.execve(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:], env)


def _versions() -> Dict[str, str]:
    out = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"]
        if name:
            out[name] = dist.version
    return dict(sorted(out.items()))


def _extract_pymupdf(path: str) -> Dict[str, Any]:
    import pymupdf

    doc = pymupdf.open(path)
    pages: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    images: List[Dict[str, Any]] = []
    for index, page in enumerate(doc):
        for info in page.get_image_info():
            images.append({"page": index + 1, "bbox": list(info.get("bbox", [])),
                           "kind": "image"})
        text = page.get_text("text")
        blocks = []
        # 逐行取 bbox（段落级 block 会丢失行/表格行位置，B-9A 修正）
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                line_text = "".join(span.get("text", "") for span in spans).strip()
                if not line_text:
                    continue
                size = max((span.get("size") or 0) for span in spans) if spans else 0
                blocks.append({"bbox": list(line.get("bbox", [])), "text": line_text,
                               "size": round(float(size), 1)})
        pages.append({"page": index + 1, "text": text, "blocks": blocks})

        finder = page.find_tables()
        for table in getattr(finder, "tables", []):
            tables.append({
                "page": index + 1,
                "api": "find_tables",
                "bbox": list(table.bbox),
                "row_count": table.row_count,
                "col_count": table.col_count,
                "cells": table.extract(),
            })
    version = getattr(pymupdf, "__version__", "unknown")
    doc.close()
    return {"parser": "pymupdf", "parser_version": version, "page_count": len(pages),
            "pages": pages, "tables": tables, "images": images}


def _extract_pdfplumber(path: str) -> Dict[str, Any]:
    import pdfplumber

    pages: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    images: List[Dict[str, Any]] = []
    with pdfplumber.open(path) as pdf:
        for index, page in enumerate(pdf.pages):
            for img in page.images or []:
                images.append({"page": index + 1,
                               "bbox": [img.get("x0"), img.get("top"), img.get("x1"), img.get("bottom")],
                               "kind": "image"})
            text = page.extract_text() or ""
            words = page.extract_words() or []
            blocks = [{"bbox": [w["x0"], w["top"], w["x1"], w["bottom"]], "text": w["text"]}
                      for w in words]
            pages.append({"page": index + 1, "text": text, "blocks": blocks})

            for table in page.find_tables():
                tables.append({
                    "page": index + 1,
                    "api": "find_tables",
                    "bbox": list(table.bbox),
                    "row_count": len(table.rows),
                    "col_count": len(table.columns),
                    "cell_count": len(table.cells),
                    "cells": table.extract(),
                })
            for grid in page.extract_tables():
                tables.append({"page": index + 1, "api": "extract_tables", "cells": grid})
    version = getattr(pdfplumber, "__version__", "unknown")
    return {"parser": "pdfplumber", "parser_version": version, "page_count": len(pages),
            "pages": pages, "tables": tables, "images": images}


def main(argv: List[str] = None) -> int:
    _ensure_env()
    parser = argparse.ArgumentParser(description="C1-2A-B4 统一解析入口")
    parser.add_argument("--parser", required=True, choices=["pymupdf", "pdfplumber"])
    parser.add_argument("--input", required=True)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--expect-sha256", default=None)
    parser.add_argument("--params", default=None, help="参数 JSON 路径（原样复制进产物）")
    args = parser.parse_args(argv)

    if not os.path.isfile(args.input):
        print("输入不存在：%s" % args.input, file=sys.stderr)
        return 2
    input_sha = _common.sha256_file(args.input)
    if args.expect_sha256 and args.expect_sha256 != input_sha:
        print("输入 SHA-256 不匹配：期望 %s，实际 %s" % (args.expect_sha256, input_sha), file=sys.stderr)
        return 3

    params: Dict[str, Any] = {}
    if args.params:
        with open(args.params, encoding="utf-8") as fh:
            params = json.load(fh)

    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    t0 = time.monotonic()
    if args.parser == "pymupdf":
        result = _extract_pymupdf(args.input)
    else:
        result = _extract_pdfplumber(args.input)
    wall_ms = int((time.monotonic() - t0) * 1000)
    peak_rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    raw_dir = os.path.join(args.outdir, "raw")
    meta = {
        "parser": args.parser,
        "parser_version": result["parser_version"],
        "run_started_at": started_at,
        "host": socket.gethostname(),
        "os": platform.platform(),
        "cwd": os.getcwd(),
        "input_path": os.path.abspath(args.input),
        "input_sha256": input_sha,
        "wall_ms": wall_ms,
        "peak_rss_kb": peak_rss_kb,
        "python": sys.version.split()[0],
        "versions": _versions(),
        "params": params,
    }
    raw_hashes = {
        "pages.json": _common.write_json_readonly(os.path.join(raw_dir, "pages.json"),
                                                 {"pages": result["pages"], "page_count": result["page_count"]}),
        "tables.json": _common.write_json_readonly(os.path.join(raw_dir, "tables.json"),
                                                  {"tables": result["tables"]}),
        "meta.json": _common.write_json_readonly(os.path.join(raw_dir, "meta.json"), meta),
        "images.json": _common.write_json_readonly(os.path.join(raw_dir, "images.json"),
                                                   {"images": result.get("images", [])}),
    }

    evidence = {
        "schema": "c1-2a-b4-run/v1",
        "parser": args.parser,
        "parser_version": result["parser_version"],
        "input": {"path": os.path.abspath(args.input), "sha256": input_sha},
        "params": params,
        "raw_hashes": raw_hashes,
        "wall_ms": wall_ms,
        "peak_rss_kb": peak_rss_kb,
        "python": sys.version.split()[0],
        "pinned_env": dict(PINNED),
    }
    ev_path = os.path.join(args.outdir, "evidence.json")
    with open(ev_path, "w", encoding="utf-8") as fh:
        json.dump(evidence, fh, ensure_ascii=False, sort_keys=True, indent=2)

    print("parser=%s version=%s pages=%d tables=%d wall_ms=%d" % (
        args.parser, result["parser_version"], result["page_count"], len(result["tables"]), wall_ms))
    print("raw:", raw_dir, "(read-only)")
    print("evidence:", ev_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
