#!/usr/bin/env python3
"""生成最小合成 PDF（纯标准库，无第三方内容、无版权材料）。

用途：C1-2A-B4 控制层自测。内容全部是自造英文占位文本，
不包含任何真实书籍、年鉴或受版权保护材料。

结构（3 页）：
  P1: 书名 + "Chapter 1 Introduction" + 两段正文 + 页脚
  P2: "Section 1.1 Data" + 两段正文 + 一个 2x2 线条表格 + 页脚
  P3: "Chapter 2 Method" + 一段正文 + 页脚

只用 Helvetica（ASCII），不涉及 CJK 字体嵌入；中文能力属于真实样本阶段的事，
不在本脚本范围内。
"""
from __future__ import annotations

import argparse
import os


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


class _Page:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def text(self, x: int, y: int, size: int, s: str) -> "_Page":
        self.ops.append("BT /F1 %d Tf %d %d Td (%s) Tj ET" % (size, x, y, _escape(s)))
        return self

    def line(self, x1: int, y1: int, x2: int, y2: int, width: int = 1) -> "_Page":
        self.ops.append("%d w %d %d m %d %d l S" % (width, x1, y1, x2, y2))
        return self

    def rect(self, x: int, y: int, w: int, h: int, width: int = 1) -> "_Page":
        self.ops.append("%d w %d %d %d %d re S" % (width, x, y, w, h))
        return self

    def stream(self) -> bytes:
        return ("\n".join(self.ops) + "\n").encode("latin-1")


def build_pdf() -> bytes:
    pages = []

    p1 = _Page().text(72, 760, 22, "Synthetic Parsing Fixture")
    p1.text(72, 730, 11, "C1-2A-B4 control layer self-test. No third-party content.")
    p1.text(72, 690, 16, "Chapter 1 Introduction")
    p1.text(72, 660, 11, "The purpose of this fixture is to exercise the parsing")
    p1.text(72, 645, 11, "control layer. Every sentence is synthetic.")
    p1.text(72, 615, 11, "A second paragraph verifies paragraph merging and page")
    p1.text(72, 600, 11, "boundaries. It stays on a single page on purpose.")
    p1.text(72, 60, 9, "Page 1")
    pages.append(p1)

    p2 = _Page().text(72, 730, 15, "Section 1.1 Data")
    p2.text(72, 700, 11, "This section contains a simple ruled table so that table")
    p2.text(72, 685, 11, "APIs have explicit geometry to detect.")
    # 2x2 表格（线条 + 单元格文本）
    top, left, cw, ch = 640, 72, 180, 40
    p2.rect(left, top - ch * 2, cw * 2, ch * 2)
    p2.line(left + cw, top, left + cw, top - ch * 2)
    p2.line(left, top - ch, left + cw * 2, top - ch)
    p2.text(left + 10, top - 25, 11, "Column A")
    p2.text(left + cw + 10, top - 25, 11, "Column B")
    p2.text(left + 10, top - ch - 25, 11, "1")
    p2.text(left + cw + 10, top - ch - 25, 11, "2")
    p2.text(72, 540, 11, "A trailing paragraph follows the table and should remain")
    p2.text(72, 525, 11, "a separate block from the table content.")
    p2.text(72, 60, 9, "Page 2")
    pages.append(p2)

    p3 = _Page().text(72, 730, 16, "Chapter 2 Method")
    p3.text(72, 700, 11, "The final page exists to test multi-page chunk ordering.")
    p3.text(72, 685, 11, "It ends the synthetic document.")
    p3.text(72, 60, 9, "Page 3")
    pages.append(p3)

    # ---- 组装 PDF ----
    objects: list[bytes] = []
    page_ids = []
    content_ids = []
    for _ in pages:
        content_ids.append(len(objects) + 1)
        objects.append(b"")  # 占位，稍后填 stream
        page_ids.append(len(objects) + 1)
        objects.append(b"")  # 占位，稍后填 page dict

    font_id = len(objects) + 1
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objects) + 1
    objects.append(b"")

    for idx, page in enumerate(pages):
        body = page.stream()
        objects[content_ids[idx] - 1] = (
            b"<< /Length %d >>\nstream\n" % len(body) + body + b"endstream"
        )
        objects[page_ids[idx] - 1] = (
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (pages_id, font_id, content_ids[idx])
        )
    kids = b" ".join(b"%d 0 R" % pid for pid in page_ids)
    objects[pages_id - 1] = (
        b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(page_ids)
    )
    catalog_id = len(objects) + 1
    objects.append(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n" % (len(objects) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += (
        b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, catalog_id, xref_at)
    )
    return bytes(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 C1-2A-B4 合成 PDF")
    parser.add_argument("--out", required=True, help="输出路径")
    args = parser.parse_args()
    data = build_pdf()
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "wb") as fh:
        fh.write(data)
    print("written: %s (%d bytes)" % (args.out, len(data)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
