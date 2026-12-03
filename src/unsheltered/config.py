"""配置加载：只用环境变量，不读任何硬编码密钥。

原则：API Key 必须通过安全环境变量管理（开发原则 10）。
本模块不打印任何密钥内容，异常信息里也只出现变量名。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

REQUIRED_KEYS = ("POSTGRES_DB", "POSTGRES_USER")
REQUIRED_TCP_KEYS = ("POSTGRES_HOST", "POSTGRES_PASSWORD")
OPTIONAL_DEFAULTS = {
    "POSTGRES_PORT": "5432",
    "POSTGRES_SOCKET_DIR": "",
    "APP_ENV": "dev",
    "LOG_LEVEL": "INFO",
    "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
    "DEEPSEEK_MODEL": "deepseek-chat",
    "NAS_ROOT": "",
}


class ConfigError(RuntimeError):
    """配置缺失或非法。消息里只出现变量名，不出现密钥值。"""


def _load_dotenv(path: str = ".env") -> None:
    """极简 .env 读取：仅 KEY=VALUE，不覆盖已存在的环境变量。

    不引入 python-dotenv：多一个依赖就多一个版本冲突点，而格式足够简单。
    """
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


@dataclass(frozen=True)
class Settings:
    pg_host: str
    pg_port: int
    pg_db: str
    pg_user: str
    pg_password: str
    pg_socket_dir: str
    app_env: str
    log_level: str
    deepseek_api_key: str
    nas_root: str

    @property
    def dsn(self) -> str:
        """libpq DSN。不要把 dsn 写进日志——里面可能有密码。

        两种模式：
        - TCP（默认）：host/port/password，生产与 Docker 用这个
        - Unix socket（POSTGRES_SOCKET_DIR）：本地测试用内嵌 PG 时用它，不需要密码
        """
        if self.pg_socket_dir:
            return (
                f"host={self.pg_socket_dir} port={self.pg_port} dbname={self.pg_db} "
                f"user={self.pg_user} connect_timeout=5"
            )
        return (
            f"host={self.pg_host} port={self.pg_port} dbname={self.pg_db} "
            f"user={self.pg_user} password={self.pg_password} connect_timeout=5"
        )

    def safe_summary(self) -> dict:
        """可安全打印的配置摘要（密码与 Key 只给是否存在）。"""
        return {
            "pg_host": self.pg_host,
            "pg_port": self.pg_port,
            "pg_db": self.pg_db,
            "pg_user": self.pg_user,
            "mode": "unix-socket" if self.pg_socket_dir else "tcp",
            "password_set": bool(self.pg_password),
            "deepseek_key_set": bool(self.deepseek_api_key),
            "app_env": self.app_env,
            "nas_root": self.nas_root or "(未配置)",
        }


def load_settings(dotenv_path: str = ".env") -> Settings:
    _load_dotenv(dotenv_path)

    for key in OPTIONAL_DEFAULTS:
        os.environ.setdefault(key, OPTIONAL_DEFAULTS[key])

    socket_mode = bool(os.environ.get("POSTGRES_SOCKET_DIR", "").strip())
    required = list(REQUIRED_KEYS) + ([] if socket_mode else list(REQUIRED_TCP_KEYS))
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise ConfigError(
            "缺少必需的环境变量：%s。复制 .env.example 为 .env 后填写。" % ", ".join(missing)
        )

    port_raw = os.environ["POSTGRES_PORT"]
    try:
        port = int(port_raw)
    except ValueError:
        raise ConfigError("POSTGRES_PORT 必须是整数，当前值不可解析。")
    if not (1 <= port <= 65535):
        raise ConfigError("POSTGRES_PORT 超出 1—65535。")

    return Settings(
        pg_host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        pg_port=port,
        pg_db=os.environ["POSTGRES_DB"],
        pg_user=os.environ["POSTGRES_USER"],
        pg_password=os.environ.get("POSTGRES_PASSWORD", ""),
        pg_socket_dir=os.environ.get("POSTGRES_SOCKET_DIR", ""),
        app_env=os.environ["APP_ENV"],
        log_level=os.environ["LOG_LEVEL"],
        deepseek_api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
        nas_root=os.environ.get("NAS_ROOT", ""),
    )
