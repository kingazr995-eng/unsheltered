"""C1-2A-B4 控制层测试。

分两层：
1. 纯函数单测（任意 Python 3.9+ 可跑，不依赖解析器）；
2. 端到端：用 .parse-envs 里的 3.12 解释器真实运行两解析器 × 3 轮，
   断言 normalized/chunk 各 3/3 一致、raw 只读且不被覆盖。
   缺少解析环境时跳过（skip），不伪造通过。

不连接数据库、不读取任何真实样本。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTROL = os.path.join(ROOT, "env", "control")
sys.path.insert(0, CONTROL)

import _common  # noqa: E402

PYMUPDF_PY = os.path.join(ROOT, ".parse-envs", "pymupdf", ".venv", "bin", "python")
PDFPLUMBER_PY = os.path.join(ROOT, ".parse-envs", "pdfplumber", ".venv", "bin", "python")
GEN = os.path.join(ROOT, "scripts", "gen_synthetic_pdf.py")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(CONTROL, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


normalize_mod = _load("normalize")
chunking_mod = _load("chunking")


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


# ---------------------------------------------------------------- 纯函数单测

def test_normalize_text_replaces_volatile_fragments():
    counters = {}
    text = "run at 2026-12-04T07:04:19Z from /Users/zhuoma/x/file.pdf id 123e4567-e89b-12d3-a456-426614174000"
    out = _common.normalize_text(text, counters)
    assert "<TS>" in out and "<PATH>" in out and "<UUID>" in out
    assert counters["<TS>"] == 1 and counters["<PATH>"] >= 1 and counters["<UUID>"] == 1


def test_canonical_bytes_is_deterministic_and_key_sorted():
    a = _common.canonical_bytes({"b": 2, "a": [1, 2.0000001]})
    b = _common.canonical_bytes({"a": [1, 2.0000001], "b": 2})
    assert a == b
    assert _common.round_floats({"x": 1.23456789}) == {"x": 1.234568}


def test_synthetic_pdf_generator_is_pure_stdlib(tmp_path):
    out = tmp_path / "synthetic.pdf"
    proc = subprocess.run([sys.executable, GEN, "--out", str(out)],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    data = out.read_bytes()
    assert data.startswith(b"%PDF-1.4")
    assert b"%%EOF" in data
    assert len(data) > 1000


# ---------------------------------------------------------------- 端到端（3 轮）

@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    if not (os.path.exists(PYMUPDF_PY) and os.path.exists(PDFPLUMBER_PY)):
        pytest.skip("解析器 venv 不存在，跳过端到端（不伪造通过）")
    base = tmp_path_factory.mktemp("b4")
    pdf = base / "synthetic.pdf"
    subprocess.run([sys.executable, GEN, "--out", str(pdf)], check=True, capture_output=True)
    input_sha = sha(str(pdf))
    runs = {}
    for parser, py in (("pymupdf", PYMUPDF_PY), ("pdfplumber", PDFPLUMBER_PY)):
        dirs = []
        for run in (1, 2, 3):
            d = base / parser / ("run%d" % run)
            params = os.path.join(CONTROL, "config", parser + ".json")
            p1 = subprocess.run([py, os.path.join(CONTROL, "run_parse.py"), "--parser", parser,
                                 "--input", str(pdf), "--outdir", str(d),
                                 "--expect-sha256", input_sha, "--params", params],
                                capture_output=True, text=True)
            assert p1.returncode == 0, p1.stderr
            p2 = subprocess.run([py, os.path.join(CONTROL, "normalize.py"), "--rundir", str(d)],
                                capture_output=True, text=True)
            assert p2.returncode == 0, p2.stderr
            p3 = subprocess.run([py, os.path.join(CONTROL, "chunking.py"), "--rundir", str(d)],
                                capture_output=True, text=True)
            assert p3.returncode == 0, p3.stderr
            dirs.append(d)
        runs[parser] = dirs
    return {"base": base, "pdf": pdf, "input_sha": input_sha, "runs": runs}


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_e2e_normalized_and_chunk_are_3_of_3_stable(e2e, parser):
    norms, chunks = set(), set()
    for d in e2e["runs"][parser]:
        norms.add(open(d / "normalized" / "sha256.txt").read().strip())
        chunks.add(open(d / "chunks" / "sha256.txt").read().strip())
    assert len(norms) == 1, "normalized 哈希应 3/3 一致：%r" % norms
    assert len(chunks) == 1, "chunk 哈希应 3/3 一致：%r" % chunks


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_e2e_raw_is_readonly_and_never_overwritten(e2e, parser):
    run1 = e2e["runs"][parser][0]
    before = {n: sha(str(run1 / "raw" / n)) for n in os.listdir(run1 / "raw")}
    # 再跑一轮到新目录，不得影响 run1
    py = PYMUPDF_PY if parser == "pymupdf" else PDFPLUMBER_PY
    new_dir = run1.parent / "run_extra"
    subprocess.run([py, os.path.join(CONTROL, "run_parse.py"), "--parser", parser,
                    "--input", str(e2e["pdf"]), "--outdir", str(new_dir)],
                   check=True, capture_output=True)
    after = {n: sha(str(run1 / "raw" / n)) for n in os.listdir(run1 / "raw")}
    assert before == after, "run1 的 raw 被后续运行改动了"

    for name in before:
        mode = stat.S_IMODE(os.stat(run1 / "raw" / name).st_mode)
        assert mode == 0o444, "%s 应为 0444，实际 %o" % (name, mode)


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_e2e_raw_meta_contains_volatile_fields(e2e, parser):
    """raw 的 meta 故意含时间/主机；因此 raw 哈希不要求跨轮一致。"""
    meta = json.load(open(e2e["runs"][parser][0] / "raw" / "meta.json"))
    for key in ("run_started_at", "host", "wall_ms", "cwd", "input_path"):
        assert key in meta, "raw/meta.json 缺少易变字段 %s" % key


@pytest.mark.parametrize("parser", ["pymupdf", "pdfplumber"])
def test_e2e_chunks_are_well_formed(e2e, parser):
    chunks = json.load(open(e2e["runs"][parser][0] / "chunks" / "chunks.json"))["chunks"]
    assert chunks, "分块结果为空"
    assert [c["ordinal"] for c in chunks] == list(range(len(chunks)))
    assert all(c["kind"] in ("chapter", "section", "paragraph") for c in chunks)
    assert all(c["text"].strip() for c in chunks)
    # 页脚必须被丢弃
    assert not any(c["text"].strip().startswith("Page ") for c in chunks)
    # 标题类 chunk 必须带 heading
    assert all("heading" in c for c in chunks if c["kind"] in ("chapter", "section"))


def test_e2e_tables_captured_with_expected_apis(e2e):
    pm = json.load(open(e2e["runs"]["pymupdf"][0] / "raw" / "tables.json"))["tables"]
    pl = json.load(open(e2e["runs"]["pdfplumber"][0] / "raw" / "tables.json"))["tables"]
    assert len(pm) == 1 and pm[0]["api"] == "find_tables"
    assert pm[0]["row_count"] == 2 and pm[0]["col_count"] == 2
    assert pm[0]["cells"] == [["Column A", "Column B"], ["1", "2"]]
    assert {t["api"] for t in pl} == {"find_tables", "extract_tables"}
    assert any(t["cells"] == [["Column A", "Column B"], ["1", "2"]] for t in pl)


def test_normalize_refuses_when_raw_modified(tmp_path):
    """把 raw 改坏后运行规范化，必须失败（说明 raw 不可被就地修改）。"""
    run = tmp_path / "run"
    raw = run / "raw"
    raw.mkdir(parents=True)
    (raw / "pages.json").write_bytes(_common.canonical_bytes(
        {"pages": [{"page": 1, "text": "x", "blocks": []}], "page_count": 1}))
    (raw / "tables.json").write_bytes(_common.canonical_bytes({"tables": []}))
    (raw / "meta.json").write_bytes(_common.canonical_bytes(
        {"parser": "pymupdf", "run_started_at": "2026-12-04T00:00:00Z"}))
    # 正常应通过
    assert normalize_mod.normalize(str(run))["normalized_sha256"]
    # 修改 raw 后，normalize 前快照/后快照不一致 → 拒绝
    (raw / "pages.json").chmod(0o644)
    original = normalize_mod._load

    def load_and_tamper(path):
        data = original(path)
        if path.endswith("pages.json"):
            (raw / "pages.json").write_bytes(b"{}")
        return data

    normalize_mod._load = load_and_tamper
    try:
        with pytest.raises(SystemExit):
            normalize_mod.normalize(str(run))
    finally:
        normalize_mod._load = original
