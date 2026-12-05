"""macOS Vision OCR adapter: PDF raster -> Vision -> existing Document/Chunk.

No external OCR model is downloaded; Vision is a system framework.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
RUNTIME = os.path.join(ROOT, ".runtime")
SWIFT_SOURCE = os.path.join(ROOT, "tools", "vision_ocr.swift")
VISION_BIN = os.path.join(RUNTIME, "vision_ocr")
RENDER_SCRIPT = os.path.join(ROOT, "scripts", "render_pdf_pages.py")
PYMUPDF_PY = os.environ.get(
    "UNSHELTERED_PYMUPDF_PYTHON",
    os.path.join(ROOT, ".parse-envs", "pymupdf", ".venv", "bin", "python"))


class OCRError(RuntimeError):
    pass


def _ensure_vision():
    if os.path.exists(VISION_BIN):
        return VISION_BIN
    if shutil.which("swiftc") is None:
        raise OCRError("swiftc 不可用，无法构建 macOS Vision OCR")
    if not os.path.exists(SWIFT_SOURCE):
        raise OCRError("缺少 tools/vision_ocr.swift")
    os.makedirs(RUNTIME, exist_ok=True)
    proc = subprocess.run(["swiftc", "-O", SWIFT_SOURCE, "-o", VISION_BIN],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise OCRError("Vision OCR 编译失败：%s" % (proc.stderr or proc.stdout)[-500:])
    return VISION_BIN


def render_pdf(pdf_path: str, outdir: str, dpi: int = 200, max_pages: int = 0) -> int:
    if not os.path.exists(PYMUPDF_PY):
        raise OCRError("找不到隔离 PyMuPDF Python：%s" % PYMUPDF_PY)
    cmd = [PYMUPDF_PY, RENDER_SCRIPT, pdf_path, outdir, "--dpi", str(dpi)]
    if max_pages:
        cmd += ["--max-pages", str(max_pages)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise OCRError("PDF 栅格化失败：%s" % (proc.stderr or proc.stdout)[-500:])
    return len([x for x in os.listdir(outdir) if x.endswith(".png")])


def ocr_image(image_path: str) -> list:
    binary = _ensure_vision()
    proc = subprocess.run([binary, image_path], capture_output=True, text=True)
    if proc.returncode != 0:
        raise OCRError("Vision OCR 失败：%s" % (proc.stderr or proc.stdout)[-500:])
    try:
        return json.loads(proc.stdout or "[]")
    except ValueError as exc:
        raise OCRError("Vision OCR 输出不是 JSON") from exc


def ocr_pdf(pdf_path: str, dpi: int = 200, max_pages: int = 0) -> dict:
    if not os.path.isfile(pdf_path):
        raise OCRError("PDF 不存在：%s" % pdf_path)
    with tempfile.TemporaryDirectory(prefix="unsheltered-ocr-") as tmp:
        count = render_pdf(pdf_path, tmp, dpi=dpi, max_pages=max_pages)
        pages = []
        for i in range(1, count + 1):
            image = os.path.join(tmp, "page-%04d.png" % i)
            lines = ocr_image(image)
            text = "\n".join(x.get("text", "") for x in lines if x.get("text"))
            pages.append({"page": i, "text": text, "lines": lines})
    return {"engine": "macos-vision", "page_count": len(pages), "pages": pages,
            "dpi": dpi, "has_text": any(p["text"].strip() for p in pages)}


def persist_ocr_document(conn, source_file_id: str, *, actor: str = "ocr",
                         dpi: int = 200, max_pages: int = 0) -> dict:
    row = conn.execute("""SELECT f.storage_path,f.sha256,s.id,s.access
                          FROM source_files f JOIN sources s ON s.id=f.source_id
                          WHERE f.id=%s""", (source_file_id,)).fetchone()
    if not row:
        raise OCRError("source_file 不存在")
    path, sha, source_id, access = row
    result = ocr_pdf(path, dpi=dpi, max_pages=max_pages)
    import hashlib
    with conn.transaction():
        run_id = str(conn.execute("""INSERT INTO parsing_runs
            (source_file_id,task_id,parser,parser_version,params,params_sha256,
             status,started_at,created_by)
            VALUES (%s,NULL,'vision-ocr','macos-vision',%s,%s,'running',now(),%s)
            RETURNING id""",
            (source_file_id, json.dumps({"dpi": dpi, "max_pages": max_pages}),
             hashlib.sha256(("vision-ocr:%s:%s" % (sha, dpi)).encode()).hexdigest(),
             actor)).fetchone()[0])
        version = conn.execute(
            "SELECT coalesce(max(version),0)+1 FROM documents WHERE source_file_id=%s",
            (source_file_id,)).fetchone()[0]
        conn.execute("UPDATE documents SET is_current=false WHERE source_file_id=%s AND is_current",
                     (source_file_id,))
        doc_id = str(conn.execute("""INSERT INTO documents
            (source_id,source_file_id,parsing_run_id,version,is_current,kind,parser,
             parser_version,file_sha256,page_count,language,status,access)
            VALUES (%s,%s,%s,%s,true,'pdf','vision-ocr','macos-vision',%s,%s,'zh','parsed',%s)
            RETURNING id""",
            (source_id, source_file_id, run_id, version, sha,
             result["page_count"], access)).fetchone()[0])
        for page in result["pages"]:
            text = page["text"] or ""
            conn.execute("""INSERT INTO chunks
                (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,
                 locator,checksum,obj_type,ranges,structure_status)
                VALUES (%s,%s,'paragraph',%s,0,%s,%s,%s,%s,%s,'body_text',%s,'confirmed')""",
                (doc_id, page["page"] - 1, text, len(text), page["page"], page["page"],
                 "p.%d" % page["page"], hashlib.sha256(text.encode()).hexdigest(),
                 json.dumps([[0, len(text)]])))
        conn.execute("""UPDATE parsing_runs SET status='succeeded',finished_at=now()
                        WHERE id=%s""", (run_id,))
    return {"document_id": doc_id, "parsing_run_id": run_id, "version": version,
            "page_count": result["page_count"], "engine": "macos-vision",
            "pages": [{"page": p["page"], "chars": len(p["text"] or "")}
                      for p in result["pages"]]}
