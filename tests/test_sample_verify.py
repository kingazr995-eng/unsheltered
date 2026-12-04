"""C1-2A-B5 样本核验脚本的测试（用合成 PDF，不涉及任何真实样本）。

覆盖：SHA 一致通过、SHA 不一致拒绝、文件缺失拒绝、非 PDF 拒绝、
以及"不提取正文"的边界（脚本只读文件头与元数据，不写正文）。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "verify_sample.py")
GEN = os.path.join(ROOT, "scripts", "gen_synthetic_pdf.py")


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture(scope="module")
def pdf(tmp_path_factory):
    out = tmp_path_factory.mktemp("b5") / "synthetic.pdf"
    subprocess.run([sys.executable, GEN, "--out", str(out)], check=True, capture_output=True)
    return out


def run(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)


def test_matching_sha_passes(pdf, tmp_path):
    out = tmp_path / "ok.json"
    proc = run("--sample", "a1", "--path", str(pdf), "--expect-sha256", sha(str(pdf)),
               "--out", str(out))
    assert proc.returncode == 0, proc.stderr
    record = json.loads(out.read_text())
    assert record["result"] == "OK"
    assert record["actual_sha256"] == sha(str(pdf))
    assert record["content_extracted"] is False
    assert record["external_transfer"] is False
    assert record["page_count"] >= 1


def test_sha_mismatch_is_rejected(pdf, tmp_path):
    out = tmp_path / "mismatch.json"
    proc = run("--sample", "a1", "--path", str(pdf),
               "--expect-sha256", "0" * 64, "--out", str(out))
    assert proc.returncode == 3
    assert json.loads(out.read_text())["result"] == "SHA_MISMATCH"


def test_missing_file_is_rejected(tmp_path):
    out = tmp_path / "missing.json"
    proc = run("--sample", "n1", "--path", str(tmp_path / "nope.pdf"),
               "--expect-sha256", "0" * 64, "--out", str(out))
    assert proc.returncode == 2
    assert json.loads(out.read_text())["result"] == "FILE_MISSING"


def test_non_pdf_is_rejected(tmp_path):
    fake = tmp_path / "not.pdf"
    fake.write_bytes(b"hello, not a pdf")
    out = tmp_path / "notpdf.json"
    proc = run("--sample", "n1", "--path", str(fake),
               "--expect-sha256", sha(str(fake)), "--out", str(out))
    assert proc.returncode == 4
    assert json.loads(out.read_text())["result"] == "NOT_A_PDF"


def test_record_has_no_content_field(pdf, tmp_path):
    """证据文件不得包含正文/文本字段（只允许元数据与哈希）。"""
    out = tmp_path / "fields.json"
    run("--sample", "a1", "--path", str(pdf), "--expect-sha256", sha(str(pdf)), "--out", str(out))
    record = json.loads(out.read_text())
    forbidden = {"text", "content", "pages_text", "body", "excerpt"}
    assert not (forbidden & set(record)), "证据文件出现了正文类字段：%r" % (forbidden & set(record))
