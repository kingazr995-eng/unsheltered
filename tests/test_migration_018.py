"""迁移 018（documents.file_sha256 唯一）与回滚工件的验收测试。

覆盖：
- 018 记录、约束、结构计数
- NULL 语义（多 NULL 共存）、非 NULL 全局唯一（跨 source）
- 既有格式 CHECK 仍然有效（大写/长度）
- 预检：有重复数据时 018 必须失败并整体回滚
- 回滚工件：删约束、写 audit_log、不动 schema_migrations
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import shutil
import tempfile

import pytest

from unsheltered import migrations

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATIONS = migrations.MIGRATIONS_DIR
ROLLBACK = os.path.join(ROOT, "maintenance", "rollback", "019_rollback_018.sql")
MIG_018 = os.path.join(MIGRATIONS, "018_documents_file_sha256_unique.sql")

HASH_A = hashlib.sha256(b"file-a").hexdigest()
HASH_B = hashlib.sha256(b"file-b").hexdigest()


def fails(conn, sql, params, fragment):
    import psycopg

    with pytest.raises(psycopg.Error) as exc:
        with conn.transaction():
            conn.execute(sql, params)
    message = str(exc.value)
    assert fragment in message, "错误信息里没有「%s」，实际：%s" % (fragment, message[:300])
    return message


def make_source(conn, title="018 测试来源"):
    return conn.execute("""INSERT INTO sources (kind, title, year, page_count)
                           VALUES ('book', %s, 2024, 100) RETURNING id""", (title,)).fetchone()[0]


def make_doc(conn, source_id, version, sha=None, source_file_id=None):
    return conn.execute("""INSERT INTO documents
        (source_id, source_file_id, version, is_current, kind, parser, file_sha256, page_count, status)
        VALUES (%s, %s, %s, false, 'pdf', 'manual', %s, 100, 'pending') RETURNING id""",
        (source_id, source_file_id, version, sha)).fetchone()[0]


def make_source_file(conn, source_id, sha, role="original"):
    return conn.execute("""INSERT INTO source_files
        (source_id, sha256, size_bytes, mime, storage_path, role)
        VALUES (%s, %s, 100, 'application/pdf', %s, %s) RETURNING id""",
        (source_id, sha, "blobs/" + sha, role)).fetchone()[0]


# ---------------------------------------------------------------- 结构与语义

def test_018_recorded_and_constraint_present(conn):
    """018 已登记；020 起其全局唯一约束由 per-file current 唯一索引替换（数据模型 §9）。"""
    row = conn.execute("""SELECT version FROM schema_migrations
                          WHERE version = '018_documents_file_sha256_unique.sql'""").fetchone()
    assert row is not None

    old = conn.execute("""SELECT 1 FROM pg_constraint
                          WHERE conname='documents_file_sha256_unique'
                            AND conrelid='documents'::regclass""").fetchone()
    assert old is None, "020 应已替换 018 的全局唯一约束"
    new = conn.execute("""SELECT 1 FROM pg_indexes
                          WHERE schemaname='public'
                            AND indexname='documents_file_sha256_current_uidx'""").fetchone()
    assert new is not None, "020 应建立 per-file current 唯一索引"


def test_structure_counts_after_018(conn):
    """020/023 之后结构演进：断言关键对象存在，不再硬编码历史计数。"""
    q = lambda s: conn.execute(s).fetchone()[0]
    for table in ("source_files", "parsing_runs", "review_items",
                  "task_runs", "task_profiles", "source_external_ids"):
        assert q("SELECT to_regclass('public.%s')" % table) is not None, table
    assert q("""SELECT count(*) FROM pg_constraint
                WHERE conname='documents_source_file_hash_fkey'""") == 1
    assert q("SELECT count(*) FROM pg_indexes WHERE indexname='documents_one_current_per_file_idx'") == 1


def test_multiple_null_hashes_allowed(conn):
    sid = make_source(conn)
    make_doc(conn, sid, 1, None)
    make_doc(conn, sid, 2, None)   # NULL 互不相同
    assert conn.execute("SELECT count(*) FROM documents WHERE file_sha256 IS NULL").fetchone()[0] == 2


def test_duplicate_non_null_hash_rejected(conn):
    """同一文件允许多解析版本；但 documents.file_sha256 必须与 source_files 一致。"""
    sid = make_source(conn)
    sf = make_source_file(conn, sid, HASH_A)
    make_doc(conn, sid, 1, HASH_A, source_file_id=sf)
    make_doc(conn, sid, 2, HASH_A, source_file_id=sf)  # 同文件多版本：允许
    fails(conn, """INSERT INTO documents
                   (source_id, source_file_id, version, is_current, kind, parser,
                    file_sha256, page_count, status)
                   VALUES (%s, %s, 99, false, 'pdf', 'manual', %s, 100, 'pending')""",
          (sid, sf, HASH_B), "documents_source_file_hash_fkey")


def test_non_null_hash_unique_across_sources(conn):
    """原始文件内容身份由 source_files.sha256 全局唯一保证。"""
    sid1 = make_source(conn, "来源一")
    sid2 = make_source(conn, "来源二")
    make_source_file(conn, sid1, HASH_B)
    fails(conn, """INSERT INTO source_files
                   (source_id, sha256, size_bytes, mime, storage_path)
                   VALUES (%s, %s, 100, 'application/pdf', %s)""",
          (sid2, HASH_B, "blobs/" + HASH_B), "source_files_sha256_key")


@pytest.mark.parametrize("bad,fragment", [
    ("A" * 64, "file_sha256"),       # 大写：既有 CHECK 只认小写
    ("a" * 63, "file_sha256"),       # 太短
    ("a" * 65, "character(64)"),     # 太长：char(64) 长度先拒绝
])
def test_existing_format_check_still_enforced(conn, bad, fragment):
    sid = make_source(conn)
    fails(conn, """INSERT INTO documents (source_id, version, is_current, kind, parser,
                   file_sha256, page_count, status)
                   VALUES (%s, 1, false, 'pdf', 'manual', %s, 100, 'pending')""",
          (sid, bad), fragment)


# ---------------------------------------------------------------- 迁移安全性

def _make_db(pg_env, name):
    from dbtest import open_guarded

    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute('DROP DATABASE IF EXISTS "%s"' % name)
    admin.execute('CREATE DATABASE "%s"' % name)
    admin.close()
    return dataclasses.replace(pg_env["settings"], pg_db=name)


def _drop_db(pg_env, name):
    from dbtest import open_guarded

    cleanup = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    try:
        cleanup.execute('DROP DATABASE IF EXISTS "%s"' % name)
    finally:
        cleanup.close()


def _copy_upto(target, upto):
    for name in sorted(os.listdir(MIGRATIONS)):
        if name.endswith(".sql") and name <= upto:
            shutil.copy(os.path.join(MIGRATIONS, name), target)


def test_018_refuses_when_duplicates_exist(pg_env):
    """存在重复非空哈希时，018 必须失败并整体回滚（不留下半截）。"""
    settings = _make_db(pg_env, "mig018_dup_test")
    tmpdir = tempfile.mkdtemp(prefix="mig018-")
    try:
        _copy_upto(tmpdir, "017_review_guard_fixes.sql")
        migrations.apply_all(settings, directory=tmpdir, verbose=False)

        from dbtest import open_guarded

        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            sid = conn.execute("""INSERT INTO sources (kind,title,year,page_count)
                                  VALUES ('book','重复哈希演练',2024,10) RETURNING id""").fetchone()[0]
            for version in (1, 2):
                conn.execute("""INSERT INTO documents
                    (source_id, version, is_current, kind, parser, file_sha256, page_count, status)
                    VALUES (%s, %s, false, 'pdf', 'manual', %s, 10, 'pending')""",
                    (sid, version, HASH_A))
            dup = conn.execute("""SELECT count(*) FROM (
                    SELECT file_sha256 FROM documents WHERE file_sha256 IS NOT NULL
                    GROUP BY file_sha256 HAVING count(*) > 1) d""").fetchone()[0]
            assert dup == 1, "预检 SQL 应能发现重复"

            only18 = tempfile.mkdtemp(prefix="only018-")
            shutil.copy(MIG_018, only18)
            with pytest.raises(migrations.MigrationError):
                migrations.apply_all(settings, directory=only18, verbose=False)
            shutil.rmtree(only18, ignore_errors=True)

            assert conn.execute("""SELECT count(*) FROM pg_constraint
                                   WHERE conname='documents_file_sha256_unique'""").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 16
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _drop_db(pg_env, "mig018_dup_test")


# ---------------------------------------------------------------- 回滚工件

def test_rollback_artifact_is_not_a_migration():
    migration_files = sorted(f for f in os.listdir(MIGRATIONS) if f.endswith(".sql"))
    assert "019_rollback_018.sql" not in migration_files
    assert os.path.exists(ROLLBACK)


def test_rollback_drops_constraint_and_audits(pg_env):
    """019 只适用于 020 之前的状态：在 001–018 的独立库上验证回滚工件。"""
    settings = _make_db(pg_env, "mig018_rb_test")
    tmpdir = tempfile.mkdtemp(prefix="mig018-rb-")
    try:
        _copy_upto(tmpdir, "018_documents_file_sha256_unique.sql")
        migrations.apply_all(settings, directory=tmpdir, verbose=False)

        from dbtest import open_guarded

        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            before_audit = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
            with open(ROLLBACK, encoding="utf-8") as fh:
                body = "\n".join(l for l in fh.read().splitlines()
                                 if not l.lstrip().startswith("--")).strip()
            conn.execute(body)

            assert conn.execute("""SELECT count(*) FROM pg_constraint
                                   WHERE conname='documents_file_sha256_unique'""").fetchone()[0] == 0
            q = lambda s: conn.execute(s).fetchone()[0]
            assert q("SELECT count(*) FROM pg_indexes WHERE schemaname='public'") == 109
            assert q("""SELECT count(*) FROM pg_constraint
                        WHERE connamespace='public'::regnamespace AND contype='u'""") == 26
            # 迁移历史不被删改
            assert q("SELECT count(*) FROM schema_migrations") == 17
            # 回滚动作留审计
            assert conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == before_audit + 1
            assert conn.execute("""SELECT action FROM audit_log ORDER BY id DESC LIMIT 1"""
                                ).fetchone()[0] == "rollback_018"
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _drop_db(pg_env, "mig018_rb_test")
