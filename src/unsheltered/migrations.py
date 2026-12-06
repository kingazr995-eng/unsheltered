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
CREATE TABLE IF NOT EXISTS public.schema_migrations (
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
        label = "Migration History Incomplete / APPLY_ORDER 与迁移目录不一致" if missing else "APPLY_ORDER 与迁移目录不一致"
        raise MigrationError(
            "%s：缺失=%s 未列出=%s" % (label, missing, extra)
        )
    return ordered


def _checksum(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class MigrationSyntaxError(MigrationError):
    """A migration cannot be safely normalized by the runner."""


def _migration_lock_key() -> int:
    raw = hashlib.sha256(b"unsheltered:migrations:v1").digest()[:8]
    value = int.from_bytes(raw, "big")
    return value - (1 << 64) if value >= (1 << 63) else value


_DOLLAR_RE = __import__("re").compile(r"\$[^\W\d]\w*\$|\$\$", __import__("re").UNICODE)
_BEGIN_RE = __import__("re").compile(r"^(?:BEGIN(?:\s+(?:TRANSACTION|WORK))?|START\s+TRANSACTION)$")
_COMMIT_RE = __import__("re").compile(r"^(?:COMMIT(?:\s+(?:TRANSACTION|WORK))?|END(?:\s+(?:TRANSACTION|WORK))?|COMMIT\s+AND\s+CHAIN)$")
_ROLLBACK_RE = __import__("re").compile(r"^(?:ROLLBACK|ABORT)(?:\s+.*)?$")
_TX_CONTROL_RE = __import__("re").compile(
    r"^(?:BEGIN|START\s+TRANSACTION|COMMIT|END|ROLLBACK|ABORT|PREPARE\s+TRANSACTION)\b")
_UNSAFE_RE = __import__("re").compile(
    r"\b(?:CREATE\s+(?:UNIQUE\s+)?INDEX\s+CONCURRENTLY|DROP\s+INDEX\s+CONCURRENTLY|"
    r"REINDEX\s+.*\s+CONCURRENTLY|VACUUM|CREATE\s+DATABASE|DROP\s+DATABASE|"
    r"CREATE\s+TABLESPACE|BEGIN\s+ATOMIC)\b", __import__("re").I)


def _ident_char(ch: str) -> bool:
    return bool(ch) and (ch.isalnum() or ch in "_$" or ord(ch) >= 128)


def _scan_statements(sql: str):
    """Return top-level statement spans and two comment-free texts.

    This is a PostgreSQL lexical scanner, not a semantic SQL parser. It protects
    single/double quotes, nested block comments, line comments and dollar-quoted
    bodies (including CREATE FUNCTION/PROCEDURE bodies), so transaction words
    inside them are never touched. `bare` retains quoted text for statement
    classification; `code` masks quoted/comment text for unsafe-keyword checks.
    Statement spans start at the first real token, preserving leading comments.
    """
    statements = []
    n = len(sql)
    i = 0
    stmt_start = 0
    bare = []
    code = []
    first_token = False
    state = "normal"
    block_depth = 0
    dollar_tag = None
    quote_escape = False

    def flush(end):
        nonlocal stmt_start, bare, code, first_token
        text = sql[stmt_start:end]
        b = "".join(bare)
        if b.strip():
            statements.append({"start": stmt_start, "end": end, "text": text,
                               "bare": b, "code": "".join(code)})
        bare = []
        code = []
        stmt_start = end
        first_token = False

    def open_token(at):
        nonlocal stmt_start, first_token
        if not first_token:
            stmt_start = at
            first_token = True

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "\ufeff" and not first_token:
            # UTF-8 BOM is whitespace, not part of the first SQL token.
            bare.append(" "); code.append(" "); i += 1; continue
        if state == "normal":
            if ch == "-" and nxt == "-":
                j = sql.find("\n", i + 2)
                if j < 0: j = n
                bare.append(" " * (j - i)); code.append(" " * (j - i)); i = j; continue
            if ch == "/" and nxt == "*":
                open_token(i); state = "block"; block_depth = 1
                bare.append("  "); code.append("  "); i += 2; continue
            if ch == "'":
                open_token(i); state = "single"
                p = sql[i - 1] if i > 0 else ""
                quote_escape = bool(p in "Ee" and (i < 2 or not _ident_char(sql[i - 2])))
                bare.append(ch); code.append(" "); i += 1; continue
            if ch == '"':
                open_token(i); state = "double"
                bare.append(ch); code.append(" "); i += 1; continue
            if ch == "$":
                # PG requires whitespace/operator before a dollar quote; a $ in
                # an identifier (a$$b, x$y) must not open a dollar body.
                prev = sql[i - 1] if i > 0 else ""
                if not _ident_char(prev):
                    m = _DOLLAR_RE.match(sql[i:])
                    if m:
                        open_token(i); dollar_tag = m.group(0); state = "dollar"
                        bare.append(dollar_tag); code.append(" " * len(dollar_tag))
                        i += len(dollar_tag); continue
                open_token(i); bare.append(ch); code.append(ch); i += 1; continue
            if ch == ";":
                open_token(i); bare.append(ch); code.append(ch); i += 1; flush(i); continue
            if not ch.isspace():
                open_token(i)
            bare.append(ch); code.append(ch); i += 1; continue
        if state == "block":
            if ch == "/" and nxt == "*":
                block_depth += 1; bare.append("  "); code.append("  "); i += 2; continue
            if ch == "*" and nxt == "/":
                block_depth -= 1; bare.append("  "); code.append("  "); i += 2
                if block_depth == 0: state = "normal"
                continue
            bare.append(" "); code.append(" "); i += 1; continue
        if state == "single":
            if quote_escape and ch == "\\" and nxt:
                bare.append(ch); bare.append(nxt); code.append("  "); i += 2; continue
            if ch == "'":
                if nxt == "'":
                    bare.append("''"); code.append("  "); i += 2; continue
                bare.append(ch); code.append(" "); i += 1; state = "normal"; continue
            bare.append(ch); code.append(" "); i += 1; continue
        if state == "double":
            if ch == '"' and nxt == '"':
                bare.append('""'); code.append("  "); i += 2; continue
            if ch == '"':
                bare.append(ch); code.append(" "); i += 1; state = "normal"; continue
            bare.append(ch); code.append(" "); i += 1; continue
        if state == "dollar":
            if sql.startswith(dollar_tag, i):
                bare.append(dollar_tag); code.append(" " * len(dollar_tag)); i += len(dollar_tag)
                state = "normal"; dollar_tag = None; continue
            bare.append(ch); code.append(" "); i += 1; continue
    if state in ("single", "double", "dollar", "block"):
        raise MigrationSyntaxError("迁移 SQL 存在未闭合的字符串/注释/dollar quote")
    flush(n)
    return statements


def _normalized(st: dict) -> str:
    return __import__("re").sub(r"\s+", " ", st["bare"].strip().upper()).strip().rstrip(";").strip()


def _strip_transaction_wrappers(sql: str) -> str:
    """Remove exactly one safe outer BEGIN/COMMIT pair; reject anything else.

    The scanner protects strings, comments and dollar-quoted procedure bodies.
    Any other top-level transaction control is rejected, never silently passed
    through. Comments before/after the wrapper are preserved.
    """
    statements = _scan_statements(sql)
    kinds = []
    for st in statements:
        normalized = _normalized(st)
        if _BEGIN_RE.match(normalized):
            kinds.append("begin")
        elif _COMMIT_RE.match(normalized):
            kinds.append("commit")
        elif _ROLLBACK_RE.match(normalized):
            kinds.append("rollback")
        elif _TX_CONTROL_RE.match(normalized):
            raise MigrationSyntaxError(
                "不支持或无法安全剥离的顶层事务控制：%s" % normalized[:120])
        else:
            kinds.append("other")
            if _UNSAFE_RE.search(st["code"]):
                raise MigrationSyntaxError(
                    "迁移包含 runner 无法在单事务中安全执行的非事务语句：%s"
                    % normalized[:120])
    begins = [i for i, k in enumerate(kinds) if k == "begin"]
    commits = [i for i, k in enumerate(kinds) if k == "commit"]
    if any(k == "rollback" for k in kinds):
        raise MigrationSyntaxError("迁移不允许包含顶层 ROLLBACK/ABORT")
    if not begins and not commits:
        return sql
    if len(begins) != 1 or len(commits) != 1 or begins[0] != 0 or commits[0] != len(statements) - 1:
        raise MigrationSyntaxError(
            "迁移只能包含一个完整的外层 BEGIN/COMMIT；发现 begin=%s commit=%s"
            % (begins, commits))
    out = []
    last = 0
    for st in (statements[0], statements[-1]):
        out.append(sql[last:st["start"]])
        out.append("\n")
        last = st["end"]
    out.append(sql[last:])
    return "".join(out)


def apply_all(settings: Settings, directory: Optional[str] = None, verbose: bool = True) -> List[str]:
    """执行所有未应用的迁移，返回本次实际执行的版本列表。

    Safety contract:
    - one advisory lock per database means only one runner may write;
    - one transaction per migration including its ledger row;
    - each migration starts with a public/pg_catalog search_path;
    - ledger is schema-qualified and cannot be redirected by migration SQL;
    - a ledger row without its file fails closed as history incomplete.
    """
    directory = directory or MIGRATIONS_DIR
    files = _discover(directory)
    conn = connect(settings, autocommit=True)
    applied_now = []
    lock_key = _migration_lock_key()
    locked = False
    try:
        got = conn.execute("SELECT pg_try_advisory_lock(%s)", (lock_key,)).fetchone()
        if not got or not got[0]:
            raise MigrationError("另一个 Migration Runner 正在运行；已明确退出，不等待。")
        locked = True
        with conn.transaction():
            conn.execute("SET LOCAL search_path = public, pg_catalog")
            conn.execute(BOOTSTRAP)
        known = {row[0]: row[1] for row in conn.execute(
            "SELECT version, checksum FROM public.schema_migrations"
        ).fetchall()}
        missing = sorted(set(known) - set(files))
        if missing:
            raise MigrationError(
                "Migration History Incomplete：ledger 中有磁盘上不存在的迁移：%s"
                % ", ".join(missing))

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
                    conn.execute("SET LOCAL search_path = public, pg_catalog")
                    conn.execute(_strip_transaction_wrappers(sql))
                    # A migration may SET search_path/session state; ensure the
                    # ledger is always written to the real public schema.
                    conn.execute("SET LOCAL search_path = public, pg_catalog")
                    ms = int((time.time() - started) * 1000)
                    conn.execute(
                        "INSERT INTO public.schema_migrations (version, checksum, duration_ms) VALUES (%s, %s, %s)",
                        (name, checksum, ms),
                    )
            except MigrationSyntaxError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise MigrationError("迁移 %s 执行失败：%s: %s" % (name, type(exc).__name__, exc)) from None

            applied_now.append(name)
            if verbose:
                print("  应用 %s（%d ms）" % (name, int((time.time() - started) * 1000)))
    finally:
        if locked:
            try:
                conn.execute("SELECT pg_advisory_unlock(%s)", (lock_key,))
            except Exception:
                pass
        conn.close()

    return applied_now


def status(settings: Settings, directory: Optional[str] = None) -> List[tuple]:
    """返回 [(version, applied)]；ledger 与磁盘不一致时 fail closed。"""
    directory = directory or MIGRATIONS_DIR
    files = _discover(directory)
    conn = connect(settings, autocommit=True)
    try:
        with conn.transaction():
            conn.execute("SET LOCAL search_path = public, pg_catalog")
            conn.execute(BOOTSTRAP)
        known = {row[0] for row in conn.execute(
            "SELECT version FROM public.schema_migrations").fetchall()}
        missing = sorted(known - set(files))
        if missing:
            raise MigrationError("Migration History Incomplete：%s" % ", ".join(missing))
    finally:
        conn.close()
    return [(f, f in known) for f in files]
