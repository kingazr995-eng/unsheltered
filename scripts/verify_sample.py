#!/usr/bin/env python3
"""C1-2A-B5 样本身份核验（只读，不提取正文）。

用途：对 A1/N1 样本做"文件身份"核验——存在性、SHA-256、大小、PDF 头、页数、元数据。
**不提取正文、不解析内容、不发送任何数据。**

用法（建议用带 pymupdf 的解析器解释器，页数更准确）：

    .parse-envs/pymupdf/.venv/bin/python scripts/verify_sample.py \
        --sample a1 --path /path/to/a1.pdf \
        --expect-sha256 821c1fc3... \
        --out env/evidence/b5-a1-identity.json

退出码：0 通过；2 文件缺失/非普通文件；3 SHA 不一致；4 不是 PDF。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def page_count(path: str):
    """优先用 pymupdf（只读文档结构）；不可用时退化为正则计数并标记 approximate。"""
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(path)
        try:
            count = doc.page_count
            metadata = {k: doc.metadata.get(k) for k in ("title", "author", "producer", "creationDate")}
        finally:
            doc.close()
        return count, metadata, "pymupdf"
    except Exception:
        pass
    with open(path, "rb") as fh:
        data = fh.read()
    count = len(re.findall(rb"/Type\s*/Page[^s]", data))
    return count, {}, "regex-approximate"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="B-5 样本身份核验（只读）")
    parser.add_argument("--sample", required=True, choices=["a1", "n1"])
    parser.add_argument("--path", required=True)
    parser.add_argument("--expect-sha256", required=True)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    record = {
        "schema": "c1-2a-b5-sample-identity/v1",
        "sample": args.sample,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "path": os.path.abspath(args.path),
        "expected_sha256": args.expect_sha256,
        "result": None,
        "content_extracted": False,
        "external_transfer": False,
    }

    if not os.path.exists(args.path):
        record["result"] = "FILE_MISSING"
        _write(args.out, record)
        print("文件不存在：%s" % args.path, file=sys.stderr)
        return 2
    if not os.path.isfile(args.path):
        record["result"] = "NOT_A_FILE"
        _write(args.out, record)
        print("不是普通文件：%s" % args.path, file=sys.stderr)
        return 2

    size = os.path.getsize(args.path)
    record["size_bytes"] = size
    with open(args.path, "rb") as fh:
        header = fh.read(8)
    record["header_hex"] = header.hex()
    if not header.startswith(b"%PDF-"):
        record["result"] = "NOT_A_PDF"
        _write(args.out, record)
        print("不是 PDF（头字节 %r）" % header, file=sys.stderr)
        return 4

    actual = sha256_file(args.path)
    record["actual_sha256"] = actual
    count, metadata, method = page_count(args.path)
    record["page_count"] = count
    record["page_count_method"] = method
    record["metadata"] = metadata

    if actual != args.expect_sha256:
        record["result"] = "SHA_MISMATCH"
        _write(args.out, record)
        print("SHA-256 不一致：期望 %s，实际 %s" % (args.expect_sha256, actual), file=sys.stderr)
        return 3

    record["result"] = "OK"
    _write(args.out, record)
    print("OK %s: sha256=%s size=%d pages=%d(%s)" % (
        args.sample, actual[:16] + "…", size, count, method))
    return 0


def _write(path, record) -> None:
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


if __name__ == "__main__":
    raise SystemExit(main())
