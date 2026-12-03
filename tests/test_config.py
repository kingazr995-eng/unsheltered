"""配置与密钥处理（不需要数据库）。

重点不是"能加载配置"，而是**密钥不会漏进日志或异常**。
"""
from __future__ import annotations

import os

import pytest

from unsheltered import config


def test_missing_required_names_the_variable_not_the_secret(monkeypatch, tmp_path):
    # 显式声明本用例测的是 TCP 模式：否则前面跑过的数据库测试会把
    # POSTGRES_SOCKET_DIR 留在环境里，socket 模式不要求 HOST/PASSWORD，断言就会失效。
    monkeypatch.delenv("POSTGRES_SOCKET_DIR", raising=False)
    for key in ("POSTGRES_HOST", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "super-secret-value")
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    with pytest.raises(config.ConfigError) as exc:
        config.load_settings(dotenv_path=str(tmp_path / "none.env"))

    message = str(exc.value)
    assert "POSTGRES_HOST" in message or "POSTGRES_PASSWORD" in message
    assert "super-secret-value" not in message


def test_safe_summary_never_contains_password(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_DB", "unsheltered")
    monkeypatch.setenv("POSTGRES_USER", "app")
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ssw0rd-should-not-leak")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("POSTGRES_SOCKET_DIR", "")

    settings = config.load_settings()
    summary = settings.safe_summary()
    blob = repr(summary)

    assert "p@ssw0rd-should-not-leak" not in blob
    assert "sk-should-not-leak" not in blob
    assert summary["password_set"] is True
    # Phase 2 起 Settings 不再持有供应商字段：密钥存在性由 cli config 从
    # config/models.yaml 逐供应商报告，见 tests/test_model_config.py
    assert "deepseek_key_set" not in summary
    # DSN 里允许有密码（连库要用），但它不该被打印
    assert "p@ssw0rd-should-not-leak" in settings.dsn


def test_invalid_port_is_rejected(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_DB", "unsheltered")
    monkeypatch.setenv("POSTGRES_USER", "app")
    monkeypatch.setenv("POSTGRES_PASSWORD", "x")
    monkeypatch.setenv("POSTGRES_PORT", "70000")
    monkeypatch.setenv("POSTGRES_SOCKET_DIR", "")
    with pytest.raises(config.ConfigError):
        config.load_settings()

    monkeypatch.setenv("POSTGRES_PORT", "not-a-number")
    with pytest.raises(config.ConfigError):
        config.load_settings()


def test_env_example_has_no_real_secret():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env.example")
    with open(path, encoding="utf-8") as fh:
        content = fh.read()
    # 样例文件里不许出现看起来像真 key 的东西
    assert "sk-" not in content
    assert "DEEPSEEK_API_KEY=\n" in content or "DEEPSEEK_API_KEY=" in content


def test_socket_mode_does_not_require_password(monkeypatch):
    monkeypatch.setenv("POSTGRES_SOCKET_DIR", "/tmp")
    monkeypatch.setenv("POSTGRES_DB", "postgres")
    monkeypatch.setenv("POSTGRES_USER", "postgres")
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)

    settings = config.load_settings()
    assert "password=" not in settings.dsn
    assert settings.safe_summary()["mode"] == "unix-socket"
