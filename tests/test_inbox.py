"""C1-1：INBOX 与来源登记的验收测试。

覆盖：内容寻址布局、source 查重、document 存证、原始文件不可变、
以及「五种异常」逐条验证。全部跑在临时数据库（conftest 的 pgserver 集群）+ 临时存储目录。
"""
from __future__ import annotations

import os
import stat

import pytest

from unsheltered.inbox import (
    CorruptBlob,
    DuplicateFile,
    DuplicateSource,
    InvalidMetadata,
    MissingFile,
    SourceMeta,
    blob_path,
    ingest,
    sha256_file,
    validate_meta,
)


@pytest.fixture
def storage(tmp_path):
    root = tmp_path / "managed_storage"
    return str(root)


@pytest.fixture
def book_pdf(tmp_path):
    path = tmp_path / "book.pdf"
    path.write_bytes(b"%PDF-1.4 C1-1 inbox test payload\n" * 50)
    return str(path)


BOOK = dict(kind="book", title="测试书：溯源与登记", authors=("某人",), year=2024,
            page_count=320, language="zh")


def make_meta(**over):
    data = dict(BOOK)
    data.update(over)
    return SourceMeta(**data)


def counts(conn):
    q = lambda s: conn.execute(s).fetchone()[0]
    return (q("SELECT count(*) FROM sources"), q("SELECT count(*) FROM documents"))


def storage_files(storage_root):
    found = []
    for root, _dirs, files in os.walk(storage_root):
        for name in files:
            found.append(os.path.join(root, name))
    return found


# ---------------------------------------------------------------- 正向

def test_ingest_creates_content_addressed_blob_and_rows(conn, storage, book_pdf):
    result = ingest(conn, storage, book_pdf, make_meta())

    digest, size = sha256_file(book_pdf)
    assert result.sha256 == digest
    assert result.size == size

    # 布局：managed_storage/<前两位>/<sha256>，不按文件名分桶
    expected = os.path.join(storage, digest[:2], digest)
    assert result.blob_path == expected
    assert os.path.isfile(expected)
    assert blob_path(storage, digest) == expected

    # 原始文件不可变：只读权限 + 内容哈希与源文件一致
    mode = stat.S_IMODE(os.stat(expected).st_mode)
    assert mode == 0o444, "写入后应为只读，实际 %o" % mode
    assert sha256_file(expected) == (digest, size)

    # source 登记正确
    row = conn.execute("""SELECT kind, title, authors, year, page_count, language, access,
                               metadata->>'inbox_sha256'
                        FROM sources WHERE id=%s""", (result.source_id,)).fetchone()
    assert row[0] == "book" and row[1] == "测试书：溯源与登记"
    assert row[2] == ["某人"] and row[3] == 2024 and row[4] == 320
    assert row[5] == "zh" and row[6] == "internal" and row[7] == digest

    # document 存证正确
    doc = conn.execute("""SELECT source_id, version, is_current, kind, parser, file_sha256,
                               status, page_count
                        FROM documents WHERE id=%s""", (result.document_id,)).fetchone()
    assert str(doc[0]) == result.source_id
    assert doc[1] == 1 and doc[2] is True
    assert doc[3] == "pdf" and doc[4] == "manual"
    assert doc[5] == digest and doc[6] == "pending" and doc[7] == 320

    # 登记动作写审计（与建行同一事务）
    row = conn.execute("""SELECT actor, action, entity, entity_id, detail->>'sha256'
                          FROM audit_log WHERE action='inbox_ingest'
                          ORDER BY id DESC LIMIT 1""").fetchone()
    assert row is not None and row[1] == "inbox_ingest" and row[2] == "sources"
    assert str(row[3]) == result.source_id and row[4] == digest


def test_document_kind_inferred_from_extension(conn, storage, tmp_path):
    cases = {".pdf": "pdf", ".epub": "epub", ".txt": "manual", ".docx": "manual"}
    created = []
    for i, (ext, expected) in enumerate(cases.items()):
        path = tmp_path / ("f%d%s" % (i, ext))
        path.write_bytes(b"payload-" + ext.encode())
        meta = make_meta(title="类型推断 %s" % ext, doi="10.9000/infer%d" % i, page_count=10)
        result = ingest(conn, storage, str(path), meta)
        created.append((result, expected))
    for result, expected in created:
        kind = conn.execute("SELECT kind FROM documents WHERE id=%s", (result.document_id,)).fetchone()[0]
        assert kind == expected


def test_adopts_existing_blob_without_rewrite(conn, storage, book_pdf):
    """blob 已存在但数据库无记录（崩溃遗留）→ 校验后采用，不重写。"""
    digest, size = sha256_file(book_pdf)
    target = blob_path(storage, digest)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(book_pdf, "rb") as src, open(target, "wb") as dst:
        dst.write(src.read())
    os.chmod(target, 0o444)
    before_mtime = os.stat(target).st_mtime_ns

    result = ingest(conn, storage, book_pdf, make_meta())
    assert result.adopted_blob is True
    assert os.stat(target).st_mtime_ns == before_mtime, "不应重写已有 blob"


# ---------------------------------------------------------------- 五种异常

def test_exception_1_duplicate_source_by_doi(conn, storage, book_pdf, tmp_path):
    first = ingest(conn, storage, book_pdf, make_meta(doi="10.1234/dup"))
    other = tmp_path / "other.pdf"
    other.write_bytes(b"another file entirely")
    with pytest.raises(DuplicateSource) as exc:
        ingest(conn, storage, str(other), make_meta(title="另一本书", doi="10.1234/DUP"))
    assert exc.value.code == "DUPLICATE_SOURCE"
    assert exc.value.detail["existing_source_id"] == first.source_id
    assert counts(conn) == (1, 1), "异常时不得写任何行"


def test_exception_1b_duplicate_source_by_title_and_year(conn, storage, book_pdf, tmp_path):
    ingest(conn, storage, book_pdf, make_meta())
    other = tmp_path / "same-title.pdf"
    other.write_bytes(b"different bytes for same title")
    with pytest.raises(DuplicateSource):
        ingest(conn, storage, str(other), make_meta(title="  测试书：溯源与登记  "))
    assert counts(conn) == (1, 1)


def test_exception_2_duplicate_file(conn, storage, book_pdf):
    first = ingest(conn, storage, book_pdf, make_meta(doi="10.1/first"))
    with pytest.raises(DuplicateFile) as exc:
        ingest(conn, storage, book_pdf, make_meta(title="不同来源", doi="10.1/second"))
    assert exc.value.code == "DUPLICATE_FILE"
    assert exc.value.detail["existing_document_id"] == first.document_id
    assert counts(conn) == (1, 1)


def test_exception_3_missing_file(conn, storage, tmp_path):
    with pytest.raises(MissingFile) as exc:
        ingest(conn, storage, str(tmp_path / "does-not-exist.pdf"), make_meta())
    assert exc.value.code == "MISSING_FILE"

    directory = tmp_path / "a-directory"
    directory.mkdir()
    with pytest.raises(MissingFile):
        ingest(conn, storage, str(directory), make_meta())
    assert counts(conn) == (0, 0)


def test_exception_4_corrupt_existing_blob(conn, storage, book_pdf):
    digest, _size = sha256_file(book_pdf)
    target = blob_path(storage, digest)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    target_bytes = b"CORRUPTED CONTENT - must not be overwritten"
    with open(target, "wb") as fh:
        fh.write(target_bytes)

    with pytest.raises(CorruptBlob) as exc:
        ingest(conn, storage, book_pdf, make_meta())
    assert exc.value.code == "CORRUPT_BLOB"
    # 绝不覆盖既有内容
    with open(target, "rb") as fh:
        assert fh.read() == target_bytes
    assert counts(conn) == (0, 0)


@pytest.mark.parametrize("over, fragment", [
    (dict(kind="movie"), "kind"),
    (dict(title="   "), "title"),
    (dict(kind="book", page_count=None), "page_count"),
    (dict(kind="video", page_count=None, duration_seconds=None), "duration_seconds"),
    (dict(kind="paper", page_count=None, doi=None, url=None), "doi"),
    (dict(access="secret"), "access"),
    (dict(language="fr"), "language"),
    (dict(year=3000), "year"),
])
def test_exception_5_invalid_metadata(conn, storage, book_pdf, over, fragment):
    with pytest.raises(InvalidMetadata) as exc:
        ingest(conn, storage, book_pdf, make_meta(**over))
    assert exc.value.code == "INVALID_METADATA"
    assert fragment in str(exc.value)
    assert counts(conn) == (0, 0)


def test_exception_5_does_not_write_blob(conn, storage, book_pdf):
    with pytest.raises(InvalidMetadata):
        ingest(conn, storage, book_pdf, make_meta(kind="movie"))
    assert storage_files(storage) == [], "元数据不合法时不应产生任何 blob"


# ---------------------------------------------------------------- 一致性与清理

def test_no_temp_files_left_behind(conn, storage, book_pdf, tmp_path):
    ingest(conn, storage, book_pdf, make_meta())
    leftovers = [p for p in storage_files(storage) if os.path.basename(p).startswith(".tmp-")]
    assert leftovers == []


def test_validate_meta_is_pure():
    """validate_meta 不碰数据库，可独立用于前置校验。"""
    from unsheltered.inbox import validate_meta as vm

    assert vm(make_meta()).kind == "book"
    with pytest.raises(InvalidMetadata):
        vm(make_meta(kind="paper", doi=None, url=None))

# ---------------------------------------------------------------- CLI 端到端

