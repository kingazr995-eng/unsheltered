"""M1 资料模型最小实现：source / external id / source_file。"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Optional, Sequence

from ..storage import BlobRef, put_blob, sha256_file

SOURCE_KINDS = {"book", "paper", "report", "video", "news", "data"}
ACCESS_LEVELS = {"public", "internal", "private", "restricted"}
SCHEMES = {"isbn13", "isbn10", "doi", "url", "arxiv", "news_id", "video_id", "other"}
MIME_BY_SUFFIX = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".html": "text/html",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class IngestError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExternalId:
    scheme: str
    value: str


@dataclass(frozen=True)
class SourceSpec:
    kind: str
    title: str
    authors: Sequence[str] = ()
    year: Optional[int] = None
    language: str = "zh"
    publisher: Optional[str] = None
    edition: Optional[str] = None
    page_count: Optional[int] = None
    duration_seconds: Optional[int] = None
    isbn: Optional[str] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    discipline: Sequence[str] = ()
    access: str = "internal"
    metadata: Dict[str, Any] = field(default_factory=dict)
    published_at: Optional[str] = None
    collected_at: Optional[str] = None
    external_ids: Sequence[ExternalId] = ()


def normalize_external_id(scheme: str, value: str) -> str:
    text = value.strip()
    if scheme == "doi":
        text = re.sub(r"^https?://(dx\.)?doi\.org/", "", text, flags=re.I)
        return text.lower()
    if scheme in ("isbn10", "isbn13"):
        return re.sub(r"[^0-9Xx]", "", text).upper()
    if scheme == "url":
        return text.rstrip("/")
    return text.lower()


def validate_source(spec: SourceSpec) -> None:
    if spec.kind not in SOURCE_KINDS:
        raise IngestError("不支持的资料类型：%s" % spec.kind)
    if not spec.title.strip():
        raise IngestError("title 不能为空")
    if spec.access not in ACCESS_LEVELS:
        raise IngestError("不支持的 access：%s" % spec.access)
    for ext in spec.external_ids:
        if ext.scheme not in SCHEMES:
            raise IngestError("不支持的外部标识 scheme：%s" % ext.scheme)
        if not ext.value.strip():
            raise IngestError("外部标识 value 不能为空")
    if spec.kind == "book" and not spec.page_count:
        raise IngestError("book 需要 page_count")
    if spec.kind == "video" and not spec.duration_seconds:
        raise IngestError("video 需要 duration_seconds")
    if spec.kind == "paper" and not (spec.doi or spec.url or
                                     any(e.scheme == "doi" for e in spec.external_ids)):
        raise IngestError("paper 需要 doi 或 url")


def register_source(conn, spec: SourceSpec, actor: str = "cli") -> str:
    """按外部标识去重后登记 source；返回 source_id。"""
    validate_source(spec)
    normalized = [(e.scheme, normalize_external_id(e.scheme, e.value))
                  for e in spec.external_ids]
    for scheme, value in normalized:
        row = conn.execute(
            "SELECT source_id FROM source_external_ids WHERE scheme=%s AND normalized_value=%s",
            (scheme, value)).fetchone()
        if row:
            conn.execute(
                """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
                   VALUES (%s, 'source.register.duplicate', 'sources', %s, %s)""",
                (actor, str(row[0]), json.dumps({"scheme": scheme, "value": value})))
            return str(row[0])

    source_id = conn.execute(
        """INSERT INTO sources
           (kind, title, title_orig, authors, year, publisher, edition, language,
            page_count, duration_seconds, isbn, doi, url, discipline, access,
            metadata, published_at, collected_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (spec.kind, spec.title.strip(), None, list(spec.authors), spec.year,
         spec.publisher, spec.edition, spec.language, spec.page_count,
         spec.duration_seconds, spec.isbn, spec.doi, spec.url, list(spec.discipline),
         spec.access, json.dumps(spec.metadata, ensure_ascii=False),
         spec.published_at, spec.collected_at)).fetchone()[0]

    for scheme, value in normalized:
        conn.execute(
            """INSERT INTO source_external_ids (source_id, scheme, value, normalized_value)
               VALUES (%s,%s,%s,%s)""", (source_id, scheme, value, value))

    conn.execute(
        """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
           VALUES (%s, 'source.register', 'sources', %s, %s)""",
        (actor, str(source_id), json.dumps({"kind": spec.kind, "title": spec.title})))
    return str(source_id)


