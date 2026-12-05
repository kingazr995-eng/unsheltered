"""迁移执行器。

要求（开发原则 3）：所有数据库操作必须有迁移文件。
这里是唯一的建表入口 —— 应用代码里不允许出现 DDL。

行为：
1. 迁移文件按文件名排序执行；
2. 已执行的记录在 schema_migrations 表里，含 SHA-256；
3. 已执行的迁移若内容变化 → 直接报错，不静默重跑（防止「本地改过但别人没改」）；
4. 每个迁移在单独事务里执行，失败即回滚，不留半截状态。
"""
from __future__ import annotations

import hashlib
import os
import time
from typing import List, Optional

from .db import connect
from .config import Settings

MIGRATIONS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "migrations"
)

BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     text PRIMARY KEY,
    checksum    text NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now(),
    duration_ms integer NOT NULL
)
"""


class MigrationError(RuntimeError):
    pass


def _discover(directory: str) -> List[str]:
    """发现迁移文件。

    默认按文件名排序；若目录内有 `APPLY_ORDER`，则严格按该清单顺序执行。
    `APPLY_ORDER` 用于表达"后编号先执行"的依赖（例如 023 必须先于 020），
    同时校验清单与目录一致，避免漏文件或多文件。
    """
    if not os.path.isdir(directory):
        raise MigrationError("迁移目录不存在：%s" % directory)
    files = [f for f in os.listdir(directory) if f.endswith(".sql")]
    files.sort()
    if not files:
        raise MigrationError("迁移目录里没有 .sql 文件：%s" % directory)

    order_path = os.path.join(directory, "APPLY_ORDER")
    if not os.path.exists(order_path):
        return files

    with open(order_path, encoding="utf-8") as fh:
        ordered = [line.strip() for line in fh
                   if line.strip() and not line.strip().startswith("#")]
    if len(set(ordered)) != len(ordered):
        raise MigrationError("APPLY_ORDER 含重复条目")
    missing = [f for f in ordered if f not in files]
    extra = [f for f in files if f not in ordered]
    if missing or extra:
        raise MigrationError(
            "APPLY_ORDER 与迁移目录不一致：缺失=%s 未列出=%s" % (missing, extra)
        )
    return ordered


def _checksum(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _strip_transaction_wrappers(sql: str) -> str:
    """Run every migration and its ledger insert in the same outer transaction.

    Migration files may contain a top-level BEGIN/COMMIT for standalone use.
    Those statements must not commit the runner's transaction before the
    schema_migrations row is written.
    """
    lines = []
    for line in sql.splitlines():
        if line.strip().upper() in ("BEGIN;", "COMMIT;"):
            continue
        lines.append(line)
    return "\n".join(lines)


def apply_all(settings: Settings, directory: Optional[str] = None, verbose: bool = True) -> List[str]:
    """执行所有未应用的迁移，返回本次实际执行的版本列表。"""
    directory = directory or MIGRATIONS_DIR
    files = _discover(directory)

    # autocommit=True + 显式 conn.transaction()：
    # 每个迁移是独立的 BEGIN/COMMIT。若用 autocommit=False，外面先跑一条 SELECT
    # 就会开启隐式事务，后面的 transaction() 退化成 SAVEPOINT，close() 时全部回滚。
    conn = connect(settings, autocommit=True)
    applied_now = []
    try:
        with conn.transaction():
            conn.execute(BOOTSTRAP)

        known = {row[0]: row[1] for row in conn.execute(
            "SELECT version, checksum FROM schema_migrations"
        ).fetchall()}

        for name in files:
            path = os.path.join(directory, name)
            checksum = _checksum(path)
            if name in known:
                if known[name] != checksum:
                    raise MigrationError(
                        "迁移 %s 已执行过，但文件内容变了（checksum 不一致）。"
                        "不要修改已发布的迁移：新增一个迁移文件。" % name
                    )
                if verbose:
                    print("  跳过 %s（已应用）" % name)
                continue

            started = time.time()
            with open(path, encoding="utf-8") as fh:
                sql = fh.read()
            try:
                with conn.transaction():
                    conn.execute(_strip_transaction_wrappers(sql))
                    ms = int((time.time() - started) * 1000)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, checksum, duration_ms) VALUES (%s, %s, %s)",
                        (name, checksum, ms),
                    )
            except Exception as exc:  # noqa: BLE001
                raise MigrationError("迁移 %s 执行失败：%s: %s" % (name, type(exc).__name__, exc)) from None

            applied_now.append(name)
            if verbose:
                print("  应用 %s（%d ms）" % (name, int((time.time() - started) * 1000)))
    finally:
        conn.close()

    return applied_now


def status(settings: Settings, directory: Optional[str] = None) -> List[tuple]:
    """返回 [(version, applied_at)]，未执行的 applied_at 为 None。"""
    directory = directory or MIGRATIONS_DIR
    files = _discover(directory)
    conn = connect(settings, autocommit=True)
    try:
        with conn.transaction():
            conn.execute(BOOTSTRAP)
        known = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    finally:
        conn.close()
    return [(f, f in known) for f in files]
