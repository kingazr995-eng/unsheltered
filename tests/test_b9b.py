"""C1-2A-B9B：脚注加固 + review_required 清单 + 回归体系测试。

覆盖：
1. P1 六项能力（两解析器）全部 PASS；
2. 每条 GT 脚注锚点都能在 footnote chunk 或 review_required 的 source_range 中追溯；
3. review_required 的稳定 id：重复生成不产生新 id；
4. 页面文本行不被丢弃（全部被某个 chunk 的 ranges 覆盖）；
5. review_required 字段完整性。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTROL = os.path.join(ROOT, "env", "control")
P1_PDF = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")
P1_SHA = "9a4859c20ef65507b6e35de215bcb4ff8ab82bd80dd7fa5bea9681abd60c9379"
GT = os.path.join(ROOT, "env", "evidence", "p1-gt.json")
EVAL = os.path.join(ROOT, "scripts", "eval_p1.py")
REVIEW = os.path.join(ROOT, "scripts", "build_review_required.py")
PYMUPDF_PY = os.path.join(ROOT, ".parse-envs", "pymupdf", ".venv", "bin", "python")
PDFPLUMBER_PY = os.path.join(ROOT, ".parse-envs", "pdfplumber", ".venv", "bin", "python")


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _pipeline(py, parser, pdf, rundir):
    steps = [
        ["run_parse.py", "--parser", parser, "--input", str(pdf), "--outdir", str(rundir),
         "--expect-sha256", _sha(str(pdf))],
        ["normalize.py", "--rundir", str(rundir)],
        ["chunking.py", "--rundir", str(rundir)],
    ]
    for args in steps:
        proc = subprocess.run([py, os.path.join(CONTROL, args[0])] + args[1:],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    return json.load(open(os.path.join(rundir, "chunks", "chunks.json")))


@pytest.fixture(scope="module")
def p1(tmp_path_factory):
    if not (os.path.exists(P1_PDF) and os.path.exists(PYMUPDF_PY)):
        pytest.skip("P1 样本或解析环境不存在")
    base = tmp_path_factory.mktemp("b9b")
    runs = {}
    for parser, py in (("pymupdf", PYMUPDF_PY), ("pdfplumber", PDFPLUMBER_PY)):
        runs[parser] = _pipeline(py, parser, P1_PDF, base / parser / "run1")
    return {"base": base, "runs": runs}


def test_p1_six_capabilities_all_pass(p1):
    out = p1["base"] / "results.json"
    proc = subprocess.run([os.sys.executable, EVAL, "--runs-root", str(p1["base"]),
                           "--gt", GT, "--out", str(out)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(out.read_text())
    for parser in ("pymupdf", "pdfplumber"):
        caps = results["parsers"][parser]["capabilities"]
        verdicts = {k: v["verdict"] for k, v in caps.items()}
        assert all(v == "PASS" for v in verdicts.values()), verdicts


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_every_footnote_anchor_traceable(p1, parser):
    gt = json.load(open(GT), )
    run = p1["base"] / parser / "run1"
    review_path = p1["base"] / parser / "review.json"
    proc = subprocess.run([os.sys.executable, REVIEW, "--rundir", str(run),
                           "--document-id", P1_SHA, "--parser", parser,
                           "--out", str(review_path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    review = json.loads(review_path.read_text())
    reviewed_ranges = [r for item in review["items"] for r in item["source_range"]]
    chunks = p1["runs"][parser]["chunks"]
    normalized = json.load(open(run / "normalized" / "normalized.json"))
    pages = {p["page"]: p["text"] for p in normalized["pages"]}

    def _norm(value: str) -> str:
        return re.sub(r"\s+", "", value)

    footnote_corpus = _norm("\n".join(c["text"] for c in chunks if c["role"] == "footnote"))
    review_corpus = ""
    for item in review["items"]:
        for start, end in item["source_range"]:
            review_corpus += _norm(pages[item["page"]][start:end]) + "\n"
    for page, anchors in gt["footnote_anchors"].items():
        for anchor in anchors:
            needle = _norm(anchor)
            assert needle in footnote_corpus or needle in review_corpus, \
                "脚注锚点既不在 footnote 也不在 review：%r" % anchor[:20]


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_review_ids_are_stable(p1, parser):
    run = p1["base"] / parser / "run1"
    outputs = []
    for name in ("a.json", "b.json"):
        out = p1["base"] / parser / name
        subprocess.run([os.sys.executable, REVIEW, "--rundir", str(run),
                        "--document-id", P1_SHA, "--parser", parser,
                        "--out", str(out)], check=True, capture_output=True)
        data = json.loads(out.read_text())
        outputs.append([item["id"] for item in data["items"]])
    assert outputs[0] == outputs[1], "review_required id 不稳定"


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_no_text_line_is_lost(p1, parser):
    run = p1["base"] / parser / "run1"
    chunks = p1["runs"][parser]["chunks"]
    normalized = json.load(open(run / "normalized" / "normalized.json"))
    chunks_data = json.load(open(run / "chunks" / "chunks.json"))
    ranges = [r for c in chunks_data["chunks"] for r in c["ranges"]]
    for art in (chunks_data.get("page_artifacts") or {}).values():
        for footer in art.get("footer", []):
            ranges.append([footer["char_start"], footer["char_end"]])
    for page in normalized["pages"]:
        text = page["text"]
        offset = 0
        for line in text.split("\n"):
            start, end = offset, offset + len(line)
            offset = end + 1
            if not line.strip():
                continue
            covered = any(start >= r[0] and end <= r[1] for r in ranges)
            assert covered, "页面文本行未被任何 chunk 覆盖：p%s %r" % (page["page"], line[:30])


def test_review_schema_fields(p1):
    run = p1["base"] / "pymupdf" / "run1"
    out = p1["base"] / "schema.json"
    subprocess.run([os.sys.executable, REVIEW, "--rundir", str(run),
                    "--document-id", P1_SHA, "--parser", "pymupdf",
                    "--out", str(out)], check=True, capture_output=True)
    data = json.loads(out.read_text())
    assert data["document_id"] == P1_SHA
    for item in data["items"]:
        for key in ("id", "document_id", "parser", "page", "element_type",
                    "source_range", "reason", "review_status", "text_preview"):
            assert key in item, "review item 缺字段 %s" % key
        assert item["review_status"] == "pending"
