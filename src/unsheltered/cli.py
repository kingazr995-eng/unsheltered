"""命令行入口。

用法：
    python -m unsheltered migrate     # 执行所有未应用的迁移
    python -m unsheltered status      # 看哪些迁移已应用
    python -m unsheltered config      # 打印可安全展示的配置摘要
    python -m unsheltered health      # 连库 + 查关键表 + 报告版本
"""
from __future__ import annotations

import argparse
import os
import sys

from .config import ConfigError, load_settings


def cmd_config(_args) -> int:
    settings = load_settings()
    print("应用配置：")
    for key, value in settings.safe_summary().items():
        print("  %-16s %s" % (key, value))

    # 供应商配置单独报告：密钥只报"是否设置"，绝不打印内容
    from .modelconfig import ModelConfigError, load_models_config

    print("模型配置：", os.environ.get("UNSHELTERED_MODELS_CONFIG", "config/models.yaml"))
    try:
        cfg = load_models_config(os.environ.get("UNSHELTERED_MODELS_CONFIG", "config/models.yaml"))
    except ModelConfigError as exc:
        print("  不可用：%s" % exc)
        return 0

    for name, provider in cfg.providers.items():
        has_key = "已设置" if os.environ.get(provider.api_key_env) else "未设置"
        print("  %-12s %-28s 密钥(%s)=%s  模型=%s"
              % (name, provider.base_url, provider.api_key_env, has_key, ",".join(provider.models)))
    print("  重试上限 %d 次 ｜ 超时 读 %.0fs / 总 %.0fs ｜ 并发 %d ｜ QPS %.1f"
          % (next(iter(cfg.providers.values())).retry.max_attempts,
             next(iter(cfg.providers.values())).timeouts.read_s,
             next(iter(cfg.providers.values())).timeouts.total_s,
             next(iter(cfg.providers.values())).limits.max_concurrency,
             next(iter(cfg.providers.values())).limits.qps))
    try:
        active = cfg.resolve_active()
        print("  生效模型 %s / %s（来源：%s）" % (active.provider, active.model, active.source))
    except ModelConfigError as exc:
        print("  生效模型：解析失败 — %s" % exc)
    print("  预算 日 %.2f / 月 %.2f，超限 %s"
          % (cfg.budget.daily_usd, cfg.budget.monthly_usd, cfg.budget.on_exceed))
    return 0


def cmd_migrate(_args) -> int:
    from .migrations import MigrationError, apply_all

    settings = load_settings()
    if settings.pg_socket_dir:
        print("迁移目标：unix socket %s / 库 %s" % (settings.pg_socket_dir, settings.pg_db))
    else:
        print("迁移目标：%s:%s / 库 %s" % (settings.pg_host, settings.pg_port, settings.pg_db))
    try:
        applied = apply_all(settings)
    except MigrationError as exc:
        print("迁移失败：%s" % exc, file=sys.stderr)
        return 1
    print("完成，本次执行 %d 个迁移" % len(applied))
    return 0


def cmd_status(_args) -> int:
    from .migrations import status

    settings = load_settings()
    for name, applied in status(settings):
        print("  [%s] %s" % ("已应用" if applied else "  --  ", name))
    return 0


def cmd_health(_args) -> int:
    from .db import connect

    settings = load_settings()
    conn = connect(settings, autocommit=True)
    try:
        version = conn.execute("SELECT version()").fetchone()[0]
        tables = conn.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchone()[0]
        applied = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
        units = conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0]
        pending = conn.execute(
            "SELECT count(*) FROM knowledge_units WHERE review_state IN ('draft','ai_extracted')"
        ).fetchone()[0]
    finally:
        conn.close()

    print("PG:        %s" % version.split(",")[0])
    print("表数量:    %d" % tables)
    print("迁移已应用: %d" % applied)
    print("知识卡:    %d（其中待审核 %d）" % (units, pending))
    if units and pending / max(units, 1) > 0.5:
        print("警告:      待审核比例超过 50%，先核验再入库（总原则第三条刹车规则）")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="unsheltered", description="UNSHELTERED 后端命令行")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="执行迁移").set_defaults(func=cmd_migrate)
    sub.add_parser("status", help="查看迁移状态").set_defaults(func=cmd_status)
    sub.add_parser("config", help="打印配置摘要（不含密钥）").set_defaults(func=cmd_config)
    sub.add_parser("health", help="健康检查").set_defaults(func=cmd_health)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print("配置错误：%s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
