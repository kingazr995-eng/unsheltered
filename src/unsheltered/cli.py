"""命令行入口。

用法：
    python -m unsheltered migrate     # 执行所有未应用的迁移
    python -m unsheltered status      # 看哪些迁移已应用
    python -m unsheltered config      # 打印可安全展示的配置摘要
    python -m unsheltered health      # 连库 + 查关键表 + 报告版本
    python -m unsheltered inbox ingest <文件> --kind book --title "…"   # 内容寻址登记
"""
from __future__ import annotations

import argparse
import json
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


def cmd_inbox(args) -> int:
    """INBOX 登记：内容寻址存储 + source 查重 + document 存证。"""
    from .inbox import InboxError, SourceMeta, ingest

    settings = load_settings()
    storage = args.storage or os.environ.get("UNSHELTERED_STORAGE_DIR") or "managed_storage"

    meta = SourceMeta(
        kind=args.kind,
        title=args.title,
        authors=tuple(a.strip() for a in (args.authors or "").split(",") if a.strip()),
        year=args.year,
        publisher=args.publisher,
        edition=args.edition,
        language=args.language,
        page_count=args.page_count,
        duration_seconds=args.duration,
        isbn=args.isbn,
        doi=args.doi,
        url=args.url,
        discipline=tuple(d.strip() for d in (args.discipline or "").split(",") if d.strip()),
        access=args.access,
    )

    import psycopg

    conn = psycopg.connect(settings.dsn, autocommit=True)
    try:
        result = ingest(conn, storage, args.path, meta)
    except InboxError as exc:
        print("INBOX 拒绝 [%s]：%s" % (exc.code, exc), file=sys.stderr)
        for key, value in exc.detail.items():
            print("  %s=%s" % (key, value), file=sys.stderr)
        return 3
    finally:
        conn.close()

    if args.json:
        print(json.dumps(result.as_dict(), ensure_ascii=False))
    else:
        print("登记成功")
        print("  source_id : %s" % result.source_id)
        print("  document  : %s（kind=%s）" % (result.document_id, result.document_kind))
        print("  sha256    : %s" % result.sha256)
        print("  size      : %d 字节" % result.size)
        print("  blob      : %s%s" % (result.blob_path, "（复用已有 blob）" if result.adopted_blob else ""))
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

    inbox = sub.add_parser("inbox", help="INBOX 与来源登记（内容寻址）")
    inbox_sub = inbox.add_subparsers(dest="inbox_action", required=True)
    ing = inbox_sub.add_parser("ingest", help="登记一个文件：source 查重 + document 存证")
    ing.add_argument("path", help="待登记文件路径（inbox/ 下的文件）")
    ing.add_argument("--kind", required=True, choices=sorted(
        ["book", "paper", "report", "video", "news", "data"]), help="来源类型")
    ing.add_argument("--title", required=True, help="标题（查重依据之一）")
    ing.add_argument("--authors", help="作者，英文逗号分隔")
    ing.add_argument("--year", type=int)
    ing.add_argument("--publisher")
    ing.add_argument("--edition")
    ing.add_argument("--language", default=None, choices=["zh", "en", "bo", "other"],
                     help="不传=未知（落库 other + metadata.language_status=unknown），不得虚构")
    ing.add_argument("--page-count", dest="page_count", type=int, help="书籍必填")
    ing.add_argument("--duration", type=int, help="视频必填（秒）")
    ing.add_argument("--isbn")
    ing.add_argument("--doi")
    ing.add_argument("--url")
    ing.add_argument("--discipline", help="学科，英文逗号分隔")
    ing.add_argument("--access", default="internal",
                     choices=["public", "internal", "private", "restricted"])
    ing.add_argument("--storage", help="存储根目录（默认环境变量 UNSHELTERED_STORAGE_DIR 或 ./managed_storage）")
    ing.add_argument("--json", action="store_true", help="输出 JSON")
    ing.set_defaults(func=cmd_inbox)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print("配置错误：%s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