def test_cli_ingest_end_to_end(pg_env, tmp_path):
    """CLI 是交付接口：用独立库跑一遍真实子进程，验证接线与退出码。"""
    import dataclasses
    import json
    import subprocess
    import sys

    from dbtest import open_guarded
    from unsheltered import migrations

    settings = pg_env["settings"]
    admin = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    admin.execute("DROP DATABASE IF EXISTS inbox_cli_test")
    admin.execute("CREATE DATABASE inbox_cli_test")
    admin.close()

    other = dataclasses.replace(settings, pg_db="inbox_cli_test")
    migrations.apply_all(other, verbose=False)

    book = tmp_path / "cli-book.pdf"
    book.write_bytes(b"%PDF-1.4 cli payload")
    storage = str(tmp_path / "managed_storage")
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": "src",
        "POSTGRES_SOCKET_DIR": str(settings.pg_socket_dir),
        "POSTGRES_PORT": str(settings.pg_port),
        "POSTGRES_DB": "inbox_cli_test",
        "POSTGRES_USER": settings.pg_user,
    })
    env.pop("POSTGRES_HOST", None)

    def run(*args):
        return subprocess.run([sys.executable, "-m", "unsheltered", "inbox", "ingest", *args],
                              capture_output=True, text=True, cwd=os.getcwd(), env=env)

    ok = run(str(book), "--kind", "book", "--title", "CLI 测试书", "--page-count", "88",
             "--storage", storage, "--json")
    assert ok.returncode == 0, ok.stderr
    payload = json.loads(ok.stdout.strip().splitlines()[-1])
    assert os.path.isfile(payload["blob_path"])
    assert payload["sha256"] == sha256_file(str(book))[0]

    dup = run(str(book), "--kind", "book", "--title", "CLI 另一本", "--page-count", "88",
              "--storage", storage)
    assert dup.returncode == 3, dup.stdout + dup.stderr
    assert "DUPLICATE_FILE" in dup.stderr

    bad = run(str(book), "--kind", "book", "--title", "缺页码", "--storage", storage)
    assert bad.returncode == 3
    assert "INVALID_METADATA" in bad.stderr

    cleanup = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    try:
        cleanup.execute("DROP DATABASE IF EXISTS inbox_cli_test")
    finally:
        cleanup.close()

# ---------------------------------------------------------------- 018 配套：元数据状态与孤儿清理

def test_unknown_language_is_not_fabricated(conn, storage, book_pdf):
    """不传 language 时不得默认成 zh：落 other + language_status=unknown。"""
    meta = SourceMeta(kind="book", title="未知语言的书", page_count=10)
    assert meta.language is None
    result = ingest(conn, storage, book_pdf, meta)
    row = conn.execute("""SELECT language, metadata->>'language_status', metadata->>'authors_status'
                          FROM sources WHERE id=%s""", (result.source_id,)).fetchone()
    assert row[0] == "other", "未知语言不得写成 zh"
    assert row[1] == "unknown" and row[2] == "unknown"


def test_declared_metadata_marks_status_declared(conn, storage, book_pdf):
    result = ingest(conn, storage, book_pdf, make_meta())   # 带 language=zh、authors=("某人",)
    row = conn.execute("""SELECT metadata->>'language_status', metadata->>'authors_status'
                          FROM sources WHERE id=%s""", (result.source_id,)).fetchone()
    assert row == ("declared", "declared")


def test_unique_violation_maps_to_duplicate_file(conn, storage, book_pdf, monkeypatch):
    """绕过应用预检（模拟并发窗口）时，数据库约束拒绝并映射成 DuplicateFile。"""
    from unsheltered import inbox as inbox_mod

    first = ingest(conn, storage, book_pdf, make_meta(doi="10.9/race"))
    monkeypatch.setattr(inbox_mod, "_find_duplicate_file", lambda conn_, digest: None)

    with pytest.raises(DuplicateFile) as exc:
        ingest(conn, storage, book_pdf, make_meta(title="并发来源", doi="10.9/race-2"))
    assert exc.value.detail["existing_document_id"] == first.document_id
    # 已有行引用该 blob → 不得删除
    assert os.path.exists(first.blob_path)
    assert conn.execute("SELECT count(*) FROM documents WHERE file_sha256=%s",
                        (first.sha256,)).fetchone()[0] == 1


def test_orphan_blob_detection_and_removal(conn, storage, book_pdf):
    from unsheltered.inbox import _discard_orphan_blob, find_orphan_blobs

    digest, _ = sha256_file(book_pdf)
    orphan = blob_path(storage, digest)
    os.makedirs(os.path.dirname(orphan), exist_ok=True)
    with open(orphan, "wb") as fh:
        fh.write(b"orphan")
    assert find_orphan_blobs(conn, storage) == [orphan]

    # 无引用 + created_blob=True → 删除
    _discard_orphan_blob(conn, digest, orphan, True)
    assert not os.path.exists(orphan)
    assert find_orphan_blobs(conn, storage) == []


def test_discard_keeps_blob_that_is_referenced(conn, storage, book_pdf):
    from unsheltered.inbox import _discard_orphan_blob

    result = ingest(conn, storage, book_pdf, make_meta())
    _discard_orphan_blob(conn, result.sha256, result.blob_path, True)
    assert os.path.exists(result.blob_path), "被引用的 blob 不得删除"
    assert find_orphan_blobs_safe(conn, storage) == []


def find_orphan_blobs_safe(conn, storage):
    from unsheltered.inbox import find_orphan_blobs
    return find_orphan_blobs(conn, storage)
