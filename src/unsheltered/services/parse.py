"""M2 结构模型最小实现：解析运行 → 解析版本 → chunks → review_items。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..storage import sha256_file

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
CONTROL = os.path.join(ROOT, "env", "control")
PARSE_ENVS = os.path.join(ROOT, ".parse-envs")
ARTIFACTS = os.path.join(ROOT, "artifacts", "g2a")

PARSERS = {"pymupdf", "pdfplumber"}
ROLE_TO_OBJ = {
    "body": "body_text", "heading": "heading", "table": "table",
    "footnote": "footnote", "header": "header", "footer": "footer",
    "image": "image", "unresolved": "body_text",
}


class ParseError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parser_python(parser: str) -> str:
    path = os.path.join(PARSE_ENVS, parser, ".venv", "bin", "python")
    if not os.path.exists(path):
        raise ParseError("解析环境不存在：%s" % path)
    return path


def _run(cmd: List[str], cwd: str) -> None:
    env = dict(os.environ)
    env.update({"TZ": "UTC", "LC_ALL": "C", "PYTHONHASHSEED": "0"})
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-8:]
        raise ParseError("解析命令失败（%s）：%s" % (os.path.basename(cmd[1]), " | ".join(tail)))


def _manifest(outdir: str) -> Dict[str, str]:
    manifest = {}
    for base, _dirs, files in os.walk(outdir):
        for name in files:
            path = os.path.join(base, name)
            rel = os.path.relpath(path, outdir)
            manifest[rel] = sha256_file(path)[0]
    return manifest


def _stable_id(*parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _load(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _chunk_obj_type(role: str) -> str:
    return ROLE_TO_OBJ.get(role, "body_text")


def _persist(conn, parsing_run_id: str, outdir: str, manifest: Dict[str, str],
             source_file_id: str, parser: str, actor: str) -> Dict[str, Any]:
    meta = _load(os.path.join(outdir, "raw", "meta.json"))
    normalized = _load(os.path.join(outdir, "normalized", "normalized.json"))
    chunk_data = _load(os.path.join(outdir, "chunks", "chunks.json"))
    source_row = conn.execute(
        """SELECT s.id, s.access FROM source_files f JOIN sources s ON s.id=f.source_id
           WHERE f.id=%s""", (source_file_id,)).fetchone()
    if not source_row:
        raise ParseError("source_file 不存在：%s" % source_file_id)
    source_id, access = source_row

    version = conn.execute(
        "SELECT coalesce(max(version), 0) + 1 FROM documents WHERE source_file_id=%s",
        (source_file_id,)).fetchone()[0]
    old_doc_ids = [r[0] for r in conn.execute(
        "SELECT id FROM documents WHERE source_file_id=%s AND is_current",
        (source_file_id,)).fetchall()]
    conn.execute(
        "UPDATE documents SET is_current=false WHERE source_file_id=%s AND is_current",
        (source_file_id,))
    if old_doc_ids and conn.execute("SELECT to_regclass('public.chunk_embeddings')").fetchone()[0]:
        conn.execute("""UPDATE chunk_embeddings SET status='stale'
                        WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id=ANY(%s))""",
                     (old_doc_ids,))
    document_id = conn.execute(
        """INSERT INTO documents
           (source_id, source_file_id, parsing_run_id, version, is_current, kind,
            parser, parser_version, file_sha256, page_count, language, status, access)
           VALUES (%s,%s,%s,%s,true,'pdf',%s,%s,%s,%s,'zh','parsed',%s) RETURNING id""",
        (source_id, source_file_id, parsing_run_id, version, parser,
         meta.get("parser_version", "unknown"),
         conn.execute("SELECT sha256 FROM source_files WHERE id=%s", (source_file_id,)).fetchone()[0],
         normalized.get("page_count"), access)).fetchone()[0]

    chunks = chunk_data.get("chunks", [])
    for ordinal, chunk in enumerate(chunks):
        ranges = chunk.get("ranges") or []
        if not ranges:
            ranges = [[chunk.get("char_start") or 0, chunk.get("char_end") or 0]]
        page_start = int(chunk.get("page_start") or 1)
        page_end = int(chunk.get("page_end") or page_start)
        locator = "p.%d" % page_start if page_end == page_start else "p.%d-%d" % (page_start, page_end)
        conn.execute(
            """INSERT INTO chunks
               (document_id, ordinal, kind, heading, body, char_start, char_end,
                page_start, page_end, locator, checksum, obj_type, level, ranges,
                structure_status, table_data)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (document_id, ordinal, chunk.get("kind") or "paragraph",
             chunk.get("heading"), chunk.get("text") or "",
             ranges[0][0], ranges[0][1], page_start, page_end, locator,
             chunk.get("text_sha256"), _chunk_obj_type(chunk.get("role") or "body"),
             chunk.get("level"), json.dumps(ranges), chunk.get("structure_status") or "confirmed",
             json.dumps({"bbox": chunk.get("bbox")}) if chunk.get("role") == "table" else None))

    review_count = 0
    for chunk in chunks:
        status = chunk.get("structure_status") or "confirmed"
        role = chunk.get("role") or "body"
        if status == "review_required":
            element_type, reason = "unresolved_text", "unresolved_text"
        elif status == "provisional" and role in ("footnote", "heading", "table"):
            element_type, reason = "provisional_%s" % role, "low_confidence_classification"
        else:
            continue
        ranges = chunk.get("ranges") or []
        page = int(chunk.get("page_start") or 1)
        stable = _stable_id(source_file_id, parser, page, element_type, ranges, reason)
        conn.execute(
            """INSERT INTO review_items
               (stable_id, document_id, parsing_run_id, page_start, element_type,
                source_ranges, reason, text_preview)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (stable_id) DO NOTHING""",
            (stable, document_id, parsing_run_id, page, element_type,
             json.dumps(ranges), reason, (chunk.get("text") or "").strip()[:60]))
        review_count += 1

    for page_no, decision in (chunk_data.get("layout_decisions") or {}).items():
        if decision.get("type") != "uncertain":
            continue
        stable = _stable_id(source_file_id, parser, int(page_no), "page_layout",
                            [], "layout_uncertain")
        conn.execute(
            """INSERT INTO review_items
               (stable_id, document_id, parsing_run_id, page_start, element_type,
                source_ranges, reason, text_preview)
               VALUES (%s,%s,%s,%s,'page_layout','[]',%s,'')
               ON CONFLICT (stable_id) DO NOTHING""",
            (stable, document_id, parsing_run_id, int(page_no),
             "layout_uncertain:%s" % (decision.get("reason") or "uncertain")))
        review_count += 1

    output = {"document_id": str(document_id), "parsing_run_id": parsing_run_id,
              "version": version, "chunk_count": len(chunks), "review_count": review_count,
              "parser": parser}
    conn.execute(
        """UPDATE parsing_runs SET status='succeeded', finished_at=now(),
               evidence_manifest=%s WHERE id=%s""",
        (json.dumps(manifest, ensure_ascii=False), parsing_run_id))
    return output


