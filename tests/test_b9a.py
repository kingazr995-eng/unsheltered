"""C1-2A-B9A：真实版面上游结构判定回归测试。

P1 真实样本（CC BY 4.0，见 tests/fixtures/p1/NOTICE.md）纳入回归；
S1/S2 合成样本继续保留（由 tests/test_b8.py 覆盖）。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTROL = os.path.join(ROOT, "env", "control")
P1_PDF = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")
P1_SHA = "9a4859c20ef65507b6e35de215bcb4ff8ab82bd80dd7fa5bea9681abd60c9379"
GEN_S1 = os.path.join(ROOT, "scripts", "gen_s1_synthetic_cjk.py")
GEN_S2 = os.path.join(ROOT, "scripts", "gen_s2_synthetic.py")
PYMUPDF_PY = os.path.join(ROOT, ".parse-envs", "pymupdf", ".venv", "bin", "python")
PDFPLUMBER_PY = os.path.join(ROOT, ".parse-envs", "pdfplumber", ".venv", "bin", "python")
GT = os.path.join(ROOT, "env", "evidence", "p1-gt.json")


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _pipeline(py, parser, pdf, rundir):
    sha = _sha(str(pdf))
    steps = [
        ["run_parse.py", "--parser", parser, "--input", str(pdf), "--outdir", str(rundir),
         "--expect-sha256", sha],
        ["normalize.py", "--rundir", str(rundir)],
        ["chunking.py", "--rundir", str(rundir)],
    ]
    for args in steps:
        proc = subprocess.run([py, os.path.join(CONTROL, args[0])] + args[1:],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    return json.load(open(os.path.join(rundir, "chunks", "chunks.json")))


@pytest.fixture(scope="module")
def p1_runs(tmp_path_factory):
    if not (os.path.exists(P1_PDF) and os.path.exists(PYMUPDF_PY)):
        pytest.skip("P1 样本或解析环境不存在")
    base = tmp_path_factory.mktemp("b9a")
    runs = {}
    for parser, py in (("pymupdf", PYMUPDF_PY), ("pdfplumber", PDFPLUMBER_PY)):
        runs[parser] = _pipeline(py, parser, P1_PDF, base / parser / "run1")
    return runs


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_p1_layout_not_forced_multi_column(p1_runs, parser):
    data = p1_runs[parser]
    types = {p: d["type"] for p, d in data["layout_decisions"].items()}
    assert "multi_column" not in types.values(), "P1 单栏样本被误判为多栏：%r" % types
    uncertain = [p for p, t in types.items() if t == "uncertain"]
    for page in uncertain:
        assert data["layout_decisions"][page]["reason"], "uncertain 必须带原因"


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_p1_reading_order_title_before_body(p1_runs, parser):
    chunks = p1_runs[parser]["chunks"]
    title = next(c for c in chunks if "情境教学在国际中文词汇教学中的应用研究" in c["text"])
    first_body = next(c for c in chunks if c["role"] == "body")
    assert title["ordinal"] <= first_body["ordinal"], "标题不得排在正文之后"


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_p1_heading_levels(p1_runs, parser):
    chunks = p1_runs[parser]["chunks"]
    levels = {c["level"] for c in chunks if c.get("level")}
    assert {2, 3} <= levels
    found = sum(1 for h in json.load(open(GT))["headings"]
                if any(h["text"] in c["text"] for c in chunks))
    assert found == 8


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_p1_footnote_never_mixed_into_body(p1_runs, parser):
    chunks = p1_runs[parser]["chunks"]
    gt = json.load(open(GT))
    footnote_pages = {int(p) for p in gt["footnote_anchors"]}
    body_text = "\n".join(c["text"] for c in chunks
                          if c["role"] == "body" and c["page_start"] in footnote_pages)
    for page, anchors in gt["footnote_anchors"].items():
        for anchor in anchors:
            assert anchor not in body_text, "脚注文本混入正文（p%s）：%r" % (page, anchor[:20])


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_p1_unresolved_are_explicit(p1_runs, parser):
    chunks = p1_runs[parser]["chunks"]
    unresolved = [c for c in chunks if c.get("structure_status") == "review_required"]
    assert all(c["role"] == "unresolved" for c in unresolved), "review_required 必须落在 unresolved 角色"


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_p1_visual_only_doi_present(p1_runs, parser):
    elements = p1_runs[parser]["visual_only_elements"]
    page1 = [e for e in elements if e.get("page") == 1 and e.get("bbox")]
    assert page1, "P1 第 1 页应记录图像元素（含 DOI 徽标）"
    assert any(e["bbox"][0] < 200 and e["bbox"][1] < 200 for e in page1)
