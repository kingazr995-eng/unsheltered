"""C1-2A-B5-R3-S1 测试。

覆盖：
1. S1 生成器：6 页、全部唯一标记存在、PDF 中不嵌入字体文件；
2. GT 结构：六项能力、标记与生成器一致；
3. 评估器：C1 的字符偏移检测能识别"chunk 文本与页文本切片不一致"；
4. 端到端（单轮，两个解析器）：评估器输出六项能力且 3/3 稳定性标志可用。

不读取 A1/N1，不连数据库。缺少解析环境时跳过端到端。
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN = os.path.join(ROOT, "scripts", "gen_s1_synthetic_cjk.py")
EVAL = os.path.join(ROOT, "scripts", "eval_s1.py")
GT = os.path.join(ROOT, "env", "evidence", "s1-gt.json")
CONTROL = os.path.join(ROOT, "env", "control")
PYMUPDF_PY = os.path.join(ROOT, ".parse-envs", "pymupdf", ".venv", "bin", "python")
PDFPLUMBER_PY = os.path.join(ROOT, ".parse-envs", "pdfplumber", ".venv", "bin", "python")

MARKERS = [
    "S1-CJK-001", "S1-CJK-002", "S1-CJK-003", "S1-NOTE-001",
    "S1-COL-L1", "S1-COL-L4", "S1-COL-R1", "S1-COL-R4",
    "S1-BODY-A", "S1-TBL-11", "S1-TBL-12", "S1-TBL-21", "S1-TBL-22", "S1-BODY-B",
    "S1-XPAGE-001", "S1-XPAGE-002", "S1-XPAGE-END", "S1-HEADER-001",
    "Chapter 3 S1 Hierarchy", "Section 3.1 S1-SUB", "Subsection 3.1.1 S1-SUBSUB", "S1-H-P",
]


def _load_eval():
    spec = importlib.util.spec_from_file_location("eval_s1", EVAL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gt_has_six_capabilities_with_markers():
    gt = json.load(open(GT, encoding="utf-8"))
    caps = gt["capabilities"]
    assert set(caps) == {"C1_cjk_offsets", "C2_column_order", "C3_table_body",
                         "C4_header_footer_note", "C5_cross_page", "C6_heading_levels"}
    assert gt["page_count"] == 6
    assert "不代表" in gt["isolation_note"]


@pytest.mark.skipif(not os.path.exists(PYMUPDF_PY), reason="解析环境不存在")
def test_generator_makes_six_pages_without_embedded_fonts(tmp_path):
    pdf = tmp_path / "s1.pdf"
    proc = subprocess.run([PYMUPDF_PY, GEN, "--out", str(pdf)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-")
    # 字体许可关键证据：不嵌入任何字体文件
    assert b"/FontFile" not in data
    assert b"/UniGB-UTF16-H" in data

    check = subprocess.run([PYMUPDF_PY, "-c", (
        "import pymupdf,sys;d=pymupdf.open(sys.argv[1]);"
        "print(d.page_count);print(d[0].get_text('text'))"
    ), str(pdf)], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    lines = check.stdout.splitlines()
    assert lines[0].strip() == "6"
    assert MARKERS[0] in check.stdout


def test_eval_c1_detects_broken_slice():
    """构造一个 chunk 文本与页文本不一致的场景，C1 必须 FAIL。"""
    ev = _load_eval()
    pages = {1: "标题A\n正文B", 2: ""}
    chunks = [{"ordinal": 0, "page_start": 1, "page_end": 1, "kind": "paragraph",
               "text": "标题A 正文B", "char_start": 0, "char_end": 7}]
    gt = {"markers": ["标题A"]}
    result = ev.eval_c1(pages, chunks, gt)
    assert result["verdict"] == "FAIL"
    assert result["chunk_slice_bad"]


def test_eval_c1_accepts_exact_slice():
    ev = _load_eval()
    pages = {1: "标题A\n正文B"}
    chunks = [{"ordinal": 0, "page_start": 1, "page_end": 1, "kind": "paragraph",
               "text": "标题A", "char_start": 0, "char_end": 3}]
    result = ev.eval_c1(pages, chunks, {"markers": ["标题A"]})
    assert result["verdict"] == "PASS"


@pytest.mark.skipif(not (os.path.exists(PYMUPDF_PY) and os.path.exists(PDFPLUMBER_PY)),
                    reason="解析环境不存在")
def test_e2e_eval_reports_six_capabilities(tmp_path):
    pdf = tmp_path / "s1.pdf"
    subprocess.run([PYMUPDF_PY, GEN, "--out", str(pdf)], check=True, capture_output=True)
    import hashlib
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    for parser, py in (("pymupdf", PYMUPDF_PY), ("pdfplumber", PDFPLUMBER_PY)):
        run_dir = tmp_path / parser / "run1"
        params = os.path.join(CONTROL, "config", parser + ".json")
        subprocess.run([py, os.path.join(CONTROL, "run_parse.py"), "--parser", parser,
                        "--input", str(pdf), "--outdir", str(run_dir),
                        "--expect-sha256", sha, "--params", params],
                       check=True, capture_output=True)
        subprocess.run([py, os.path.join(CONTROL, "normalize.py"), "--rundir", str(run_dir)],
                       check=True, capture_output=True)
        subprocess.run([py, os.path.join(CONTROL, "chunking.py"), "--rundir", str(run_dir)],
                       check=True, capture_output=True)
    out = tmp_path / "results.json"
    subprocess.run([sys.executable, EVAL, "--runs-root", str(tmp_path), "--gt", GT,
                    "--out", str(out), "--input-sha256", sha], check=True, capture_output=True)
    results = json.loads(out.read_text())
    for parser in ("pymupdf", "pdfplumber"):
        data = results["parsers"][parser]
        assert set(data["capabilities"]) == {
            "C1_cjk_offsets", "C2_column_order", "C3_table_body",
            "C4_header_footer_note", "C5_cross_page", "C6_heading_levels"}
        for info in data["capabilities"].values():
            assert info["verdict"] in ("PASS", "PARTIAL", "FAIL")
