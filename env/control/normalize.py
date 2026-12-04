#!/usr/bin/env python3
"""C1-2A-B4 规范化器（规则 v1）。

用法：
    python env/control/normalize.py --rundir artifacts/b4/synthetic/pymupdf/run1

行为：
- 只读 raw/，只写 normalized/；
- 运行前后校验 raw 文件哈希不变（变了就报错退出，绝不"就地修"）；
- 按规则 v1 剥离易变字段、替换时间戳/路径/UUID、统一浮点与空白；
- 输出 normalized.json（规范 JSON）+ sha256.txt + replacements.json。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def normalize(rundir: str) -> Dict[str, Any]:
    raw_dir = os.path.join(rundir, "raw")
    # 先拍快照再读文件：若读取阶段 raw 被改动，也能在结束时发现（防"就地修"）
    before = {name: _common.sha256_file(os.path.join(raw_dir, name))
              for name in sorted(os.listdir(raw_dir)) if name.endswith(".json")}

    pages_raw = _load(os.path.join(raw_dir, "pages.json"))
    tables_raw = _load(os.path.join(raw_dir, "tables.json"))
    meta_raw = _load(os.path.join(raw_dir, "meta.json"))

    counters: Dict[str, int] = {}

    def clean_text(value: str) -> str:
        return _common.normalize_text(value, counters)

    pages = []
    for page in pages_raw.get("pages", []):
        pages.append({
            "page": page["page"],
            "text": clean_text(page.get("text", "")),
            "blocks": [{"bbox": _common.round_floats(b.get("bbox", [])),
                        "text": clean_text(b.get("text", ""))} for b in page.get("blocks", [])],
        })

    tables = []
    for table in tables_raw.get("tables", []):
        tables.append({
            "page": table.get("page"),
            "api": table.get("api"),
            "bbox": _common.round_floats(table.get("bbox", [])),
            "row_count": table.get("row_count"),
            "col_count": table.get("col_count"),
            "cell_count": table.get("cell_count"),
            "cells": [[clean_text(c) if isinstance(c, str) else c for c in row]
                      for row in table.get("cells", [])],
        })

    stable_meta = _common.strip_volatile_meta(meta_raw)
    normalized = {
        "rules_version": _common.RULES_VERSION,
        "parser": stable_meta.get("parser"),
        "page_count": pages_raw.get("page_count"),
        "pages": pages,
        "tables": tables,
    }

    after = {name: _common.sha256_file(os.path.join(raw_dir, name))
             for name in sorted(os.listdir(raw_dir)) if name.endswith(".json")}
    if before != after:
        raise SystemExit("raw 在规范化过程中被改动，拒绝继续：%r != %r" % (before, after))

    out_dir = os.path.join(rundir, "normalized")
    os.makedirs(out_dir, exist_ok=True)
    data = _common.canonical_bytes(normalized) + b"\n"
    out_path = os.path.join(out_dir, "normalized.json")
    with open(out_path, "wb") as fh:
        fh.write(data)
    digest = _common.sha256_bytes(data)
    with open(os.path.join(out_dir, "sha256.txt"), "w", encoding="utf-8") as fh:
        fh.write(digest + "\n")
    with open(os.path.join(out_dir, "replacements.json"), "w", encoding="utf-8") as fh:
        json.dump({"rules_version": _common.RULES_VERSION,
                   "raw_sha256": before, "replacements": dict(sorted(counters.items()))},
                  fh, ensure_ascii=False, indent=2, sort_keys=True)
    return {"normalized_sha256": digest, "raw_hashes": before, "replacements": counters}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="C1-2A-B4 规范化器")
    parser.add_argument("--rundir", required=True)
    args = parser.parse_args(argv)
    result = normalize(args.rundir)
    print("normalized_sha256:", result["normalized_sha256"])
    print("replacements:", result["replacements"] or "无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
