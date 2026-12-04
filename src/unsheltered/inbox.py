"""INBOX 与来源登记（C1-1）。

内容寻址存储（content-addressed storage）：

    managed_storage/<sha256 前两位>/<sha256>

不变量（这些是设计约束，不是建议）：

1. **一个 sha256 只对应一份内容**。写入后设为只读（0444），任何情况下不覆盖。
2. **已存在的 blob 先校验再采用**：大小或哈希不符 → `CorruptBlob`，绝不覆盖、绝不继续。
3. **source 层查重**（DOI / ISBN / 类型+标题+年份），重复即拒。
4. **document 层存证**：`documents.file_sha256` 记录"这份内容属于哪次登记"；
   同一个 sha256 已登记过 → `DuplicateFile`。
5. **失败不留半成品**：异常路径不写数据库行；本次新建的 blob 会被清理，
   本次新建的临时文件一定会被删除。

五种异常（验收逐条对应）：

| 异常类 | code | 触发条件 |
|---|---|---|
| `DuplicateSource` | `DUPLICATE_SOURCE` | DOI/ISBN/（类型+标题+年份）已存在 |
| `DuplicateFile` | `DUPLICATE_FILE` | 同一 sha256 已登记为 document |
| `MissingFile` | `MISSING_FILE` | 路径不存在 / 不是文件 / 不可读 |
| `CorruptBlob` | `CORRUPT_BLOB` | 已有 blob 内容与 sha256 不符，或复制校验失败 |
| `InvalidMetadata` | `INVALID_METADATA` | 必填缺失、枚举越界、与 DB 约束冲突（如 book 无页码） |
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

import psycopg

from . import vocab

CHUNK = 1024 * 1024          # 1 MiB
BLOB_MODE = 0o444            # 写入后只读

# metadata 中的应用层约定 key（精确拼写，见 docs/30-INBOX元数据规范.md；
# 数据库无法约束 JSONB 的拼写，只能靠常量 + 规范 + 测试）
LANGUAGE_STATUS = {"declared", "unknown", "not_applicable"}
AUTHORS_STATUS = {"declared", "unknown", "none"}

# 扩展名 → documents.kind（015 的 CHECK 只允许 pdf/epub/ocr/manual）
_EXT_TO_DOC_KIND = {
    ".pdf": "pdf",
    ".epub": "epub",
}


# ---------------------------------------------------------------- 异常

class InboxError(Exception):
    """INBOX 异常的基类。code 用于验收与日志检索。"""

    code = "INBOX_ERROR"

    def __init__(self, message: str, **detail: Any) -> None:
        super().__init__(message)
        self.detail = detail


class DuplicateSource(InboxError):
    code = "DUPLICATE_SOURCE"


class DuplicateFile(InboxError):
    code = "DUPLICATE_FILE"


class MissingFile(InboxError):
    code = "MISSING_FILE"


class CorruptBlob(InboxError):
    code = "CORRUPT_BLOB"


class InvalidMetadata(InboxError):
    code = "INVALID_METADATA"


# ---------------------------------------------------------------- 元数据

@dataclass(frozen=True)
class SourceMeta:
    """登记一本书/一篇论文所需的元数据。"""

    kind: str
    title: str
    authors: Tuple[str, ...] = ()
    year: Optional[int] = None
    publisher: Optional[str] = None
    edition: Optional[str] = None
    language: Optional[str] = None
    page_count: Optional[int] = None
    duration_seconds: Optional[int] = None
    isbn: Optional[str] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    discipline: Tuple[str, ...] = ()
    access: str = "internal"


def validate_meta(meta: SourceMeta) -> SourceMeta:
    """在碰数据库之前把能不合法拦下来（对应 InvalidMetadata）。"""
    problems = []

    if meta.kind not in vocab.SOURCE_KIND:
        problems.append("kind=%r 不在 %s" % (meta.kind, sorted(vocab.SOURCE_KIND)))
    if not meta.title or not meta.title.strip():
        problems.append("title 不能为空")
    if meta.access not in vocab.ACCESS_LEVEL:
        problems.append("access=%r 不在 %s" % (meta.access, sorted(vocab.ACCESS_LEVEL)))
    if meta.language is not None and meta.language not in ("zh", "en", "bo", "other"):
        problems.append("language=%r 只允许 zh/en/bo/other（未知请不传，落库为 other + language_status=unknown）"
                        % meta.language)
    if meta.year is not None and not (-3000 <= meta.year <= 2200):
        problems.append("year=%r 超出 -3000..2200" % meta.year)

    # 与数据库 CHECK 对齐，避免落到 CheckViolation
    if meta.kind == "book" and not meta.page_count:
        problems.append("kind=book 必须提供 page_count（DB 约束 book_needs_page_count）")
    if meta.kind == "video" and not meta.duration_seconds:
        problems.append("kind=video 必须提供 duration_seconds（DB 约束 video_needs_duration）")
    if meta.kind == "paper" and not (meta.doi or meta.url):
        problems.append("kind=paper 必须提供 doi 或 url（DB 约束 paper_prefers_doi_or_url）")
    if meta.page_count is not None and meta.page_count <= 0:
        problems.append("page_count 必须 > 0")
    if meta.duration_seconds is not None and meta.duration_seconds <= 0:
        problems.append("duration_seconds 必须 > 0")

    if problems:
        raise InvalidMetadata("元数据不合法：" + "；".join(problems), problems=problems)
    return meta


# ---------------------------------------------------------------- 存储

def sha256_file(path: str) -> Tuple[str, int]:
    """流式计算 sha256 与字节数（不把文件读进内存）。"""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def blob_path(storage_root: str, digest: str) -> str:
    """内容寻址路径：managed_storage/aa/<sha256>。"""
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("不是合法的 sha256：%r" % (digest,))
    return os.path.join(storage_root, digest[:2], digest)


def _ensure_blob(storage_root: str, src_path: str, digest: str, size: int) -> Tuple[str, bool]:
    """确保 blob 存在且内容正确。返回 (路径, 是否本次新建)。

    - 已存在：重新计算哈希，不符 → CorruptBlob（不覆盖）
    - 不存在：写临时文件 → 复制时校验 → 原子 rename → chmod 0444
    """
    target = blob_path(storage_root, digest)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)

    if os.path.exists(target):
        existing_digest, existing_size = sha256_file(target)
        if existing_size != size or existing_digest != digest:
            raise CorruptBlob(
                "存储中已有同名 blob，但内容不符：期望 %s(%d 字节)，实际 %s(%d 字节)"
                % (digest, size, existing_digest, existing_size),
                expected=digest, actual=existing_digest, path=target)
        return target, False

    tmp = os.path.join(directory, ".tmp-%s-%s" % (digest[:12], uuid.uuid4().hex))
    copied = 0
    copy_digest = hashlib.sha256()
    try:
        with open(src_path, "rb") as src, open(tmp, "wb") as dst:
            while True:
                block = src.read(CHUNK)
                if not block:
                    break
                copy_digest.update(block)
                dst.write(block)
                copied += len(block)
            dst.flush()
            os.fsync(dst.fileno())
        if copied != size or copy_digest.hexdigest() != digest:
            raise CorruptBlob(
                "复制校验失败：期望 %s(%d 字节)，实际 %s(%d 字节)"
                % (digest, size, copy_digest.hexdigest(), copied),
                expected=digest, actual=copy_digest.hexdigest())
        os.replace(tmp, target)          # 原子替换：读者不会看到半个文件
        os.chmod(target, BLOB_MODE)      # 只读：原文件不可变
        return target, True
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------- 查重

def _find_duplicate_source(conn, meta: SourceMeta) -> Optional[str]:
    sql = """SELECT id FROM sources
             WHERE deleted_at IS NULL AND (
                   (%s::text IS NOT NULL AND doi IS NOT NULL AND lower(doi) = lower(%s::text))
                OR (%s::text IS NOT NULL AND isbn IS NOT NULL
                    AND replace(isbn,'-','') = replace(%s::text,'-',''))
                OR (kind = %s AND lower(btrim(title)) = lower(btrim(%s::text))
                    AND coalesce(year, 0) = coalesce(%s::int, 0))
             )
             LIMIT 1"""
    row = conn.execute(sql, (meta.doi, meta.doi, meta.isbn, meta.isbn,
                             meta.kind, meta.title, meta.year)).fetchone()
    return row[0] if row else None


def _find_duplicate_file(conn, digest: str):
    return conn.execute(
        "SELECT id, source_id FROM documents WHERE file_sha256 = %s LIMIT 1", (digest,)).fetchone()


def _discard_orphan_blob(conn, digest: str, blob: Optional[str], created_blob: bool) -> None:
    """删除"本次新建且无任何 document 引用"的 blob。

    宁可留下孤儿文件，也不删正在被引用的内容——所以先查引用计数。
    """
    if not created_blob or not blob or not os.path.exists(blob):
        return
    try:
        if _blob_referenced(conn, digest):
            return
    except Exception:  # noqa: BLE001 - 无法确认引用时保守不删
        return
    try:
        os.chmod(blob, 0o644)
        os.unlink(blob)
    except OSError:
        pass


def _blob_referenced(conn, digest: str) -> bool:
    """Blob 是否被登记（D1）。

    身份以 `source_files.sha256` 为准：入库即登记，尚未解析的 source_file 也必须算引用。
    兼容 020 之前的环境：source_files 表不存在时，回退到 documents.file_sha256（旧 ingress）。
    """
    has_source_files = conn.execute(
        "SELECT to_regclass('public.source_files')").fetchone()[0]
    if has_source_files is not None:
        row = conn.execute(
            "SELECT 1 FROM source_files WHERE sha256 = %s LIMIT 1", (digest,)).fetchone()
        if row is not None:
            return True
    row = conn.execute(
        "SELECT 1 FROM documents WHERE file_sha256 = %s LIMIT 1", (digest,)).fetchone()
    return row is not None


def find_orphan_blobs(conn, storage_root: str) -> List[str]:
    """列出"存储里有、但没有任何 source_file/document 引用"的 blob（兜底巡检）。

    D1：引用身份优先 source_files.sha256（入库即存在，未解析也不算孤儿）；
    pre-020 环境回退 documents.file_sha256。不代表可以随便删除——删除前应人工确认。
    """
    orphans: List[str] = []
    if not os.path.isdir(storage_root):
        return orphans
    for root, _dirs, files in os.walk(storage_root):
        for name in files:
            if name.startswith(".tmp-") or len(name) != 64:
                continue
            if any(c not in "0123456789abcdef" for c in name):
                continue
            path = os.path.join(root, name)
            if not _blob_referenced(conn, name):
                orphans.append(path)
    return sorted(orphans)


# ---------------------------------------------------------------- 结果

@dataclass(frozen=True)
class IngestResult:
    source_id: str
    document_id: str
    sha256: str
    size: int
    blob_path: str
    adopted_blob: bool          # True = 复用已存在的 blob（未重写）
    document_kind: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "document_id": self.document_id,
            "sha256": self.sha256,
            "size": self.size,
            "blob_path": self.blob_path,
            "adopted_blob": self.adopted_blob,
            "document_kind": self.document_kind,
        }


# ---------------------------------------------------------------- 主流程

def ingest(conn, storage_root: str, src_path: str, meta: SourceMeta,
           document_kind: Optional[str] = None,
           actor: str = "inbox") -> IngestResult:
    """把一份文件登记为「source + document 存证」。

    事务边界：本函数内部用 `with conn.transaction():` 包住"查重 + 建行"。
    - 传入 autocommit=True 的连接 → 真实事务，函数正常返回即已提交；
    - 传入外层事务连接（如测试 fixture）→ 退化为 SAVEPOINT，由调用方决定最终提交或回滚。
    因此**调用方负责提交**；失败时本函数保证不留下本次新建的 blob。
    """

    # ① 文件存在性（MissingFile）
    if not os.path.exists(src_path):
        raise MissingFile("找不到文件：%s" % src_path, path=src_path)
    if not os.path.isfile(src_path):
        raise MissingFile("不是普通文件：%s" % src_path, path=src_path)
    if not os.access(src_path, os.R_OK):
        raise MissingFile("文件不可读：%s" % src_path, path=src_path)

    # ② 元数据（InvalidMetadata）
    validate_meta(meta)

    # ③ 计算内容哈希（读失败也算 MissingFile）
    try:
        digest, size = sha256_file(src_path)
    except OSError as exc:
        raise MissingFile("读取文件失败：%s（%s）" % (src_path, exc), path=src_path) from None

    doc_kind = document_kind or _EXT_TO_DOC_KIND.get(os.path.splitext(src_path)[1].lower(), "manual")

    # 未知语言不得虚构为 zh：落 other + metadata.language_status=unknown
    language = meta.language or "other"
    language_status = "declared" if meta.language else "unknown"
    authors_status = "declared" if meta.authors else "unknown"

    created_blob = False
    blob = None
    try:
        with conn.transaction():
            # 同一 sha256 的并发登记串行化，避免两条 document 指向同一内容
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (digest,))

            existing_source = _find_duplicate_source(conn, meta)
            if existing_source:
                raise DuplicateSource(
                    "来源已存在（同一 DOI/ISBN/标题+年份）：source_id=%s" % existing_source,
                    existing_source_id=str(existing_source))

            existing_doc = _find_duplicate_file(conn, digest)
            if existing_doc:
                raise DuplicateFile(
                    "文件已登记过：sha256=%s → document_id=%s（source_id=%s）"
                    % (digest, existing_doc[0], existing_doc[1]),
                    existing_document_id=str(existing_doc[0]),
                    existing_source_id=str(existing_doc[1]))

            blob, created_blob = _ensure_blob(storage_root, src_path, digest, size)

            source_id = conn.execute(
                """INSERT INTO sources
                   (kind, title, authors, year, publisher, edition, language,
                    page_count, duration_seconds, isbn, doi, url, discipline, access, metadata)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                   RETURNING id""",
                (meta.kind, meta.title.strip(), list(meta.authors), meta.year,
                 meta.publisher, meta.edition, language, meta.page_count,
                 meta.duration_seconds, meta.isbn, meta.doi, meta.url,
                 list(meta.discipline), meta.access,
                 json.dumps({"inbox_sha256": digest, "inbox_size": size,
                             "language_status": language_status,
                             "authors_status": authors_status})),
            ).fetchone()[0]

            document_id = conn.execute(
                """INSERT INTO documents
                   (source_id, version, is_current, kind, parser, file_sha256,
                    page_count, language, status, access)
                   VALUES (%s, 1, true, %s, 'manual', %s, %s, %s, 'pending', %s)
                   RETURNING id""",
                (source_id, doc_kind, digest, meta.page_count, language, meta.access),
            ).fetchone()[0]

            # 登记动作留审计（成功路径；异常路径不写行也不写审计）
            conn.execute(
                """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
                   VALUES (%s, 'inbox_ingest', 'sources', %s, %s::jsonb)""",
                (actor, str(source_id), json.dumps({
                    "document_id": str(document_id),
                    "sha256": digest,
                    "size": size,
                    "blob_adopted": not created_blob,
                    "source_kind": meta.kind,
                })))
    except psycopg.errors.UniqueViolation as exc:
        # 018 之后：并发窗口内可能已绕过应用预检，由数据库拒绝。
        # 此时 blob 可能已经落盘 —— 必须走同一错误路径清理（有引用则保留）。
        duplicate = None
        try:
            duplicate = conn.execute(
                "SELECT id, source_id FROM documents WHERE file_sha256 = %s LIMIT 1",
                (digest,)).fetchone()
        except Exception:  # noqa: BLE001 - 查询失败不应掩盖原始错误
            duplicate = None
        _discard_orphan_blob(conn, digest, blob, created_blob)
        if "documents_file_sha256_unique" in str(exc) or duplicate is not None:
            detail = {}
            if duplicate is not None:
                detail = {"existing_document_id": str(duplicate[0]),
                          "existing_source_id": str(duplicate[1])}
            raise DuplicateFile(
                "文件已登记过（数据库唯一约束拒绝）：sha256=%s%s"
                % (digest, "；document_id=%s" % duplicate[0] if duplicate else ""),
                **detail) from None
        raise
    except Exception:
        # 其余失败：本次新建的 blob 若无任何行引用则删除
        _discard_orphan_blob(conn, digest, blob, created_blob)
        raise

    return IngestResult(
        source_id=str(source_id),
        document_id=str(document_id),
        sha256=digest,
        size=size,
        blob_path=blob,
        adopted_blob=not created_blob,
        document_kind=doc_kind,
    )
