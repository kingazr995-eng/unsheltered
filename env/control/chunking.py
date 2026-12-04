#!/usr/bin/env python3
"""C1-2A-B4 参考分块规则 v1。

用法：
    python env/control/chunking.py --rundir artifacts/b4/synthetic/pymupdf/run1

规则：
1. 页脚行 `Page N` 丢弃；
2. 标题识别：`^Chapter \\d+` → chapter；`^Section \\d+\\.\\d+` → section；
3. 其余行合并为 paragraph，累计到 400 字符上限；
4. 超限时优先在句末（`. ` / `! ` / `? `）切分，找不到再按空格切；
5. 每个 chunk 记录所在页、字符偏移（相对于该页规范化文本）、kind、标题；
6. 只读 normalized/，写 chunks/；前后校验 normalized.json 未被改动。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402

CHUNKING_RULES_VERSION = "v1"
MAX_CHARS = 400
FOOTER = re.compile(r"^Page \d+$")
CHAPTER = re.compile(r"^Chapter \d+\b")
SECTION = re.compile(r"^Section \d+\.\d+\b")
SENTENCE_END = re.compile(r"[.!?]\s")


def _split_long(text: str, limit: int) -> List[str]:
    """按句末优先切分；退化到空格切分。"""
    parts: List[str] = []
    rest = text
    while len(rest) > limit:
        window = rest[:limit]
        cut = -1
        for match in SENTENCE_END.finditer(window):
            cut = match.end()
        if cut <= 0:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]


def chunk_document(normalized: Dict[str, Any]) -> Dict[str, Any]:
    chunks: List[Dict[str, Any]] = []
    ordinal = 0
    for page in normalized.get("pages", []):
        page_no = page["page"]
        text = page.get("text", "")
        offset = 0
        buffer: List[str] = []
        buffer_start = 0
        heading = None
        kind = "paragraph"

        def flush() -> None:
            nonlocal ordinal, buffer, buffer_start, heading, kind
            if not buffer:
                return
            body = " ".join(buffer).strip()
            buffer = []
            if not body:
                return
            for piece in _split_long(body, MAX_CHARS):
                if not piece:
                    continue
                start = text.find(piece, buffer_start)
                if start < 0:
                    start = buffer_start
                record = {
                    "ordinal": ordinal,
                    "page_start": page_no,
                    "page_end": page_no,
                    "kind": kind,
                    "text": piece,
                    "char_start": start,
                    "char_end": start + len(piece),
                }
                if kind in ("chapter", "section") and heading:
                    record["heading"] = heading
                chunks.append(record)
                ordinal += 1

        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            line_start = text.find(stripped, offset)
            if line_start < 0:
                line_start = offset
            offset = line_start + len(stripped)

            if FOOTER.match(stripped):
                continue
            if CHAPTER.match(stripped):
                flush()
                kind, heading = "chapter", stripped
                buffer_start = line_start
                buffer = [stripped]
                continue
            if SECTION.match(stripped):
                flush()
                kind, heading = "section", stripped
                buffer_start = line_start
                buffer = [stripped]
                continue
            if not buffer:
                buffer_start = line_start
                kind = "paragraph"
                heading = None
            buffer.append(stripped)
            if len(" ".join(buffer)) >= MAX_CHARS:
                flush()
        flush()

    return {
        "chunking_rules_version": CHUNKING_RULES_VERSION,
        "parser": normalized.get("parser"),
        "chunk_count": len(chunks),
        "chunks": chunks,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="C1-2A-B4 参考分块")
    parser.add_argument("--rundir", required=True)
    args = parser.parse_args(argv)

    norm_path = os.path.join(args.rundir, "normalized", "normalized.json")
    before = _common.sha256_file(norm_path)
    with open(norm_path, encoding="utf-8") as fh:
        normalized = json.load(fh)

    result = chunk_document(normalized)

    out_dir = os.path.join(args.rundir, "chunks")
    os.makedirs(out_dir, exist_ok=True)
    data = _common.canonical_bytes(result) + b"\n"
    with open(os.path.join(out_dir, "chunks.json"), "wb") as fh:
        fh.write(data)
    digest = _common.sha256_bytes(data)
    with open(os.path.join(out_dir, "sha256.txt"), "w", encoding="utf-8") as fh:
        fh.write(digest + "\n")

    after = _common.sha256_file(norm_path)
    if before != after:
        raise SystemExit("normalized.json 在分块过程中被改动，拒绝继续")

    print("chunk_count=%d chunk_sha256=%s" % (result["chunk_count"], digest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
