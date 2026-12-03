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


def make_doc(conn, source_id, version, sha=None):
    return conn.execute("""INSERT INTO documents
        (source_id, version, is_current, kind, parser, file_sha256, page_count, status)
        VALUES (%s, %s, false, 'pdf', 'manual', %s, 100, 'pending') RETURNING id""",
        (source_id, version, sha)).fetchone()[0]


# ---------------------------------------------------------------- 结构与语义

def test_018_recorded_and_constraint_present(conn):
    row = conn.execute("""SELECT version FROM schema_migrations
                          WHERE version = '018_documents_file_sha256_unique.sql'""").fetchone()
    assert row is not None
    assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 17

    con = conn.execute("""SELECT pg_get_constraintdef(oid) FROM pg_constraint
                          WHERE conname='documents_file_sha256_unique'
                            AND conrelid='documents'::regclass""").fetchone()
    assert con is not None and "UNIQUE (file_sha256)" in con[0]


def test_structure_counts_after_018(conn):
    q = lambda s: conn.execute(s).fetchone()[0]
    assert q("""SELECT count(*) FROM information_schema.tables
                WHERE table_schema='public' AND table_type='BASE TABLE'""") == 36
    assert q("SELECT count(*) FROM pg_indexes WHERE schemaname='public'") == 110
    assert q("""SELECT count(*) FROM pg_constraint
                WHERE connamespace='public'::regnamespace AND contype='u'""") == 27
    # 口径提醒：UNIQUE 约束与它自动创建的唯一索引是同一个对象在两处视图里的计数


def test_multiple_null_hashes_allowed(conn):
    sid = make_source(conn)
    make_doc(conn, sid, 1, None)
    make_doc(conn, sid, 2, None)   # NULL 互不相同
    assert conn.execute("SELECT count(*) FROM documents WHERE file_sha256 IS NULL").fetchone()[0] == 2


def test_duplicate_non_null_hash_rejected(conn):
    sid = make_source(conn)
    make_doc(conn, sid, 1, HASH_A)
    fails(conn, """INSERT INTO documents (source_id, version, is_current, kind, parser,
                   file_sha256, page_count, status)
                   VALUES (%s, 2, false, 'pdf', 'manual', %s, 100, 'pending')""",
          (sid, HASH_A), "documents_file_sha256_unique")


def test_non_null_hash_unique_across_sources(conn):
    sid1 = make_source(conn, "来源一")
    sid2 = make_source(conn, "来源二")
    make_doc(conn, sid1, 1, HASH_B)
    fails(conn, """INSERT INTO documents (source_id, version, is_current, kind, parser,
                   file_sha256, page_count, status)
                   VALUES (%s, 1, false, 'pdf', 'manual', %s, 100, 'pending')""",
          (sid2, HASH_B), "documents_file_sha256_unique")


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
    settings = _make_db(pg_env, "mig018_rb_test")
    try:
        migrations.apply_all(settings, verbose=False)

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
        _drop_db(pg_env, "mig018_rb_test")
