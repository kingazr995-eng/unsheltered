"""G2-A 迁移验收：023→020 正向、020→023 回滚（兼容/不兼容）。"""
from __future__ import annotations

import dataclasses
import os

import pytest

from unsheltered import migrations

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROLLBACK_020 = os.path.join(ROOT, "maintenance", "rollback", "020_rollback_source_structure.sql")
ROLLBACK_023 = os.path.join(ROOT, "maintenance", "rollback", "023_rollback_task_model.sql")


def _admin(pg_env):
    from dbtest import open_guarded
    return open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)


def _make_db(pg_env, name):
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "%s"' % name)
    admin.execute('CREATE DATABASE "%s"' % name)
    admin.close()
    return dataclasses.replace(pg_env["settings"], pg_db=name)


def _drop_db(pg_env, name):
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "%s"' % name)
    admin.close()


def _conn(settings, pgdata):
    from dbtest import open_guarded
    return open_guarded(settings, pgdata, autocommit=True)


def _body(path):
    with open(path, encoding="utf-8") as fh:
        return "\n".join(l for l in fh.read().splitlines()
                         if not l.lstrip().startswith("--")).strip()


def _q(conn, sql, params=()):
    return conn.execute(sql, params).fetchone()[0]


def test_forward_023_then_020(pg_env):
    settings = _make_db(pg_env, "g2a_mig_fwd")
    try:
        applied = migrations.apply_all(settings, verbose=False)
        assert applied.index("023_task_model.sql") < applied.index("020_source_structure.sql")
        conn = _conn(settings, pg_env["pgdata"])
        try:
            assert _q(conn, "SELECT to_regclass('public.task_runs')") is not None
            assert _q(conn, "SELECT to_regclass('public.parsing_runs')") is not None
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_source_file_hash_fkey'""") == 1
            assert _q(conn, """SELECT count(*) FROM pg_indexes
                               WHERE indexname='documents_one_current_per_file_idx'""") == 1
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_version_unique'""") == 0
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_file_sha256_unique'""") == 0
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_version_per_file_unique'""") == 1
        finally:
            conn.close()
    finally:
        _drop_db(pg_env, "g2a_mig_fwd")


def test_rollback_020_then_023_compatible(pg_env):
    settings = _make_db(pg_env, "g2a_mig_rb")
    try:
        migrations.apply_all(settings, verbose=False)
        conn = _conn(settings, pg_env["pgdata"])
        try:
            conn.execute(_body(ROLLBACK_020))
            assert _q(conn, "SELECT to_regclass('public.parsing_runs')") is None
            assert _q(conn, "SELECT to_regclass('public.source_files')") is None
            assert _q(conn, "SELECT to_regclass('public.review_items')") is None
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_file_sha256_unique'""") == 1
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_version_unique'""") == 1
            assert _q(conn, """SELECT count(*) FROM pg_indexes
                               WHERE indexname='documents_one_current_idx'""") == 1
            assert _q(conn, """SELECT count(*) FROM information_schema.columns
                               WHERE table_name='documents' AND column_name='source_file_id'""") == 0

            conn.execute(_body(ROLLBACK_023))
            assert _q(conn, "SELECT to_regclass('public.task_runs')") is None
            assert _q(conn, "SELECT to_regclass('public.task_profiles')") is None
        finally:
            conn.close()
    finally:
        _drop_db(pg_env, "g2a_mig_rb")


def test_rollback_020_incompatible_aborts_without_partial_state(pg_env):
    settings = _make_db(pg_env, "g2a_mig_rb_bad")
    try:
        migrations.apply_all(settings, verbose=False)
        conn = _conn(settings, pg_env["pgdata"])
        try:
            sid = conn.execute("""INSERT INTO sources (kind,title,year,page_count)
                                  VALUES ('book','回滚不兼容测试',2024,10) RETURNING id""").fetchone()[0]
            sha = "a" * 64
            sf = conn.execute("""INSERT INTO source_files
                (source_id,sha256,size_bytes,mime,storage_path)
                VALUES (%s,%s,100,'application/pdf',%s) RETURNING id""",
                (sid, sha, "blobs/" + sha)).fetchone()[0]
            for version in (1, 2):
                conn.execute("""INSERT INTO documents
                    (source_id,source_file_id,file_sha256,version,is_current,
                     kind,parser,page_count,status)
                    VALUES (%s,%s,%s,%s,false,'pdf','manual',10,'parsed')""",
                    (sid, sf, sha, version))
            with pytest.raises(Exception) as exc:
                conn.execute(_body(ROLLBACK_020))
            assert "020 回滚中止" in str(exc.value)
            conn.execute("ROLLBACK")  # 结束被中止的显式事务，再检查状态
            # 无部分回滚：020 的结构仍在
            assert _q(conn, "SELECT to_regclass('public.parsing_runs')") is not None
            assert _q(conn, """SELECT count(*) FROM pg_constraint
                               WHERE conname='documents_source_file_hash_fkey'""") == 1
            assert _q(conn, """SELECT count(*) FROM information_schema.columns
                               WHERE table_name='documents' AND column_name='source_file_id'""") == 1
        finally:
            conn.close()
    finally:
        _drop_db(pg_env, "g2a_mig_rb_bad")
