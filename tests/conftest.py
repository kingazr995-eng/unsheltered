"""pytest 公共装置。

数据库测试用 pgserver（内嵌 PostgreSQL 16 + pgvector），因为本机没有 Docker。
生产部署仍然走 docker compose —— 两边的 PG 大版本与 pgvector 版本保持一致。

每个测试跑在一个事务里，结束时回滚：测试之间互不污染，也不需要清表。

**所有**数据库连接都必须经过 tests/dbtest.py 的身份守卫：
它用 `SHOW data_directory` 证明连接的是本次会话的临时集群，并拒绝持久库名。
autocommit=True 的连接同样要过这道关。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 安全隔离：测试绝不能因为项目根 .env 存在真实 Key 而发起真实 API 调用。
# 显式空字符串会阻止 load_settings() 的 .env 填充；需要 Key 的测试自行传入 env。
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["UNSHELTERED_TEST_MODE"] = "1"
# Tests must not inherit a developer's local web auth file; auth tests set
# UNSHELTERED_AUTH_FILE explicitly and restore the previous value.
os.environ["UNSHELTERED_AUTH_FILE"] = os.path.join(
    tempfile.gettempdir(), "unsheltered-test-no-auth.json")
os.environ.pop("UNSHELTERED_ALLOW_REAL_PROVIDER", None)

# 第二层网络哨兵：即使有人绕过 Transport 环境闸门，也不能建立真实 HTTPS。
import http.client as _http_client
import pytest as _pytest


@_pytest.fixture(autouse=True)
def _no_real_https(monkeypatch):
    def _blocked(self):
        raise AssertionError("测试环境试图建立真实 HTTPS 连接")
    monkeypatch.setattr(_http_client.HTTPSConnection, "connect", _blocked)

from unsheltered import migrations  # noqa: E402
from unsheltered.config import load_settings  # noqa: E402


class _Rollback(Exception):
    """用于在事务结束时回滚（psycopg3 的惯用法）。"""


@pytest.fixture(scope="session")
def pg_env():
    """启动一个内嵌 PostgreSQL，跑完全部迁移，整场会话复用。"""
    pgserver = pytest.importorskip("pgserver")
    from urllib.parse import parse_qs, urlparse

    pgdata = tempfile.mkdtemp(prefix="unsheltered-pg-")
    server = pgserver.get_server(pgdata)
    try:
        parsed = urlparse(server.get_uri())
        query = parse_qs(parsed.query)
        db_name = parsed.path.lstrip("/") or "postgres"
        os.environ["POSTGRES_SOCKET_DIR"] = query.get("host", ["/tmp"])[0]
        os.environ["POSTGRES_DB"] = db_name
        os.environ["POSTGRES_USER"] = parsed.username or "postgres"
        os.environ.pop("POSTGRES_PASSWORD", None)

        settings = load_settings(dotenv_path=os.path.join(ROOT, ".env.nonexistent"))
        applied = migrations.apply_all(settings, verbose=False)
        assert applied, "迁移一个都没执行，测试环境不可信"

        yield {"settings": settings, "server": server, "applied": applied,
               "pgdata": pgdata, "db_name": db_name}
    finally:
        try:
            server.cleanup()
        except Exception:  # noqa: BLE001 - 清理失败不应掩盖测试结果
            pass
        shutil.rmtree(pgdata, ignore_errors=True)


@pytest.fixture
def conn(pg_env):
    """一个会在测试结束时回滚的事务连接。"""
    from dbtest import open_guarded

    settings = pg_env["settings"]
    # 身份守卫：连的不是本次会话的临时集群就立刻失败
    connection = open_guarded(settings, pg_env["pgdata"], autocommit=False)
    try:
        with connection.transaction():
            yield connection
            raise _Rollback()
    except _Rollback:
        pass
    finally:
        connection.close()
