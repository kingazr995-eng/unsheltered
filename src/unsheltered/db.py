"""数据库连接与事务封装。

原则 8「不允许模型直接执行任意 SQL」在这一层体现为：
- 只暴露参数化查询的函数，不提供「把字符串当 SQL 执行」的入口；
- AI 侧将来只能调用预先定义好的仓储函数。
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Optional, Sequence

try:
    import psycopg
    from psycopg import Connection
except ImportError:  # pragma: no cover - 缺依赖时给出可操作提示
    psycopg = None  # type: ignore
    Connection = Any  # type: ignore

from .config import Settings


class DatabaseUnavailable(RuntimeError):
    """连不上数据库。消息里不含密码。"""


def connect(settings: Settings, autocommit: bool = False) -> "Connection":
    if psycopg is None:
        raise DatabaseUnavailable("未安装 psycopg，请先 pip install -r requirements.txt")
    try:
        return psycopg.connect(settings.dsn, autocommit=autocommit)
    except Exception as exc:  # noqa: BLE001 - 统一转成带上下文的错误
        raise DatabaseUnavailable(
            "连接数据库失败：%s:%s/%s（%s）"
            % (settings.pg_host, settings.pg_port, settings.pg_db, type(exc).__name__)
        ) from None


@contextmanager
def transaction(conn: "Connection", actor: str = "system") -> Iterator["Connection"]:
    """一个事务 + 一个执行者身份。

    actor 会写进 audit_log：AI 做的事和人做的事必须能分开追溯。
    """
    with conn.transaction():
        # set_config 的第三个参数 true 表示只在当前事务内有效
        conn.execute("SELECT set_config('unsheltered.actor', %s, true)", (actor,))
        yield conn


def fetch_all(conn: "Connection", sql: str, params: Sequence[Any] = ()) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_one(conn: "Connection", sql: str, params: Sequence[Any] = ()) -> Optional[tuple]:
    rows = fetch_all(conn, sql, params)
    return rows[0] if rows else None


def execute(conn: "Connection", sql: str, params: Sequence[Any] = ()) -> int:
    """只接受带参数的 SQL。拒绝明显拼接的调用（防误用，不是防注入的充分条件）。"""
    if params == () and "%s" in sql:
        raise ValueError("SQL 含占位符但未提供参数：请使用参数化查询")
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount
