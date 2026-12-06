"""SQL-aware migration wrapper normalization tests (no DB writes)."""
from __future__ import annotations

import glob
import os

import pytest

from unsheltered import migrations


def strip(sql):
    return migrations._strip_transaction_wrappers(sql)


@pytest.mark.parametrize("sql", [
    "BEGIN;\nCREATE TABLE x(a int);\nCOMMIT;",
    "begin;\ncreate table x(a int);\ncommit;",
    "BeGiN;\nCREATE TABLE x(a int);\nCoMmIt;",
    "  BEGIN ;\nCREATE TABLE x(a int);\n  COMMIT ;  ",
    "BEGIN;\r\nCREATE TABLE x(a int);\r\nCOMMIT;\r\n",
])
def test_plain_and_case_wrappers_are_removed(sql):
    out = strip(sql)
    assert "create table x" in out.lower()
    assert not out.lstrip().lower().startswith("begin")


@pytest.mark.parametrize("wrapper", [
    "BEGIN TRANSACTION;\nBODY\nCOMMIT TRANSACTION;",
    "START TRANSACTION;\nBODY\nEND;",
    "BEGIN;\nBODY\nEND TRANSACTION;",
    "BEGIN;\nBODY\nCOMMIT WORK;",
    "BEGIN;\nBODY\nCOMMIT AND CHAIN;",
])
def test_transaction_alias_wrappers_are_removed(wrapper):
    out = strip(wrapper.replace("BODY", "CREATE TABLE x(a int);"))
    assert "CREATE TABLE x" in out


def test_trailing_comments_and_same_line_wrappers():
    out = strip("BEGIN; -- start\nCREATE TABLE x(a int);\nCOMMIT; -- end")
    assert "CREATE TABLE x" in out
    assert "-- start" in out and "-- end" in out
    out = strip("BEGIN; CREATE TABLE x(a int); COMMIT;")
    assert "CREATE TABLE x" in out


@pytest.mark.parametrize("sql", [
    "BEGIN;\nCREATE TABLE x(a int);\nCOMMIT;\nCOMMIT;",
    "BEGIN;\nBEGIN;\nCREATE TABLE x(a int);\nCOMMIT;\nCOMMIT;",
    "BEGIN;\nCREATE TABLE x(a int);\nROLLBACK;",
    "BEGIN;\nCREATE INDEX CONCURRENTLY i ON t(a);\nCOMMIT;",
])
def test_unsafe_or_nested_transactions_are_rejected(sql):
    with pytest.raises(migrations.MigrationError):
        strip(sql)


def test_strings_comments_and_dollar_bodies_are_preserved():
    sql = ("BEGIN;\n"
           "INSERT INTO t VALUES ('COMMIT;');\n"
           'CREATE TABLE "COMMIT" (id int);\n'
           "-- COMMIT;\n"
           "/* COMMIT; */\n"
           "DO $tag$ BEGIN COMMIT; END $tag$;\n"
           "CREATE FUNCTION f() RETURNS void AS $$ BEGIN COMMIT; END; $$ LANGUAGE plpgsql;\n"
           "CREATE PROCEDURE p() LANGUAGE plpgsql AS $$ BEGIN COMMIT; END; $$;\n"
           "COMMIT;")
    out = strip(sql)
    assert "'COMMIT;'" in out
    assert '"COMMIT"' in out
    assert "-- COMMIT;" in out
    assert "/* COMMIT; */" in out
    assert "$tag$ BEGIN COMMIT; END $tag$" in out
    assert "CREATE FUNCTION f()" in out
    assert "CREATE PROCEDURE p()" in out


def test_no_wrapper_is_unchanged():
    sql = "CREATE TABLE x(a int);"
    assert strip(sql) == sql


def test_all_repo_migrations_are_safely_parseable():
    for path in sorted(glob.glob(os.path.join(migrations.MIGRATIONS_DIR, "*.sql"))):
        with open(path, encoding="utf-8") as fh:
            strip(fh.read())


@pytest.mark.parametrize("sql", [
    "BEGIN;\nCREATE TABLE x(a int);\nCOMMIT AND NO CHAIN;",
    "BEGIN;\nCREATE TABLE x(a int);\nEND AND CHAIN;",
    "BEGIN ISOLATION LEVEL SERIALIZABLE;\nCREATE TABLE x(a int);\nCOMMIT;",
    "START TRANSACTION READ ONLY;\nCREATE TABLE x(a int);\nCOMMIT;",
    "CREATE TABLE t (a$$b int);\nBEGIN;\nCREATE TABLE x(a int);\nCOMMIT;",
])
def test_unrecognized_transaction_control_fails_closed(sql):
    with pytest.raises(migrations.MigrationError):
        strip(sql)


def test_comment_before_wrapper_is_preserved():
    out = strip("-- header\nBEGIN;\nCREATE TABLE x(a int);\n-- before commit\nCOMMIT;")
    assert "-- header" in out
    assert "-- before commit" in out
    assert "CREATE TABLE x" in out


def test_unsafe_words_inside_strings_are_not_rejected():
    out = strip("BEGIN;\nSELECT 'VACUUM';\nSELECT 'CREATE INDEX CONCURRENTLY';\nCOMMIT;")
    assert "SELECT 'VACUUM'" in out
    assert "SELECT 'CREATE INDEX CONCURRENTLY'" in out


def test_non_ascii_dollar_tag_body_is_preserved():
    out = strip("BEGIN;\nDO $函数$ BEGIN COMMIT; END $函数$;\nCOMMIT;")
    assert "$函数$ BEGIN COMMIT; END $函数$" in out
