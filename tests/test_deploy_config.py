"""部署配置的静态校验。

本机没有 Docker（也连不上 Docker Hub），所以 docker compose up 无法在这里验证。
能验证的部分必须验证：服务定义、依赖顺序、健康检查、密钥不落地、镜像版本。
"""
from __future__ import annotations

import os
import re

import pytest

yaml = pytest.importorskip("yaml")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _compose():
    with open(os.path.join(ROOT, "docker-compose.yml"), encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_compose_has_required_services():
    services = _compose()["services"]
    assert "db" in services
    assert "migrate" in services


def test_db_uses_pgvector_image():
    image = _compose()["services"]["db"]["image"]
    assert image.startswith("pgvector/pgvector:"), "数据库镜像必须自带 pgvector"
    assert re.search(r":pg1[3-9]", image), "PG 大版本 >= 13（gen_random_uuid 是核心函数）"


def test_db_has_healthcheck_and_migrate_waits_for_it():
    services = _compose()["services"]
    assert "healthcheck" in services["db"]
    depends = services["migrate"]["depends_on"]["db"]
    assert depends["condition"] == "service_healthy", "迁移必须等数据库真的可用"


def test_db_port_bound_to_loopback_only():
    ports = _compose()["services"]["db"]["ports"]
    assert all(str(p).startswith("127.0.0.1:") for p in ports), (
        "数据库端口不能绑 0.0.0.0，否则局域网/公网可直接连"
    )


def test_no_plaintext_secrets_in_compose():
    with open(os.path.join(ROOT, "docker-compose.yml"), encoding="utf-8") as fh:
        raw = fh.read()
    # 所有密码都必须走变量插值，不能写字面量
    assert "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}" in raw
    assert not re.search(r"POSTGRES_PASSWORD:\s*(?!\$\{)\S+", raw), "compose 里出现了明文密码"


def test_migrate_uses_db_hostname_not_localhost():
    env = _compose()["services"]["migrate"]["environment"]
    assert env["POSTGRES_HOST"] == "db", "容器内连库要用服务名，不是 127.0.0.1"
    assert env["POSTGRES_SOCKET_DIR"] == "", "容器内不走 unix socket"


def test_dockerfile_runs_as_non_root():
    with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as fh:
        raw = fh.read()
    assert "USER appuser" in raw
    assert "useradd" in raw
    assert "python:3.1" in raw, "基础镜像版本应写明"


def test_env_example_covers_every_variable_used_by_compose():
    with open(os.path.join(ROOT, ".env.example"), encoding="utf-8") as fh:
        example = fh.read()
    with open(os.path.join(ROOT, "docker-compose.yml"), encoding="utf-8") as fh:
        compose = fh.read()
    used = set(re.findall(r"\$\{(POSTGRES_[A-Z_]+)\}", compose))
    for name in used:
        assert name + "=" in example, ".env.example 缺少 %s" % name
