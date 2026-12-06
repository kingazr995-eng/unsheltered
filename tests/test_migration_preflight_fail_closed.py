"""Fail-closed preflight tests: errors may never look like PASS."""
from __future__ import annotations

import psycopg

from unsheltered.services import migration_preflight as mp


class R:
    def __init__(self, value): self.value = value
    def fetchone(self): return (self.value,)


class FakeConn:
    def __init__(self, *, version="026_evidence_management.sql", tables=None,
                 fail_on=None, value=0, bad_type=False):
        self.version = version
        self.tables = set(tables or [])
        self.fail_on = fail_on
        self.value = value
        self.bad_type = bad_type

    def execute(self, sql, params=None):
        s = sql.lower()
        if "schema_migrations" in s and "order by applied_at" in s:
            return R(self.version)
        if "to_regclass" in s:
            name = (params or ("",))[0].split(".", 1)[-1]
            # The fake supplies core tables implicitly when any required table
            # set is configured; tests can still request an absent table.
            return R(name if (name in self.tables or self.tables) else None)
        if self.fail_on and self.fail_on in s:
            raise psycopg.errors.UndefinedTable("synthetic")
        if "count(*)" in s:
            return R("bad" if self.bad_type else self.value)
        raise AssertionError("unexpected query: %s" % sql)


def test_full_migrated_database_is_safe(conn):
    result = mp.preflight(conn)
    assert result["safe_to_migrate"] is True
    assert result["status"] == "ok"
    assert len(result["checks"]) == len(mp._CHECKS)


def test_closed_connection_is_error(conn):
    c = psycopg.connect(conn.info.dsn, options="-c default_transaction_read_only=on")
    c.close()
    result = mp.preflight(c)
    assert result["status"] == "error"
    assert result["safe_to_migrate"] is False


def test_missing_schema_migrations_table_is_error(pg_env):
    from dbtest import open_guarded
    import psycopg
    db = "preflight_empty_%s" % __import__("uuid").uuid4().hex[:8]
    with open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True) as admin:
        admin.execute('CREATE DATABASE "%s"' % db)
    try:
        import dataclasses
        c = psycopg.connect(dataclasses.replace(pg_env["settings"], pg_db=db).dsn,
                            options="-c default_transaction_read_only=on")
        result = mp.preflight(c)
        c.close()
        assert result["status"] == "error" and result["safe_to_migrate"] is False
    finally:
        with open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True) as admin:
            admin.execute('DROP DATABASE IF EXISTS "%s"' % db)


def test_pre_028_checks_are_explicit_not_applicable_without_tables():
    class C(FakeConn):
        def execute(self, sql, params=None):
            s = sql.lower()
            if "to_regclass" in s:
                name = (params or ("",))[0].split(".", 1)[-1]
                return R(name if name in ("evidence_spans", "knowledge_evidence") else None)
            return super().execute(sql, params)
    result = mp.preflight(C())
    assert result["safe_to_migrate"] is True
    assert result["checks"]["rejected_evidence_supporting_finding"]["status"] == mp.NOT_APPLICABLE
    assert result["checks"]["duplicate_finding_successors"]["status"] == mp.NOT_APPLICABLE


def test_missing_table_after_028_is_error_not_applicable():
    class C(FakeConn):
        def execute(self, sql, params=None):
            if "to_regclass" in sql.lower():
                return R(None)
            return super().execute(sql, params)
    result = mp.preflight(C(version="028_findings_retrieval.sql"))
    assert result["safe_to_migrate"] is False
    assert result["status"] == "error"
    assert result["checks"]["rejected_evidence_supporting_finding"]["status"] == mp.ERROR


def test_query_exception_is_error():
    class C(FakeConn):
        def execute(self, sql, params=None):
            if "knowledge_units" in sql.lower():
                raise psycopg.errors.UndefinedTable("synthetic")
            return super().execute(sql, params)
    result = mp.preflight(C())
    assert result["safe_to_migrate"] is False
    assert result["status"] == "error"


def test_bad_result_type_is_error():
    result = mp.preflight(FakeConn(bad_type=True))
    assert result["safe_to_migrate"] is False
    assert result["status"] == "error"


def test_nonzero_blocker_is_blocked():
    result = mp.preflight(FakeConn(value=1, tables={"evidence_spans", "knowledge_evidence"}))
    assert result["safe_to_migrate"] is False
    assert result["status"] == "blocked"
    assert result["blockers"]


def test_one_failed_check_among_many_fails_closed():
    class C(FakeConn):
        def execute(self, sql, params=None):
            if "quote_sha256" in sql.lower():
                raise psycopg.OperationalError("connection lost")
            return super().execute(sql, params)
    result = mp.preflight(C())
    assert result["safe_to_migrate"] is False
    assert result["status"] == "error"


def test_duplicate_evidence_successors_blocks():
    class C(FakeConn):
        def execute(self, sql, params=None):
            if "supersedes_evidence_id" in sql.lower() and "knowledge_evidence" in sql.lower():
                return R(1)
            return super().execute(sql, params)
    result = mp.preflight(C(tables={"knowledge_evidence", "evidence_spans"}))
    assert result["safe_to_migrate"] is False
    assert result["checks"]["duplicate_evidence_successors"]["status"] == mp.BLOCKED