def parse_document(conn, source_file_id: str, parser: str = "pymupdf",
                   actor: str = "cli", params: Optional[Dict[str, Any]] = None,
                   idempotency_key: Optional[str] = None,
                   new_run: bool = False) -> Dict[str, Any]:
    """执行一次解析并持久化；同 key 幂等返回原结果，new_run=True 生成新版本。"""
    if parser not in PARSERS:
        raise ParseError("不支持的解析器：%s" % parser)
    row = conn.execute(
        """SELECT sha256, storage_path FROM source_files WHERE id=%s""",
        (source_file_id,)).fetchone()
    if not row:
        raise ParseError("source_file 不存在：%s" % source_file_id)
    sha256, blob_path = row
    params = params or {}
    params_sha = hashlib.sha256(
        json.dumps(params, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    key = idempotency_key or "parse:%s:%s:%s" % (source_file_id, parser, params_sha[:16])
    if new_run:
        key = key + ":" + uuid.uuid4().hex[:8]

    existing = conn.execute(
        "SELECT id, status, output FROM task_runs WHERE idempotency_key=%s", (key,)).fetchone()
    if existing:
        task_id, status, output = existing
        if status == "succeeded" and output:
            return dict(output, idempotent=True)
        if status == "running":
            raise ParseError("同一 idempotency_key 的任务正在运行：%s" % task_id)
        conn.execute(
            """UPDATE task_runs SET status='running', attempts=attempts+1,
                   started_at=now(), finished_at=NULL, error_class=NULL,
                   error_message_redacted=NULL, heartbeat_at=now() WHERE id=%s""", (task_id,))
    else:
        task_id = conn.execute(
            """INSERT INTO task_runs (task_type, status, idempotency_key, input, created_by,
                                      started_at, heartbeat_at)
               VALUES ('parse','running',%s,%s,%s,now(),now()) RETURNING id""",
            (key, json.dumps({"source_file_id": source_file_id, "parser": parser,
                              "params": params}), actor)).fetchone()[0]

    parsing_run_id = str(conn.execute(
        """INSERT INTO parsing_runs
           (source_file_id, task_id, parser, parser_version, params, params_sha256,
            status, started_at, created_by)
           VALUES (%s,%s,%s,%s,%s,%s,'running',now(),%s) RETURNING id""",
        (source_file_id, task_id, parser, "unknown", json.dumps(params),
         params_sha, actor)).fetchone()[0])
    outdir = os.path.join(ARTIFACTS, parsing_run_id)
    os.makedirs(outdir, exist_ok=True)

    try:
        # C2：关键 Blob 读取路径先做完整性校验，篡改后阻止解析
        actual_sha, actual_size = sha256_file(blob_path)
        if actual_sha != sha256:
            raise ParseError("Blob 完整性校验失败：期望 %s，实际 %s（文件可能被篡改）"
                             % (sha256, actual_sha))
        py = _parser_python(parser)
        _run([py, os.path.join(CONTROL, "run_parse.py"), "--parser", parser,
              "--input", blob_path, "--outdir", outdir, "--expect-sha256", sha256], ROOT)
        _run([py, os.path.join(CONTROL, "normalize.py"), "--rundir", outdir], ROOT)
        _run([py, os.path.join(CONTROL, "chunking.py"), "--rundir", outdir], ROOT)
    except Exception as exc:
        message = str(exc)[:800]
        conn.execute(
            """UPDATE parsing_runs SET status='failed', finished_at=now(),
                   error_class='ParseFailed', error_message_redacted=%s WHERE id=%s""",
            (message, parsing_run_id))
        conn.execute(
            """UPDATE task_runs SET status='failed', finished_at=now(),
                   error_class='ParseFailed', error_message_redacted=%s WHERE id=%s""",
            (message, task_id))
        raise ParseError(message) from None

    manifest = _manifest(outdir)
    conn.execute(
        "UPDATE parsing_runs SET parser_version=%s WHERE id=%s",
        (_load(os.path.join(outdir, "raw", "meta.json")).get("parser_version", "unknown"),
         parsing_run_id))
    try:
        with conn.transaction():
            output = _persist(conn, parsing_run_id, outdir, manifest,
                              source_file_id, parser, actor)
            conn.execute(
                """UPDATE task_runs SET status='succeeded', finished_at=now(),
                       output=%s WHERE id=%s""",
                (json.dumps(output, ensure_ascii=False), task_id))
    except Exception as exc:
        conn.execute(
            """UPDATE parsing_runs SET status='failed', finished_at=now(),
                   error_class='PersistFailed', error_message_redacted=%s WHERE id=%s""",
            (str(exc)[:800], parsing_run_id))
        conn.execute(
            """UPDATE task_runs SET status='failed', finished_at=now(),
                   error_class='PersistFailed', error_message_redacted=%s WHERE id=%s""",
            (str(exc)[:800], task_id))
        import traceback
        detail = " | ".join(traceback.format_exc().strip().splitlines()[-4:])
        raise ParseError("入库失败：%s" % detail) from None
    return output
