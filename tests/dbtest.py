"""测试数据库身份保护（测试基础设施）。

为什么需要：
2026-12-03 的探针数据事故证明，"以为连的是临时库"不能靠约定。
任何测试连接在交给用例之前，必须先自证：我连的是本次会话的临时集群，
而且不是持久开发库。

保护是**连接级**的，不依赖 fixture 是否 autocommit ——
自动提交的连接同样要过这一关，否则一条 UPDATE 就落进持久库了。
"""
from __future__ import annotations

import os

import psycopg

# 持久开发库名：出现在任一测试连接上即视为事故
FORBIDDEN_DB_NAMES = {"unsheltered"}


class DatabaseGuardError(RuntimeError):
    """测试连接指向了非临时库 / 持久库。"""


def assert_test_database(connection: psycopg.Connection,
                         expected_pgdata: str,
                         allow_forbidden_check: bool = True) -> None:
    """校验连接身份。不通过时关闭连接并抛错。"""
    try:
        data_dir = connection.execute("SHOW data_directory").fetchone()[0]
        real = os.path.realpath(data_dir)
        expected = os.path.realpath(expected_pgdata)
        if real != expected and not real.startswith(expected + os.sep):
            raise DatabaseGuardError(
                "测试连接指向了非临时集群：data_directory=%s，期望位于 %s"
                % (real, expected)
            )

        database = connection.execute("SELECT current_database()").fetchone()[0]
        if allow_forbidden_check and database.strip().lower() in FORBIDDEN_DB_NAMES:
            raise DatabaseGuardError(
                "测试连接指向了持久开发库名 %r：测试禁止连接持久库" % database
            )
    except DatabaseGuardError:
        connection.close()
        raise
    except Exception as exc:  # noqa: BLE001
        connection.close()
        raise DatabaseGuardError("无法确认测试库身份：%s" % type(exc).__name__) from None


def open_guarded(settings, expected_pgdata: str, autocommit: bool) -> psycopg.Connection:
    """建立并校验测试连接。任何测试连接都应通过这里。

    注意：守卫的两条校验查询必须在 autocommit 下执行，否则它们会开启隐式事务，
    让调用方的 `conn.transaction()` 退化成 SAVEPOINT（审计里踩过的坑）。
    校验完成后再把连接切回调用方要求的模式。
    """
    connection = psycopg.connect(settings.dsn, autocommit=True)
    try:
        assert_test_database(connection, expected_pgdata)
        if not autocommit:
            connection.autocommit = False      # 此时没有打开的事务，可以安全切换
    except Exception:
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass
        raise
    return connection
