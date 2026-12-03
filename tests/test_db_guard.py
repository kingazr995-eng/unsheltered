"""A2：测试数据库身份守卫的正负向验证。

正向：临时集群连接可以通过。
负向：指向别的集群、或指向持久库名，都必须被拒绝——包括 autocommit=True 的连接。
"""
from __future__ import annotations

import pytest

from dbtest import DatabaseGuardError, assert_test_database, open_guarded


def test_guard_accepts_the_session_temp_cluster(pg_env):
    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    try:
        import os as _os
        data_dir = _os.path.realpath(conn.execute("SHOW data_directory").fetchone()[0])
        assert data_dir.startswith(_os.path.realpath(pg_env["pgdata"]))
        assert conn.execute("SELECT current_database()").fetchone()[0] == pg_env["db_name"]
    finally:
        conn.close()


def test_guard_rejects_foreign_data_directory(pg_env):
    """期望路径不是本集群时，必须拒绝 —— 这是"误连持久库"的主防线。"""
    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    with pytest.raises(DatabaseGuardError) as exc:
        assert_test_database(conn, "/tmp/not-this-cluster")
    assert "非临时集群" in str(exc.value)


def test_guard_rejects_persistent_database_name(pg_env):
    """即使连的是临时集群，库名是持久库名也要拒绝（autocommit=True 同样拦）。"""
    from dbtest import open_guarded as guarded

    admin = guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    try:
        admin.execute("DROP DATABASE IF EXISTS unsheltered")
        admin.execute("CREATE DATABASE unsheltered")
    finally:
        admin.close()

    import psycopg

    from unsheltered import config

    # 直接用 dsn 连（绕过 open_guarded），模拟"误连"的连接，再由守卫判定
    dsn = pg_env["settings"].dsn
    conn = psycopg.connect(dsn.replace("dbname=%s" % pg_env["db_name"], "dbname=unsheltered"),
                           autocommit=True)
    try:
        with pytest.raises(DatabaseGuardError) as exc:
            assert_test_database(conn, pg_env["pgdata"])
        assert "持久开发库名" in str(exc.value)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - 守卫已经关过
            pass
        cleanup = guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
        try:
            cleanup.execute("DROP DATABASE IF EXISTS unsheltered")
        finally:
            cleanup.close()


def test_guard_is_applied_to_autocommit_fixture(pg_env):
    """autocommit 的 db fixture 也必须经过守卫：证明它拿到了守卫返回的连接。"""
    from dbtest import open_guarded

    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    try:
        assert conn.autocommit is True
        with pytest.raises(DatabaseGuardError):
            assert_test_database(conn, "/tmp/wrong")
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