def _guess_mime(path: str, override: Optional[str]) -> str:
    if override:
        return override
    suffix = os.path.splitext(path)[1].lower()
    return MIME_BY_SUFFIX.get(suffix, "application/octet-stream")


def attach_file(conn, source_id: str, src_path: str, storage_root: str,
                role: str = "original", mime: Optional[str] = None,
                actor: str = "cli") -> Dict[str, Any]:
    """把原始文件写入内容寻址存储并登记；同 sha 幂等。"""
    ref: BlobRef = put_blob(src_path, storage_root)
    existing = conn.execute(
        """SELECT id, source_id, sha256, size_bytes, storage_path
           FROM source_files WHERE sha256=%s""", (ref.sha256,)).fetchone()
    if existing:
        if str(existing[1]) != source_id:
            raise IngestError("文件已登记到其他 source：%s" % existing[1])
        conn.execute(
            """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
               VALUES (%s, 'source_file.attach.duplicate', 'source_files', %s, %s)""",
            (actor, str(existing[0]), json.dumps({"sha256": ref.sha256})))
        return {"source_file_id": str(existing[0]), "sha256": ref.sha256,
                "size_bytes": int(existing[3]), "storage_path": existing[4],
                "deduplicated": True}

    import psycopg
    try:
        with conn.transaction():
            source_file_id = conn.execute(
                """INSERT INTO source_files
                   (source_id, sha256, size_bytes, mime, storage_path, role, origin)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (source_id, ref.sha256, ref.size_bytes, _guess_mime(src_path, mime),
                 ref.storage_path, role,
                 json.dumps({"src_path": os.path.abspath(src_path),
                             "collected_at": spec_time()}, ensure_ascii=False))).fetchone()[0]
    except psycopg.errors.UniqueViolation:
        # D2：并发同 SHA ingest —— 另一事务已登记，本事务回查并复用
        existing = conn.execute(
            """SELECT id, source_id, sha256, size_bytes, storage_path
               FROM source_files WHERE sha256=%s""", (ref.sha256,)).fetchone()
        if not existing:
            raise
        if str(existing[1]) != source_id:
            raise IngestError("文件已登记到其他 source：%s" % existing[1])
        return {"source_file_id": str(existing[0]), "sha256": ref.sha256,
                "size_bytes": int(existing[3]), "storage_path": existing[4],
                "deduplicated": True}
    conn.execute(
        """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
           VALUES (%s, 'source_file.attach', 'source_files', %s, %s)""",
        (actor, str(source_file_id), json.dumps({"sha256": ref.sha256,
                                                 "size_bytes": ref.size_bytes})))
    return {"source_file_id": str(source_file_id), "sha256": ref.sha256,
            "size_bytes": ref.size_bytes, "storage_path": ref.storage_path,
            "deduplicated": False}


def spec_time() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def ingest(conn, storage_root: str, src_path: str, spec: SourceSpec,
           role: str = "original", mime: Optional[str] = None,
           actor: str = "cli") -> Dict[str, Any]:
    """登记 source + 原始文件；两者必须同一事务。

    否则“文件已登记到其他 source”时会在库里留下一个没有文件、没有项目的孤立 Source。
    """
    with conn.transaction():
        source_id = register_source(conn, spec, actor=actor)
        file_info = attach_file(conn, source_id, src_path, storage_root,
                                role=role, mime=mime, actor=actor)
    return {"source_id": source_id, **file_info}
