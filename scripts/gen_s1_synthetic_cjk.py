#!/usr/bin/env python3
"""C1-2A-B5-R3-S1：生成中文复杂排版合成样本（无版权正文）。

设计原则：
- 全部文字为自造占位内容（唯一编号 + 中文例句），不含任何真实出版物文字；
- 使用 PyMuPDF 内置 CJK 字体（fontname="china-s"）。实测该字体在输出 PDF 中
  **不嵌入字库**（无 FontFile），因此样本不携带任何字体软件，可安全提交/分发；
- 6 页，各自承担一项能力验证，区域之间用唯一标记隔离：

  P1  CJK 字符偏移与换行（S1-CJK-001..003）+ 脚注（S1-NOTE-001）
  P2  多栏阅读顺序（左栏 S1-COL-L1..L4 / 右栏 S1-COL-R1..R4）
  P3  表格与正文分离（S1-BODY-A / 表格 S1-TBL-* / S1-BODY-B）
  P4  跨页段落前半（S1-XPAGE-001）
  P5  跨页段落后半（S1-XPAGE-002）+ 仅本页段落（S1-XPAGE-END）
  P6  复杂标题层级（Chapter 3 / Section 3.1 / Subsection 3.1.1 + S1-H-P）

每页含页眉 S1-HEADER-001 与页脚 Page N。

用法：
    .parse-envs/pymupdf/.venv/bin/python scripts/gen_s1_synthetic_cjk.py --out artifacts/s1/s1.pdf
"""
from __future__ import annotations

import argparse
import os


def build(path: str) -> None:
    import pymupdf

    doc = pymupdf.open()
    font = "china-s"

    def new_page(page_no: int):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 56), "S1-HEADER-001", fontname=font, fontsize=9)
        page.insert_text((72, 812), "Page %d" % page_no, fontname=font, fontsize=9)
        return page

    # ---------------- P1：CJK 偏移与换行 ----------------
    p1 = new_page(1)
    p1.insert_text((72, 120), "S1-CJK-001 中文字符偏移测试第一行，含标点：，。！？", fontname=font, fontsize=13)
    p1.insert_text((72, 150), "S1-CJK-002 第二行用于验证换行与字符边界是否完整。", fontname=font, fontsize=13)
    p1.insert_text((72, 180), "S1-CJK-003 第三行混排 English 与数字 2022，结束。", fontname=font, fontsize=13)
    p1.insert_text((72, 770), "S1-NOTE-001 注1：这是合成脚注文本，用于验证注释行是否被保留。", fontname=font, fontsize=10)

    # ---------------- P2：多栏阅读顺序 ----------------
    p2 = new_page(2)
    p2.insert_text((72, 120), "S1-COL-CAPTION 双栏阅读顺序测试", fontname=font, fontsize=12)
    left = ["S1-COL-L1 左栏第一行", "S1-COL-L2 左栏第二行", "S1-COL-L3 左栏第三行", "S1-COL-L4 左栏第四行"]
    right = ["S1-COL-R1 右栏第一行", "S1-COL-R2 右栏第二行", "S1-COL-R3 右栏第三行", "S1-COL-R4 右栏第四行"]
    for i, text in enumerate(left):
        p2.insert_text((72, 170 + i * 30), text, fontname=font, fontsize=11)
    for i, text in enumerate(right):
        p2.insert_text((330, 170 + i * 30), text, fontname=font, fontsize=11)

    # ---------------- P3：表格与正文分离 ----------------
    p3 = new_page(3)
    p3.insert_text((72, 120), "S1-BODY-A 表前段落，用于验证正文与表格的边界。", fontname=font, fontsize=11)
    top, left_x, cw, ch = 200, 72, 150, 40
    p3.draw_rect(pymupdf.Rect(left_x, top, left_x + cw * 2, top + ch * 2), color=(0, 0, 0), width=1)
    p3.draw_line(pymupdf.Point(left_x + cw, top), pymupdf.Point(left_x + cw, top + ch * 2), color=(0, 0, 0), width=1)
    p3.draw_line(pymupdf.Point(left_x, top + ch), pymupdf.Point(left_x + cw * 2, top + ch), color=(0, 0, 0), width=1)
    p3.insert_text((left_x + 10, top + 25), "S1-TBL-11", fontname=font, fontsize=11)
    p3.insert_text((left_x + cw + 10, top + 25), "S1-TBL-12", fontname=font, fontsize=11)
    p3.insert_text((left_x + 10, top + ch + 25), "S1-TBL-21", fontname=font, fontsize=11)
    p3.insert_text((left_x + cw + 10, top + ch + 25), "S1-TBL-22", fontname=font, fontsize=11)
    p3.insert_text((72, 320), "S1-BODY-B 表后段落，用于验证表格后的正文仍可独立识别。", fontname=font, fontsize=11)

    # ---------------- P4/P5：跨页段落 ----------------
    p4 = new_page(4)
    p4.insert_text((72, 120), "S1-XPAGE-001 跨页段落前半部分：本段在第四页开始，应当", fontname=font, fontsize=12)
    p4.insert_text((72, 150), "在下一页继续。此处仅保留前半句标记。", fontname=font, fontsize=12)
    p5 = new_page(5)
    p5.insert_text((72, 120), "S1-XPAGE-002 跨页段落后半部分：本段承接上一页的标记。", fontname=font, fontsize=12)
    p5.insert_text((72, 150), "S1-XPAGE-END 本页独立段落，用于区分跨页段落与普通段落。", fontname=font, fontsize=12)

    # ---------------- P6：复杂标题层级 ----------------
    p6 = new_page(6)
    p6.insert_text((72, 120), "Chapter 3 S1 Hierarchy", fontname=font, fontsize=17)
    p6.insert_text((72, 160), "Section 3.1 S1-SUB", fontname=font, fontsize=13)
    p6.insert_text((72, 195), "Subsection 3.1.1 S1-SUBSUB", fontname=font, fontsize=11)
    p6.insert_text((72, 240), "S1-H-P 标题层级下的正文段落，用于验证层级与正文的区分。", fontname=font, fontsize=11)

    out_dir = os.path.dirname(os.path.abspath(path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    doc.save(path, deflate=True)
    doc.close()
    print("written: %s" % path)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 S1 中文合成样本")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    build(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
