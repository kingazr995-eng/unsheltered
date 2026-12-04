"""C1-2A-B8：分块 v2 针对性测试。

覆盖六项缺陷修复：
1. 字符偏移精确（chunk.ranges 每段都是页文本逐字切片）；
2. 阅读顺序策略（column-major 默认；row-major 可切换且顺序不同）；
3. 表格区域独立成 chunk，不混入正文；
4. 页眉/页脚/注释分类（页脚进 page_artifacts、不产 chunk；注释保留）；
5. 跨页段落连续性（S2 无终止标点场景）；
6. 三级标题（level=1/2/3）。

不读取 A1/N1，不连数据库。缺少解析环境时跳过端到端。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTROL = os.path.join(ROOT, "env", "control")
GEN_S1 = os.path.join(ROOT, "scripts", "gen_s1_synthetic_cjk.py")
GEN_S2 = os.path.join(ROOT, "scripts", "gen_s2_synthetic.py")
PYMUPDF_PY = os.path.join(ROOT, ".parse-envs", "pymupdf", ".venv", "bin", "python")
PDFPLUMBER_PY = os.path.join(ROOT, ".parse-envs", "pdfplumber", ".venv", "bin", "python")


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _pipeline(py, parser, pdf, rundir):
    sha = _sha(str(pdf))
    params = os.path.join(CONTROL, "config", parser + ".json")
    for args in (
        ["run_parse.py", "--parser", parser, "--input", str(pdf), "--outdir", str(rundir),
         "--expect-sha256", sha, "--params", params],
        ["normalize.py", "--rundir", str(rundir)],
        ["chunking.py", "--rundir", str(rundir)],
    ):
        proc = subprocess.run([py, os.path.join(CONTROL, args[0])] + args[1:],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    return json.load(open(os.path.join(rundir, "chunks", "chunks.json")))


@pytest.fixture(scope="module")
def s1_runs(tmp_path_factory):
    if not (os.path.exists(PYMUPDF_PY) and os.path.exists(PDFPLUMBER_PY)):
        pytest.skip("解析环境不存在")
    base = tmp_path_factory.mktemp("b8s1")
    pdf = base / "s1.pdf"
    subprocess.run([PYMUPDF_PY, GEN_S1, "--out", str(pdf)], check=True, capture_output=True)
    runs = {}
    for parser, py in (("pymupdf", PYMUPDF_PY), ("pdfplumber", PDFPLUMBER_PY)):
        run_dir = base / parser / "run1"
        runs[parser] = _pipeline(py, parser, pdf, run_dir)
    return {"base": base, "pdf": pdf, "runs": runs}


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_ranges_are_exact_slices(s1_runs, parser):
    """C1 缺陷回归：每个 range 都必须是页文本的逐字切片。"""
    run_dir = s1_runs["base"] / parser / "run1"
    normalized = json.load(open(run_dir / "normalized" / "normalized.json"))
    pages = {p["page"]: p["text"] for p in normalized["pages"]}
    for chunk in s1_runs["runs"][parser]["chunks"]:
        text = pages[chunk["page_start"]]
        pieces = [text[start:end] for start, end in chunk["ranges"]]
        assert "\n".join(pieces) == chunk["text"], "chunk %d 的 ranges 无法回溯" % chunk["ordinal"]
        assert chunk["char_start"] == chunk["ranges"][0][0]
        assert chunk["char_end"] == chunk["ranges"][-1][1]


def test_column_major_default_and_row_major_switch(s1_runs):
    """C2：默认栏优先；显式 row-major 时顺序应变为行优先。"""
    for parser, py in (("pymupdf", PYMUPDF_PY), ("pdfplumber", PDFPLUMBER_PY)):
        run_dir = s1_runs["base"] / parser / "run1"
        columned = s1_runs["runs"][parser]
        assert columned["reading_order_strategy"] == "column-major"
        order = [c["ordinal"] for c in columned["chunks"] if "S1-COL-" in c["text"]]
        markers = [m for m in ("L1", "L2", "L3", "L4", "R1", "R2", "R3", "R4")
                   if any("S1-COL-%s" % m in c["text"] for c in columned["chunks"])]
        # 栏优先：所有 L 的 ordinal 小于所有 R
        left = [c["ordinal"] for c in columned["chunks"] if "S1-COL-L" in c["text"]]
        right = [c["ordinal"] for c in columned["chunks"] if "S1-COL-R" in c["text"]]
        assert max(left) < min(right), "%s 栏优先顺序不成立" % parser

        row_dir = s1_runs["base"] / parser / "row"
        shutil.copytree(str(run_dir), str(row_dir))
        subprocess.run([py, os.path.join(CONTROL, "chunking.py"), "--rundir", str(row_dir),
                        "--reading-order", "row-major"], check=True, capture_output=True)
        rowed = json.load(open(row_dir / "chunks" / "chunks.json"))
        row_left = [c["ordinal"] for c in rowed["chunks"] if "S1-COL-L" in c["text"]]
        row_right = [c["ordinal"] for c in rowed["chunks"] if "S1-COL-R" in c["text"]]
        assert rowed["reading_order_strategy"] == "row-major"
        # 行优先下左右交错，顺序应与栏优先不同
        assert (row_left, row_right) != (left, right)


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_table_chunk_isolated_from_body(s1_runs, parser):
    chunks = s1_runs["runs"][parser]["chunks"]
    table_cells = ["S1-TBL-11", "S1-TBL-12", "S1-TBL-21", "S1-TBL-22"]
    table_chunks = [c for c in chunks if all(cell in c["text"] for cell in table_cells)]
    assert len(table_chunks) == 1, "%s 表格应合并为 1 个 chunk" % parser
    body_chunks = [c for c in chunks if "S1-BODY-A" in c["text"] or "S1-BODY-B" in c["text"]]
    assert body_chunks, "正文 chunk 缺失"
    for chunk in body_chunks:
        assert not any(cell in chunk["text"] for cell in table_cells), "正文 chunk 混入表格文本"


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_header_footer_footnote_classification(s1_runs, parser):
    data = s1_runs["runs"][parser]
    assert not [c for c in data["chunks"] if c["text"].strip().startswith("Page ")]
    assert len(data["page_artifacts"]) == 6
    assert any(art.get("footer") for art in data["page_artifacts"].values())
    assert [c for c in data["chunks"] if c.get("role") == "header"]
    assert [c for c in data["chunks"] if c.get("role") == "footnote"]


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_three_level_headings(s1_runs, parser):
    chunks = s1_runs["runs"][parser]["chunks"]
    assert [c for c in chunks if c.get("level") == 1 and "Chapter 3" in c["text"]]
    assert [c for c in chunks if c.get("level") == 2 and "Section 3.1" in c["text"]]
    assert [c for c in chunks if c.get("level") == 3 and "Subsection 3.1.1" in c["text"]]


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_cross_page_continuation_link(tmp_path, parser):
    """C5：S2 第 1 页正文无终止标点 → 与第 2 页首段建立 continuation 链接。"""
    py = PYMUPDF_PY if parser == "pymupdf" else PDFPLUMBER_PY
    if not os.path.exists(py):
        pytest.skip("解析环境不存在")
    pdf = tmp_path / "s2.pdf"
    # 生成器需要 pymupdf，统一用 pymupdf venv 生成，再用目标解析器跑管线
    subprocess.run([PYMUPDF_PY, GEN_S2, "--out", str(pdf)], check=True, capture_output=True)
    data = _pipeline(py, parser, pdf, tmp_path / parser / "run1")
    part1 = next(c for c in data["chunks"] if "S2-XPAGE-001" in c["text"])
    part2 = next(c for c in data["chunks"] if "S2-XPAGE-002" in c["text"])
    assert part1["page_start"] == 1 and part2["page_start"] == 2
    assert part1.get("continued_by") == part2["ordinal"]
    assert part2.get("continuation_of") == part1["ordinal"]
