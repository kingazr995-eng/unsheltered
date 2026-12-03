"""迁移 016（回滚 015）的往返验证。

016 是**回滚迁移**，放在 migrations/ 但默认 no-op（避免正常 migrate 把 015 结构删掉）。
只有设置 GUC `unsheltered.rollback_015=on` 时才真正执行。

验收口径（按 P0 任务 1）：
    001—015 → 016（opt-in）→ 结构回到 31 表 / 87 索引 / 37 触发器，
    schema_migrations 16 条且 checksum 链完整。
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
MIGRATION_016 = os.path.join(MIGRATIONS, "016_rollback_015.sql")


def _copy_migrations(target, upto: str):
    for name in sorted(os.listdir(MIGRATIONS)):
        if name.endswith(".sql") and name <= upto:
            shutil.copy(os.path.join(MIGRATIONS, name), target)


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


def _structure(conn):
    return {
        "tables": conn.execute("""SELECT count(*) FROM information_schema.tables
            WHERE table_schema='public' AND table_type='BASE TABLE'""").fetchone()[0],
        "indexes": conn.execute("SELECT count(*) FROM pg_indexes WHERE schemaname='public'").fetchone()[0],
        "triggers": conn.execute("""SELECT count(*) FROM pg_trigger t
            JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND NOT t.tgisinternal""").fetchone()[0],
    }


def test_016_artifact_exists_in_migrations():
    assert os.path.exists(MIGRATION_016), "016 工件不存在：%s" % MIGRATION_016
    assert not os.path.isdir(os.path.join(ROOT, "rollbacks")), "回滚工件已归位到 migrations/"


def test_roundtrip_015_then_016_restores_014_structure(pg_env, monkeypatch):
    from dbtest import open_guarded

    settings = _make_db(pg_env, "rollback_test")
    tmpdir = tempfile.mkdtemp(prefix="mig-016-")
    try:
        _copy_migrations(tmpdir, "016_rollback_015.sql")

        # 关键：用 PGOPTIONS 把 GUC 传进迁移执行器新建的连接
        monkeypatch.setenv("PGOPTIONS", "-c unsheltered.rollback_015=on")
        applied = migrations.apply_all(settings, directory=tmpdir, verbose=False)
        assert applied[-1] == "016_rollback_015.sql"
        assert len(applied) == 16

        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            # 结构回到 014
            assert _structure(conn) == {"tables": 31, "indexes": 87, "triggers": 37}
            for table in ("documents", "chunks", "extraction_runs",
                          "extraction_run_calls", "knowledge_evidence"):
                assert conn.execute("SELECT to_regclass('public.%s')" % table).fetchone()[0] is None
            assert conn.execute("""SELECT count(*) FROM information_schema.columns
                                   WHERE table_name='sources' AND column_name='status'""").fetchone()[0] == 0
            # 新函数与旧触发器
            assert conn.execute("""SELECT count(*) FROM pg_proc WHERE proname IN
                ('guard_knowledge_review','extraction_run_finalize_only','forbid_truncate')""").fetchone()[0] == 0
            assert conn.execute("""SELECT count(*) FROM pg_trigger
                                   WHERE tgname='knowledge_units_ai_approval_guard'""").fetchone()[0] == 1

            # schema_migrations 16 条，checksum 链完整
            rows = conn.execute(
                "SELECT version, checksum FROM schema_migrations ORDER BY version").fetchall()
            assert len(rows) == 16, len(rows)
            for version, checksum in rows:
                with open(os.path.join(MIGRATIONS, version), "rb") as fh:
                    assert hashlib.sha256(fh.read()).hexdigest() == checksum, version
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _drop_db(pg_env, "rollback_test")


def test_016_is_noop_without_opt_in(pg_env):
    """默认（无 GUC）：016 只被记录，不执行回滚；017 仍能正常应用。"""
    from dbtest import open_guarded

    settings = _make_db(pg_env, "noop_test")
    try:
        applied = migrations.apply_all(settings, verbose=False)
        assert "016_rollback_015.sql" in applied
        assert "017_review_guard_fixes.sql" in applied
        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            assert conn.execute("SELECT to_regclass('public.documents')").fetchone()[0] is not None
            assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 17
        finally:
            conn.close()
    finally:
        _drop_db(pg_env, "noop_test")


def test_016_refuses_when_business_data_exists(pg_env):
    """前置条件：015 已产生业务数据时，opt-in 回滚必须中止且不改结构。"""
    import psycopg

    from dbtest import open_guarded

    settings = _make_db(pg_env, "guard_test")
    try:
        # 先按正常链路应用（016 no-op），再塞一条业务数据
        migrations.apply_all(settings, verbose=False)
        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            sid = conn.execute("""INSERT INTO sources (kind,title,year,page_count)
                                  VALUES ('book','回滚前置校验',2000,10) RETURNING id""").fetchone()[0]
            conn.execute("""INSERT INTO documents (source_id,version,kind,parser,page_count,status)
                            VALUES (%s,1,'pdf','docling',10,'parsed')""", (sid,))

            conn.execute("SET unsheltered.rollback_015 = 'on'")
            with open(MIGRATION_016, encoding="utf-8") as fh:
                lines = [ln for ln in fh.read().splitlines()
                         if not ln.lstrip().startswith("--")]
            body = "\n".join(lines).strip()
            with pytest.raises(psycopg.Error) as exc:
                conn.execute(body)
            assert "禁止回滚" in str(exc.value)
            # 结构未被破坏
            assert conn.execute("SELECT to_regclass('public.documents')").fetchone()[0] is not None
        finally:
            conn.close()
    finally:
        _drop_db(pg_env, "guard_test")
