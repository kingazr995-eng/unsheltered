#!/usr/bin/env python3
"""C1-2A-B8：S2 合成样本（跨页段落连续性 + 行优先对照）。

与 S1 的区别：
- 第 1 页正文以**无终止标点**结尾（模拟跨页断句），第 2 页承接；
- 用于验证 chunking v2 的 continued_by / continuation_of 链接；
- 不包含任何真实内容。

用法：
    .parse-envs/pymupdf/.venv/bin/python scripts/gen_s2_synthetic.py --out artifacts/b8/s2.pdf
"""
from __future__ import annotations

import argparse
import os


def build(path: str) -> None:
    import pymupdf

    doc = pymupdf.open()
    font = "china-s"

    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 56), "S2-HEADER-001", fontname=font, fontsize=9)
    p1.insert_text((72, 120), "Chapter 1 S2 Continuation", fontname=font, fontsize=16)
    p1.insert_text((72, 160), "S2-XPAGE-001 跨页段落前半部分，本句故意没有句号", fontname=font, fontsize=12)
    p1.insert_text((72, 812), "Page 1", fontname=font, fontsize=9)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 56), "S2-HEADER-001", fontname=font, fontsize=9)
    p2.insert_text((72, 120), "S2-XPAGE-002 后半部分承接上一页并结束。", fontname=font, fontsize=12)
    p2.insert_text((72, 160), "S2-END 独立段落。", fontname=font, fontsize=12)
    p2.insert_text((72, 812), "Page 2", fontname=font, fontsize=9)

    out_dir = os.path.dirname(os.path.abspath(path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    doc.save(path, deflate=True)
    doc.close()
    print("written: %s" % path)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 S2 跨页合成样本")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    build(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
