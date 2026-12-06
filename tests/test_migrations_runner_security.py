"""Advisory-lock, history, search_path and fault-injection tests for the runner."""
from __future__ import annotations

import dataclasses
import os
import shutil
import uuid

import pytest

from unsheltered import migrations


def _new_db(pg_env, prefix):
    from dbtest import open_guarded
    name = "%s_%s" % (prefix, uuid.uuid4().hex[:8])
    with open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True) as c:
        c.execute('CREATE DATABASE "%s"' % name)
    return name


def _drop_db(pg_env, name):
    from dbtest import open_guarded
    with open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True) as c:
        c.execute('DROP DATABASE IF EXISTS "%s"' % name)


def test_advisory_lock_blocks_second_runner(pg_env):
    from unsheltered.db import connect
    conn = connect(pg_env["settings"], autocommit=True)
    key = migrations._migration_lock_key()
    assert conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0] is True
    try:
        with pytest.raises(migrations.MigrationError, match="另一个 Migration Runner"):
            migrations.apply_all(pg_env["settings"], verbose=False)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
        conn.close()


def test_history_incomplete_is_fail_closed(pg_env, tmp_path):
    copy = tmp_path / "migrations"
    shutil.copytree(migrations.MIGRATIONS_DIR, copy)
    # This DB is fully migrated; remove one ledgered file from the source dir.
    os.remove(copy / "003_core_tables.sql")
    order = copy / "APPLY_ORDER"
    order.write_text("\n".join(line for line in order.read_text().splitlines()
                                if line.strip() != "003_core_tables.sql") + "\n")
    with pytest.raises(migrations.MigrationError, match="Migration History Incomplete"):
        migrations.apply_all(pg_env["settings"], directory=str(copy), verbose=False)


def test_search_path_does_not_leak_between_migrations(pg_env):
    from unsheltered.db import connect
    db = _new_db(pg_env, "runner_sp")
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    tmp = "/tmp/runner_sp_%s" % uuid.uuid4().hex[:8]
    os.makedirs(tmp)
    try:
        with open(os.path.join(tmp, "001_a.sql"), "w", encoding="utf-8") as fh:
            fh.write("BEGIN;\nCREATE SCHEMA s9;\nSET search_path TO s9;\n"
                     "CREATE TABLE first_table (id int);\nCOMMIT;\n")
        with open(os.path.join(tmp, "002_b.sql"), "w", encoding="utf-8") as fh:
            fh.write("BEGIN;\nCREATE TABLE second_table (id int);\nCOMMIT;\n")
        applied = migrations.apply_all(settings, directory=tmp, verbose=False)
        assert len(applied) == 2
        c = connect(settings, autocommit=True)
        try:
            assert c.execute("SELECT to_regclass('public.second_table')").fetchone()[0] is not None
            assert c.execute("SELECT to_regclass('s9.second_table')").fetchone()[0] is None
            assert c.execute("SELECT count(*) FROM public.schema_migrations").fetchone()[0] == 2
        finally:
            c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _drop_db(pg_env, db)


def test_failed_migration_rolls_back_ddl_and_ledger_then_retries(pg_env):
    from unsheltered.db import connect
    db = _new_db(pg_env, "runner_tx")
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    tmp = "/tmp/runner_tx_%s" % uuid.uuid4().hex[:8]
    os.makedirs(tmp)
    try:
        with open(os.path.join(tmp, "001_ok.sql"), "w", encoding="utf-8") as fh:
            fh.write("BEGIN;\nCREATE TABLE stable_table (id int);\nCOMMIT;\n")
        with open(os.path.join(tmp, "002_fail.sql"), "w", encoding="utf-8") as fh:
            fh.write("BEGIN;\nCREATE TABLE should_rollback (id int);\nSELECT 1/0;\nCOMMIT;\n")
        with pytest.raises(migrations.MigrationError):
            migrations.apply_all(settings, directory=tmp, verbose=False)
        c = connect(settings, autocommit=True)
        try:
            assert c.execute("SELECT to_regclass('public.stable_table')").fetchone()[0] is not None
            assert c.execute("SELECT to_regclass('public.should_rollback')").fetchone()[0] is None
            assert c.execute("SELECT version FROM public.schema_migrations ORDER BY 1").fetchall() == [("001_ok.sql",)]
        finally:
            c.close()
        with open(os.path.join(tmp, "002_fail.sql"), "w", encoding="utf-8") as fh:
            fh.write("BEGIN;\nCREATE TABLE recovered_table (id int);\nCOMMIT;\n")
        assert migrations.apply_all(settings, directory=tmp, verbose=False) == ["002_fail.sql"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _drop_db(pg_env, db)
