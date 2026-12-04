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


def _g2a_conn():
    from .db import connect
    settings = load_settings()
    return settings, connect(settings, autocommit=True)


def cmd_g2a_ingest(args) -> int:
    from .services.ingest import ExternalId, SourceSpec, ingest

    spec = SourceSpec(
        kind=args.kind, title=args.title,
        authors=tuple(a.strip() for a in (args.authors or "").split(",") if a.strip()),
        year=args.year, language=args.language, publisher=args.publisher,
        edition=args.edition, page_count=args.page_count,
        duration_seconds=args.duration, isbn=args.isbn, doi=args.doi, url=args.url,
        discipline=tuple(d.strip() for d in (args.discipline or "").split(",") if d.strip()),
        access=args.access,
        external_ids=tuple(
            ExternalId(scheme, value) for scheme, value in
            (("doi", args.doi), ("url", args.url), ("isbn13", args.isbn)) if value))
    storage = args.storage or os.environ.get("UNSHELTERED_STORAGE_DIR") or "managed_storage"
    settings, conn = _g2a_conn()
    try:
        result = ingest(conn, storage, args.path, spec, role=args.role, actor="cli")
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_g2a_parse(args) -> int:
    from .services.parse import ParseError, parse_document

    params = json.loads(args.params) if args.params else {}
    settings, conn = _g2a_conn()
    try:
        result = parse_document(conn, args.source_file, parser=args.parser,
                                actor="cli", params=params, new_run=args.new_run)
    except ParseError as exc:
        print("解析失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_g2a_review(args) -> int:
    from .services.review import ReviewError, decide_review, list_reviews

    settings, conn = _g2a_conn()
    try:
        if args.review_action == "list":
            rows = list_reviews(conn, document_id=args.document, status=args.status)
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            result = decide_review(conn, args.id, args.status, args.reviewer,
                                   notes=args.notes)
            print(json.dumps(result, ensure_ascii=False))
    except ReviewError as exc:
        print("复核失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


def cmd_g2a_search(args) -> int:
    from .services.search import search_chunks

    settings, conn = _g2a_conn()
    try:
        hits = search_chunks(conn, args.query, limit=args.limit)
    finally:
        conn.close()
    print(json.dumps(hits, ensure_ascii=False, indent=2))
    return 0


def cmd_knowledge_import(args) -> int:
    from .services.knowledge_import import (ImportValidationError, dry_run,
                                            import_items, load_jsonl)

    items, load_errors = load_jsonl(args.file)
    if load_errors:
        print(json.dumps({"errors": load_errors}, ensure_ascii=False, indent=2))
        return 1
    settings, conn = _g2a_conn()
    try:
        if args.dry_run:
            print(json.dumps(dry_run(conn, items), ensure_ascii=False, indent=2))
            return 0
        if not args.execute:
            print("拒绝写入：必须显式加 --execute（否则请用 --dry-run）", file=sys.stderr)
            return 2
        try:
            result = import_items(conn, items, batch_id=args.batch_id, actor=args.actor)
        except ImportValidationError as exc:
            print(json.dumps({"errors": exc.errors}, ensure_ascii=False, indent=2))
            return 1
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_knowledge_search(args) -> int:
    from .services.knowledge_search import search_knowledge

    settings, conn = _g2a_conn()
    try:
        result = search_knowledge(conn, code=args.code, kind=args.kind,
                                  query=args.query, limit=args.limit)
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "invalid_query":
        return 2
    return 0


def cmd_knowledge_get(args) -> int:
    from .services.knowledge_search import get_knowledge

    settings, conn = _g2a_conn()
    try:
        result = get_knowledge(conn, args.code)
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "invalid_query":
        return 2
    if result["status"] == "evidence_unavailable":
        return 3
    return 0


def cmd_knowledge_review(args) -> int:
    from .services.knowledge_review import (ReviewError, decide_review,
                                            get_review, list_review_queue,
                                            review_history)

    settings, conn = _g2a_conn()
    try:
        if args.review_action == "list":
            result = list_review_queue(conn, state=args.state, kind=args.kind,
                                       limit=args.limit)
        elif args.review_action == "get":
            result = get_review(conn, args.code)
        elif args.review_action == "history":
            result = review_history(conn, args.code)
        else:
            result = decide_review(conn, args.code, args.decision,
                                   args.reviewer, args.reason, args.actor)
    except ReviewError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_knowledge_brief(args) -> int:
    from .services.knowledge_brief import build_knowledge_brief, render_text

    settings, conn = _g2a_conn()
    try:
        result = build_knowledge_brief(conn, code=args.code, kind=args.kind,
                                       query=args.query, limit=args.limit)
    finally:
        conn.close()
    if args.format == "text":
        print(render_text(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "invalid_query":
        return 2
    if result["status"] == "evidence_unavailable":
        return 3
    return 0


def cmd_g2a_verify_blobs(args) -> int:
    from .services.blob_audit import verify_all

    settings, conn = _g2a_conn()
    try:
        report = verify_all(conn, args.storage or os.environ.get(
            "UNSHELTERED_STORAGE_DIR") or "managed_storage")
    finally:
        conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def cmd_g2a_brief(args) -> int:
    from .services.brief import BriefError, build_brief, render_markdown

    settings, conn = _g2a_conn()
    try:
        brief = build_brief(conn, args.query, limit=args.limit)
    except BriefError as exc:
        print("简报失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    text = render_markdown(brief)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    print(json.dumps({"out": args.out, "verified": brief["verified_count"]},
                     ensure_ascii=False))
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


    ingest = sub.add_parser("ingest", help="G2-A：登记资料 + 原始文件（内容寻址）")
    ingest.add_argument("path")
    ingest.add_argument("--kind", required=True, choices=sorted(
        ["book", "paper", "report", "video", "news", "data"]))
    ingest.add_argument("--title", required=True)
    ingest.add_argument("--authors")
    ingest.add_argument("--year", type=int)
    ingest.add_argument("--language", default="zh", choices=["zh", "en", "bo", "other"])
    ingest.add_argument("--publisher")
    ingest.add_argument("--edition")
    ingest.add_argument("--page-count", dest="page_count", type=int)
    ingest.add_argument("--duration", type=int)
    ingest.add_argument("--isbn")
    ingest.add_argument("--doi")
    ingest.add_argument("--url")
    ingest.add_argument("--discipline")
    ingest.add_argument("--access", default="internal",
                        choices=["public", "internal", "private", "restricted"])
    ingest.add_argument("--role", default="original",
                        choices=["original", "scan", "transcript", "subtitle", "supplement", "cover"])
    ingest.add_argument("--storage")
    ingest.set_defaults(func=cmd_g2a_ingest)

    parse = sub.add_parser("parse", help="G2-A：解析一个 source_file 并入库")
    parse.add_argument("--source-file", required=True, dest="source_file")
    parse.add_argument("--parser", default="pymupdf", choices=["pymupdf", "pdfplumber"])
    parse.add_argument("--params", help="参数 JSON 字符串")
    parse.add_argument("--new-run", action="store_true", help="新 key：生成新的解析版本")
    parse.set_defaults(func=cmd_g2a_parse)

    review = sub.add_parser("review", help="G2-A：复核项列表与决策")
    review_sub = review.add_subparsers(dest="review_action", required=True)
    rl = review_sub.add_parser("list")
    rl.add_argument("--document")
    rl.add_argument("--status", choices=["pending", "accepted", "rejected", "resolved"])
    rl.set_defaults(func=cmd_g2a_review)
    rd = review_sub.add_parser("decide")
    rd.add_argument("--id", required=True)
    rd.add_argument("--status", required=True, choices=["accepted", "rejected", "resolved"])
    rd.add_argument("--reviewer", required=True)
    rd.add_argument("--notes")
    rd.set_defaults(func=cmd_g2a_review)

    search = sub.add_parser("search", help="G2-A：词法检索（LIKE）")
    search.add_argument("--query", required=True)
    search.add_argument("--limit", type=int, default=20)
    search.set_defaults(func=cmd_g2a_search)

    kimp = sub.add_parser("knowledge-import", help="G2-B：JSONL 知识导入（默认 dry-run）")
    kimp.add_argument("file")
    mode = kimp.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="只校验/预览，不写库")
    mode.add_argument("--execute", action="store_true", help="执行导入（写库）")
    kimp.add_argument("--batch-id")
    kimp.add_argument("--actor", default="cli")
    kimp.set_defaults(func=cmd_knowledge_import)

    ksearch = sub.add_parser("knowledge-search", help="G2-B：只读知识检索（code/kind/关键词）")
    ksearch.add_argument("--code")
    ksearch.add_argument("--kind", choices=["concept", "theory", "fact", "case", "opinion", "method"])
    ksearch.add_argument("--query")
    ksearch.add_argument("--limit", type=int, default=20)
    ksearch.set_defaults(func=cmd_knowledge_search)

    kget = sub.add_parser("knowledge-get", help="G2-B：按 code 获取知识及全部证据链")
    kget.add_argument("--code", required=True)
    kget.set_defaults(func=cmd_knowledge_get)

    kreview = sub.add_parser("knowledge-review", help="G2-B：知识人工复核")
    review_sub = kreview.add_subparsers(dest="review_action", required=True)

    krl = review_sub.add_parser("list")
    krl.add_argument("--state", choices=["draft", "ai_extracted", "reviewed",
                                         "approved", "rejected", "needs_evidence"])
    krl.add_argument("--kind", choices=["concept", "theory", "fact", "case", "opinion", "method"])
    krl.add_argument("--limit", type=int, default=50)
    krl.set_defaults(func=cmd_knowledge_review)

    krg = review_sub.add_parser("get")
    krg.add_argument("--code", required=True)
    krg.set_defaults(func=cmd_knowledge_review)

    krh = review_sub.add_parser("history")
    krh.add_argument("--code", required=True)
    krh.set_defaults(func=cmd_knowledge_review)

    krd = review_sub.add_parser("decide")
    krd.add_argument("--code", required=True)
    krd.add_argument("--decision", required=True,
                     choices=["confirm", "approve", "reject", "need_evidence"])
    krd.add_argument("--reviewer", required=True)
    krd.add_argument("--reason")
    krd.add_argument("--actor")
    krd.set_defaults(func=cmd_knowledge_review)

    kbrief = sub.add_parser("knowledge-brief", help="G2-B：只读知识证据简报")
    kbrief.add_argument("--code")
    kbrief.add_argument("--kind", choices=["concept", "theory", "fact", "case", "opinion", "method"])
    kbrief.add_argument("--query")
    kbrief.add_argument("--limit", type=int, default=20)
    kbrief.add_argument("--format", choices=["json", "text"], default="json")
    kbrief.set_defaults(func=cmd_knowledge_brief)

    verify = sub.add_parser("verify-blobs", help="G2-A：巡检已登记 Blob 的完整性")
    verify.add_argument("--storage")
    verify.set_defaults(func=cmd_g2a_verify_blobs)

    brief = sub.add_parser("brief", help="G2-A：Evidence Brief（带引用校验）")
    brief.add_argument("--query", required=True)
    brief.add_argument("--out", required=True)
    brief.add_argument("--limit", type=int, default=5)
    brief.set_defaults(func=cmd_g2a_brief)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print("配置错误：%s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
