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
    if action == "extract" and result.get("status") not in ("succeeded", "partial"):
        return 1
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


def cmd_workbench(args) -> int:
    from .services.reviewer_identity import ReviewerIdentityError, current_reviewer
    from .services.workbench import (
        EvidenceStoreError, decide_brief, decide_evidence, list_briefs,
        load_brief_reviews, queue, revise, show_brief, show_evidence,
    )

    if args.workbench_action == "identity":
        print(json.dumps({"status": "ok", "identity": current_reviewer()},
                         ensure_ascii=False, indent=2))
        return 0
    settings, conn = _g2a_conn()
    try:
        if args.workbench_action == "queue":
            result = {"status": "ok", "items": queue(conn, args.limit)}
        elif args.workbench_action == "show":
            result = {"status": "ok", "evidence": show_evidence(conn, args.evidence_id)}
        elif args.workbench_action == "decide":
            result = {"status": "ok", "review": decide_evidence(
                conn, args.evidence_id, args.decision, args.reason,
                args.replacement_evidence_id)}
        elif args.workbench_action == "revise":
            result = {"status": "ok", "revision": revise(
                conn, args.evidence_id, args.quote, args.reason)}
        elif args.workbench_action == "brief-list":
            reviews = load_brief_reviews(args.out, args.research_id).get("reviews", [])
            versions = list_briefs(conn, args.research_id)
            for version in versions:
                approvals = [r for r in reviews if r.get("version") == version["version"]]
                version["approval_history"] = approvals
                version["latest_approval"] = approvals[-1] if approvals else None
            result = {"status": "ok", "versions": versions}
        elif args.workbench_action == "brief-show":
            brief = show_brief(conn, args.research_id, args.version)
            reviews = load_brief_reviews(args.out, args.research_id).get("reviews", [])
            brief["approval_history"] = [r for r in reviews
                                         if r.get("version") == args.version]
            result = {"status": "ok", "brief": brief}
        elif args.workbench_action == "brief-decide":
            result = {"status": "ok", "approval": decide_brief(
                conn, out_root=args.out, research_id=args.research_id,
                version=args.version, decision=args.decision, reason=args.reason)}
        elif args.workbench_action == "brief-reviews":
            result = load_brief_reviews(args.out, args.research_id)
            result["status"] = "ok"
        else:
            raise EvidenceStoreError("未知 workbench action")
    except (EvidenceStoreError, ReviewerIdentityError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_evidence(args) -> int:
    from .modelconfig import ModelConfigError
    from .services.reviewer_identity import ReviewerIdentityError, current_reviewer, require_reviewer
    from .services.evidence_store import (
        EvidenceStoreError, evidence_detail, latest_review, list_brief_versions,
        list_candidates, persist_candidates, promote_candidate, record_review,
        revise_evidence,
    )

    settings, conn = _g2a_conn()
    try:
        action = args.evidence_action
        reviewer = current_reviewer()["reviewer"]
        if getattr(args, "reviewer", None):
            reviewer = require_reviewer(args.reviewer)
        if action == "extract":
            from .services.evidence_extract import (
                ExtractOptions, build_extraction_task_key, build_gateway,
                extract_evidence,
            )
            from .services.source_rights import assert_external_ai_allowed
            src = conn.execute("SELECT source_id FROM documents WHERE id=%s",
                               (args.document_id,)).fetchone()
            if not src:
                raise ValueError("document 不存在")
            if os.environ.get("UNSHELTERED_TEST_MODE") != "1":
                assert_external_ai_allowed(conn, [str(src[0])])
            gateway = build_gateway(conn, actor=args.actor)
            opts = ExtractOptions(actor=args.actor, batch_size=args.batch_size,
                                  max_chunks=args.max_chunks,
                                  persist_candidates=True)
            task_key = args.task_key or build_extraction_task_key(
                conn, project_id=args.project_id, document_id=args.document_id,
                gateway=gateway, prompt_version_id=args.prompt_version_id,
                options=opts, chunk_ids=args.chunk_ids)
            extracted = extract_evidence(
                conn, gateway,
                document_id=args.document_id,
                prompt_version_id=args.prompt_version_id,
                chunk_ids=args.chunk_ids,
                options=opts,
                task_key=task_key,
            )
            extracted["candidate_ids"] = extracted.get("candidate_db_ids", [])
            if "persistence" in extracted:
                extracted["persistence"]["candidates"] = "database:extraction_candidates"
            extracted["task_key"] = task_key
            result = extracted
        elif action == "audit-inspect":
            from .audit import AuditStore
            rec = AuditStore(args.audit_dir or "data/ai_audit", create=False).load(args.request_id)
            result = {"status": "ok", "audit": rec}
        elif action == "audit-recover":
            from .services.evidence_extract import recover_candidates_from_audit
            if args.refuse:
                from .audit import AuditStore
                audit = AuditStore(args.audit_dir or "data/ai_audit")
                rec = audit.load(args.request_id)
                task_id = args.task_id or rec.get("task_id")
                if not args.reason:
                    raise ValueError("拒绝恢复必须提供 --reason")
                if task_id:
                    conn.execute(
                        """UPDATE task_runs SET status='needs_review',
                               error_class='RecoveryRefused',
                               error_message_redacted=%s, finished_at=now()
                           WHERE id=%s AND status IN ('running','failed','needs_review')""",
                        (args.reason[:500], task_id))
                conn.execute(
                    """INSERT INTO audit_log (actor,action,entity,entity_id,detail)
                       VALUES (%s,'ai.extract.recovery_refused','model_calls',%s,%s)""",
                    (args.actor, args.request_id,
                     json.dumps({"reason": args.reason[:500], "task_id": task_id},
                                ensure_ascii=False)))
                result = {"status": "refused", "request_id": args.request_id,
                          "task_id": task_id, "reason": args.reason}
            else:
                result = recover_candidates_from_audit(
                    conn, audit_dir=args.audit_dir or "data/ai_audit",
                    request_id=args.request_id, document_id=args.document_id,
                    chunk_id=args.chunk_id, task_id=args.task_id,
                    dry_run=args.dry_run)
        elif action == "budget-unknown-list":
            from .budget import BudgetGuard
            from .modelconfig import load_models_config
            from .pricing import PriceTable
            cfg = load_models_config()
            active = cfg.resolve_active()
            model = cfg.model(active.provider, active.model)
            guard = BudgetGuard(conn, budget=cfg.budget, model=model,
                                prices=PriceTable.load(conn, active.provider, active.model))
            result = {"status": "ok", "unknown_holds": guard.unknown_holds()}
        elif action == "budget-unknown-resolve":
            from .budget import BudgetGuard
            from .modelconfig import load_models_config
            from .pricing import PriceTable
            cfg = load_models_config()
            active = cfg.resolve_active()
            model = cfg.model(active.provider, active.model)
            guard = BudgetGuard(conn, budget=cfg.budget, model=model,
                                prices=PriceTable.load(conn, active.provider, active.model),
                                actor=args.actor)
            guard.resolve_unknown(args.reservation_id, args.action)
            result = {"status": "ok", "reservation_id": args.reservation_id,
                      "action": args.action}
        elif action == "candidate-list":
            result = {"status": "ok", "candidates": list_candidates(conn, args.limit)}
        elif action == "candidate-persist":
            with open(args.result_file, encoding="utf-8") as fh:
                payload = json.load(fh)
            result = {"status": "ok", "candidate_ids": persist_candidates(
                conn, payload, actor=args.actor)}
        elif action == "candidate-promote":
            result = promote_candidate(
                conn, args.candidate_key, unit_code=args.unit_code,
                reviewer=reviewer, reason=args.reason, actor=args.actor)
        elif action == "show":
            result = evidence_detail(conn, args.evidence_id)
        elif action == "review":
            rid = record_review(conn, args.evidence_id, args.decision, reviewer,
                                args.reason, args.replacement_evidence_id)
            result = {"status": "ok", "review_id": rid,
                      "latest_review": latest_review(conn, args.evidence_id)}
        elif action == "revise":
            result = revise_evidence(conn, args.evidence_id, quote=args.quote,
                                     reviewer=reviewer, reason=args.reason,
                                     actor=args.actor)
        elif action == "brief-versions":
            result = {"status": "ok", "research_id": args.research_id,
                      "versions": list_brief_versions(conn, args.research_id)}
        else:
            raise EvidenceStoreError("未知 evidence action")
    except (EvidenceStoreError, ReviewerIdentityError, ModelConfigError,
            OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    except Exception as exc:  # noqa: BLE001 — CLI 必须显式非零退出，不能静默/伪装成功
        print(json.dumps({"status": "error", "error": "%s: %s" % (type(exc).__name__, str(exc)[:500])},
                         ensure_ascii=False, indent=2))
        return 1
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if action == "extract" and result.get("status") not in ("succeeded", "partial"):
        return 1
    return 0


def cmd_research_workflow(args) -> int:
    if args.research_action == "pack":
        return cmd_research_pack(args)
    from .services.research_workflow import (ResearchWorkflowError, add_finding,
                                             build_brief, build_comparison,
                                             ensure_findings, history_research,
                                             review_comparison, show_research)

    settings, conn = _g2a_conn()
    try:
        if args.research_action == "task":
            from .services.research_task import run_research_task
            scope = json.loads(args.scope_json) if args.scope_json else {}
            groups = []
            for raw in (args.comparison_groups or []):
                value = json.loads(raw)
                groups.extend(value if isinstance(value, list) else [value])
            notes = json.loads(args.source_publication_notes) if args.source_publication_notes else {}
            result = run_research_task(
                conn, out_root=args.out, research_id=args.research_id,
                title=args.title, research_question=args.question,
                scope=scope, time_range=args.time_range,
                dimensions=args.dimensions or ["事实", "比较", "未知"],
                keywords=args.keywords, unit_codes=args.unit_codes,
                source_ids=args.source_ids,
                comparison_groups=groups,
                known_missing_years=args.known_missing_years,
                source_publication_notes=notes,
                reprint_unit_codes=args.reprint_units)
        elif args.research_action == "evidence-review":
            from .services.reviewer_identity import current_reviewer, require_reviewer
            from .services.research_task import ensure_evidence_review, set_evidence_review
            if args.review_action == "list":
                result = ensure_evidence_review(args.out, args.research_id, conn=conn)
            else:
                reviewer = current_reviewer()["reviewer"]
                if getattr(args, "reviewer", None):
                    reviewer = require_reviewer(args.reviewer)
                result = set_evidence_review(
                    args.out, args.research_id, evidence_id=args.evidence_id,
                    status=args.status, reviewer=reviewer, reason=args.reason or "",
                    conn=conn)
        elif args.research_action == "list":
            from .services.research_task import list_research
            result = list_research(args.out)
        elif args.research_action == "compare":
            if args.review_candidate:
                result = review_comparison(
                    conn, out_root=args.out, research_id=args.research_id,
                    candidate_id=args.review_candidate, status=args.review_status,
                    note=args.note or "", reviewer=args.reviewer or "")
            else:
                result = build_comparison(conn, out_root=args.out,
                                          research_id=args.research_id)
        elif args.research_action == "findings":
            if args.findings_action == "list":
                doc = ensure_findings(conn, out_root=args.out, research_id=args.research_id)
                result = {"status": "ok", "research_id": args.research_id,
                          "findings": doc["findings"]}
            else:
                result = add_finding(
                    conn, out_root=args.out, research_id=args.research_id,
                    finding_type=args.finding_type, statement=args.statement,
                    supporting_evidence_ids=args.evidence_ids or [],
                    confidence=args.confidence, reviewer=args.reviewer,
                    human_note=args.note or "", reasoning=args.reasoning,
                    uncertainty=args.uncertainty,
                    alternative_explanation=args.alternative)
        elif args.research_action == "brief":
            result = build_brief(conn, out_root=args.out, research_id=args.research_id)
        elif args.research_action == "show":
            from .services.research_task import task_summary
            result = task_summary(args.out, args.research_id)
        elif args.research_action == "history":
            result = history_research(conn, out_root=args.out, research_id=args.research_id)
        else:
            raise ResearchWorkflowError("未知 research action")
    except (ResearchWorkflowError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_research_pack(args) -> int:
    from .services.research import ResearchPackError, build_research_pack

    comparison_groups = None
    if args.comparison_groups:
        comparison_groups = []
        for raw in args.comparison_groups:
            try:
                value = json.loads(raw)
            except ValueError as exc:
                print(json.dumps({"status": "error", "error": "comparison-group 不是合法 JSON：%s" % exc},
                                 ensure_ascii=False, indent=2))
                return 2
            if isinstance(value, dict):
                value = [value]
            if not isinstance(value, list):
                print(json.dumps({"status": "error", "error": "comparison-group 必须是对象或数组"},
                                 ensure_ascii=False, indent=2))
                return 2
            comparison_groups.extend(value)
    publication_notes = None
    if args.source_publication_notes:
        try:
            publication_notes = json.loads(args.source_publication_notes)
        except ValueError as exc:
            print(json.dumps({"status": "error", "error": "source-publication-notes 不是合法 JSON：%s" % exc},
                             ensure_ascii=False, indent=2))
            return 2
        if not isinstance(publication_notes, dict):
            print(json.dumps({"status": "error", "error": "source-publication-notes 必须是对象"},
                             ensure_ascii=False, indent=2))
            return 2
    settings, conn = _g2a_conn()
    try:
        result = build_research_pack(
            conn, out_root=args.out, research_id=args.research_id,
            title=args.title, research_question=args.question,
            geography=args.geography, time_range=args.time_range,
            keywords=args.keywords, source_ids=args.source_ids,
            unit_codes=args.unit_codes,
            reprint_source_ids=args.reprint_sources,
            reprint_unit_codes=args.reprint_units,
            known_missing_years=args.known_missing_years,
            source_publication_notes=publication_notes,
            comparison_groups=comparison_groups)
    except ResearchPackError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "ok" else 1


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


def cmd_ai_synthesis(args) -> int:
    """Guardrailed real DeepSeek synthesis; requires explicit --confirm-paid."""
    from .db import connect
    from .services.ai_synthesis import SynthesisError, synthesize

    if not args.confirm_paid:
        print("AI synthesis 会发送真实资料并产生 API 费用；需显式 --confirm-paid。",
              file=sys.stderr)
        return 2
    if not os.environ.get("DEEPSEEK_API_KEY"):
        print("DEEPSEEK_API_KEY 未配置；未发起调用。", file=sys.stderr)
        return 2
    settings = load_settings()
    conn = connect(settings, autocommit=True)
    try:
        result = synthesize(conn, project_id=args.project_id, title=args.title,
                            actor=args.actor, report_id=args.report_id)
    except SynthesisError as exc:
        print("AI synthesis 失败：%s" % exc, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI must not leak a traceback
        print("AI synthesis 失败：%s" % exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


def cmd_web(args) -> int:
    from .web import serve
    return serve(host=args.host, port=args.port)


def cmd_backup(args) -> int:
    from .services.backup import create_backup, verify_backup
    from .config import load_settings
    try:
        result = create_backup(settings=load_settings(), out_dir=args.out,
                                storage_root=args.storage, projects_root=args.projects,
                                artifacts_root=args.artifacts, pg_bin=args.pg_bin,
                                audit_root=args.audit)
        verify_backup(args.out)
    except Exception as exc:  # noqa: BLE001
        print("备份失败：%s" % exc, file=sys.stderr)
        return 1
    print("备份完成：%s" % result["backup_dir"])
    print("数据库 SHA256：%s" % result["database_sha256"])
    print("文件 SHA256：%s" % result["files_sha256"])
    return 0


def cmd_verify_backup(args) -> int:
    from .services.backup import verify_backup
    try:
        result = verify_backup(args.backup)
    except Exception as exc:  # noqa: BLE001
        print("备份校验失败：%s" % exc, file=sys.stderr)
        return 1
    print("备份校验通过：%s" % args.backup)
    for check in result["checks"]:
        print("  %s %s" % (check["file"], check["sha256"][:16]))
    return 0


def cmd_restore(args) -> int:
    from .services.backup import restore_backup, verify_restore
    from .config import load_settings
    try:
        result = restore_backup(settings=load_settings(), backup_dir=args.backup,
                                 target_db=args.target_db, target_storage=args.target_storage,
                                 target_projects=args.target_projects,
                                 target_artifacts=args.target_artifacts, pg_bin=args.pg_bin,
                                 target_audit=args.target_audit)
        report = verify_restore(settings=load_settings(), target_db=args.target_db,
                                 target_storage=args.target_storage,
                                 target_projects=args.target_projects,
                                 target_artifacts=args.target_artifacts)
    except Exception as exc:  # noqa: BLE001
        print("恢复失败：%s" % exc, file=sys.stderr)
        return 1
    print("恢复完成：%s" % args.target_db)
    print("项目：%s" % ", ".join(report["projects"]) or "(none)")
    print("校验计数：%s" % report["counts"])
    return 0


def cmd_migrate(_args) -> int:
    from .migrations import MigrationError, apply_all

    settings = load_settings()
    # Safety gate: once the evidence-era schema exists, refuse to migrate when
    # preflight finds data that would make the target schema unsafe.
    try:
        from .db import connect
        from .services.migration_preflight import preflight
        gate = connect(settings, autocommit=True)
        try:
            exists = gate.execute(
                "SELECT to_regclass('public.schema_migrations')").fetchone()[0]
            if exists:
                result = preflight(gate)
                if not result.get("safe_to_migrate"):
                    print("迁移被 preflight 阻断：%s" % result.get("status"), file=sys.stderr)
                    return 1
                print("Preflight：PASS（%s）" % result.get("current_version"))
        finally:
            gate.close()
    except Exception as exc:  # noqa: BLE001 - fail closed for this gate
        print("Preflight 无法安全执行：%s" % exc, file=sys.stderr)
        return 1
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

    web = sub.add_parser("web", help="UNSHELTERED v1 Web 工作台")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8765)
    web.set_defaults(func=cmd_web)
    backup = sub.add_parser("backup", help="备份数据库、文件、解析产物与项目元数据")
    backup.add_argument("--out", required=True)
    backup.add_argument("--storage", default="managed_storage")
    backup.add_argument("--projects", default="data/projects")
    backup.add_argument("--artifacts", default="artifacts")
    backup.add_argument("--audit", default="data/ai_audit")
    backup.add_argument("--pg-bin", default=os.environ.get("PG_BIN"))
    backup.set_defaults(func=cmd_backup)
    verify = sub.add_parser("verify-backup", help="校验备份哈希与 manifest")
    verify.add_argument("--backup", required=True)
    verify.set_defaults(func=cmd_verify_backup)
    restore = sub.add_parser("restore", help="恢复到新数据库与新目录；拒绝覆盖源库")
    restore.add_argument("--backup", required=True)
    restore.add_argument("--target-db", required=True)
    restore.add_argument("--target-storage", required=True)
    restore.add_argument("--target-projects", required=True)
    restore.add_argument("--target-artifacts", required=True)
    restore.add_argument("--target-audit")
    restore.add_argument("--pg-bin", default=os.environ.get("PG_BIN"))
    restore.set_defaults(func=cmd_restore)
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

    rp = sub.add_parser("research-pack", help="B1：只读 Research Pack")
    rp.add_argument("--research-id", required=True)
    rp.add_argument("--out", default="data/research", help="研究输出根目录")
    rp.add_argument("--title")
    rp.add_argument("--question", dest="question")
    rp.add_argument("--geography")
    rp.add_argument("--time-range", help="YYYY-YYYY")
    rp.add_argument("--keyword", action="append", dest="keywords")
    rp.add_argument("--unit-code", action="append", dest="unit_codes")
    rp.add_argument("--source-id", action="append", dest="source_ids")
    rp.add_argument("--reprint-source", action="append", dest="reprint_sources")
    rp.add_argument("--reprint-unit", action="append", dest="reprint_units")
    rp.add_argument("--known-missing-year", action="append", type=int, dest="known_missing_years")
    rp.add_argument("--source-publication-notes", dest="source_publication_notes",
                    help="source_id → 发布日期说明的 JSON 对象")
    rp.add_argument("--comparison-group", action="append", dest="comparison_groups",
                    help="研究组配置 JSON（object 或 array）")
    rp.set_defaults(func=cmd_research_pack)

    research = sub.add_parser("research", help="B1：研究工作流")
    research_sub = research.add_subparsers(dest="research_action", required=True)
    rp_task = research_sub.add_parser("task", help="G2-C-03：完整研究任务编排")
    rp_task.add_argument("--research-id", required=True)
    rp_task.add_argument("--out", default="data/research")
    rp_task.add_argument("--title")
    rp_task.add_argument("--question", dest="question")
    rp_task.add_argument("--scope-json", default='{"geography":"甘南藏族自治州","level":"prefecture"}')
    rp_task.add_argument("--time-range", default="2022-2025")
    rp_task.add_argument("--dimension", action="append", dest="dimensions")
    rp_task.add_argument("--keyword", action="append", dest="keywords")
    rp_task.add_argument("--unit-code", action="append", dest="unit_codes")
    rp_task.add_argument("--source-id", action="append", dest="source_ids")
    rp_task.add_argument("--reprint-unit", action="append", dest="reprint_units")
    rp_task.add_argument("--known-missing-year", action="append", type=int, dest="known_missing_years")
    rp_task.add_argument("--source-publication-notes")
    rp_task.add_argument("--comparison-group", action="append", dest="comparison_groups")
    rp_task.set_defaults(func=cmd_research_workflow)

    rp_er = research_sub.add_parser("evidence-review", help="Evidence 审核 overlay（文件化）")
    rp_er.add_argument("--research-id")
    rp_er.add_argument("--out", default="data/research")
    er_sub = rp_er.add_subparsers(dest="review_action", required=True)
    er_list = er_sub.add_parser("list")
    er_list.add_argument("--research-id", required=True)
    er_list.add_argument("--out", default="data/research")
    er_list.set_defaults(func=cmd_research_workflow)
    er_dec = er_sub.add_parser("decide")
    er_dec.add_argument("--research-id", required=True)
    er_dec.add_argument("--out", default="data/research")
    er_dec.add_argument("--evidence-id", required=True)
    er_dec.add_argument("--status", required=True,
                        choices=["pending_review", "accepted", "rejected", "needs_revision"])
    er_dec.add_argument("--reviewer")
    er_dec.add_argument("--reason")
    er_dec.set_defaults(func=cmd_research_workflow)

    rp_list = research_sub.add_parser("list", help="列出研究任务")
    rp_list.add_argument("--out", default="data/research")
    rp_list.set_defaults(func=cmd_research_workflow)

    rp_pack = research_sub.add_parser("pack", help="生成 Research Pack")
    rp_pack.add_argument("--research-id", required=True)
    rp_pack.add_argument("--out", default="data/research")
    rp_pack.add_argument("--title")
    rp_pack.add_argument("--question", dest="question")
    rp_pack.add_argument("--geography")
    rp_pack.add_argument("--time-range")
    rp_pack.add_argument("--keyword", action="append", dest="keywords")
    rp_pack.add_argument("--unit-code", action="append", dest="unit_codes")
    rp_pack.add_argument("--source-id", action="append", dest="source_ids")
    rp_pack.add_argument("--reprint-source", action="append", dest="reprint_sources")
    rp_pack.add_argument("--reprint-unit", action="append", dest="reprint_units")
    rp_pack.add_argument("--known-missing-year", action="append", type=int, dest="known_missing_years")
    rp_pack.add_argument("--source-publication-notes", dest="source_publication_notes")
    rp_pack.add_argument("--comparison-group", action="append", dest="comparison_groups")
    rp_pack.set_defaults(func=cmd_research_workflow)

    rp_compare = research_sub.add_parser("compare", help="生成/复核跨来源比较")
    rp_compare.add_argument("--research-id", required=True)
    rp_compare.add_argument("--out", default="data/research")
    rp_compare.add_argument("--review-candidate")
    rp_compare.add_argument("--review-status", default="unresolved")
    rp_compare.add_argument("--note")
    rp_compare.add_argument("--reviewer")
    rp_compare.set_defaults(func=cmd_research_workflow)

    rp_find = research_sub.add_parser("findings", help="研究判断管理")
    rp_find.add_argument("--research-id")
    rp_find.add_argument("--out", default="data/research")
    rp_find_sub = rp_find.add_subparsers(dest="findings_action", required=True)
    rp_find_list = rp_find_sub.add_parser("list")
    rp_find_list.add_argument("--research-id", required=True)
    rp_find_list.add_argument("--out", default="data/research")
    rp_find_list.set_defaults(func=cmd_research_workflow)
    rp_find_add = rp_find_sub.add_parser("add")
    rp_find_add.add_argument("--research-id", required=True)
    rp_find_add.add_argument("--out", default="data/research")
    rp_find_add.add_argument("--type", required=True, dest="finding_type",
                             choices=["verified_fact", "inference", "unknown", "research_hypothesis"])
    rp_find_add.add_argument("--statement", required=True)
    rp_find_add.add_argument("--evidence-id", action="append", dest="evidence_ids")
    rp_find_add.add_argument("--confidence", default="medium")
    rp_find_add.add_argument("--reviewer")
    rp_find_add.add_argument("--note")
    rp_find_add.add_argument("--reasoning")
    rp_find_add.add_argument("--uncertainty")
    rp_find_add.add_argument("--alternative")
    rp_find_add.set_defaults(func=cmd_research_workflow)

    rp_brief = research_sub.add_parser("brief", help="生成 Research Brief")
    rp_brief.add_argument("--research-id", required=True)
    rp_brief.add_argument("--out", default="data/research")
    rp_brief.set_defaults(func=cmd_research_workflow)

    rp_show = research_sub.add_parser("show", help="查看研究状态")
    rp_show.add_argument("--research-id", required=True)
    rp_show.add_argument("--out", default="data/research")
    rp_show.set_defaults(func=cmd_research_workflow)

    rp_hist = research_sub.add_parser("history", help="查看研究历史")
    rp_hist.add_argument("--research-id", required=True)
    rp_hist.add_argument("--out", default="data/research")
    rp_hist.set_defaults(func=cmd_research_workflow)

    wb = sub.add_parser("workbench", help="G4：研究审核与成果审批工作台")
    wb_sub = wb.add_subparsers(dest="workbench_action", required=True)
    wb_id = wb_sub.add_parser("identity")
    wb_id.set_defaults(func=cmd_workbench)
    wb_q = wb_sub.add_parser("queue")
    wb_q.add_argument("--limit", type=int, default=50)
    wb_q.set_defaults(func=cmd_workbench)
    wb_s = wb_sub.add_parser("show")
    wb_s.add_argument("--evidence-id", required=True)
    wb_s.set_defaults(func=cmd_workbench)
    wb_d = wb_sub.add_parser("decide")
    wb_d.add_argument("--evidence-id", required=True)
    wb_d.add_argument("--decision", required=True,
                      choices=["accepted", "rejected", "needs_revision"])
    wb_d.add_argument("--reason", required=True)
    wb_d.add_argument("--replacement-evidence-id")
    wb_d.set_defaults(func=cmd_workbench)
    wb_r = wb_sub.add_parser("revise")
    wb_r.add_argument("--evidence-id", required=True)
    wb_r.add_argument("--quote", required=True)
    wb_r.add_argument("--reason", required=True)
    wb_r.set_defaults(func=cmd_workbench)
    wb_bl = wb_sub.add_parser("brief-list")
    wb_bl.add_argument("--research-id", required=True)
    wb_bl.set_defaults(func=cmd_workbench)
    wb_bs = wb_sub.add_parser("brief-show")
    wb_bs.add_argument("--research-id", required=True)
    wb_bs.add_argument("--version", type=int, required=True)
    wb_bs.set_defaults(func=cmd_workbench)
    wb_bd = wb_sub.add_parser("brief-decide")
    wb_bd.add_argument("--research-id", required=True)
    wb_bd.add_argument("--version", type=int, required=True)
    wb_bd.add_argument("--decision", required=True,
                       choices=["approved", "rejected", "changes_requested"])
    wb_bd.add_argument("--reason", required=True)
    wb_bd.add_argument("--out", default="data/research")
    wb_bd.set_defaults(func=cmd_workbench)
    wb_br = wb_sub.add_parser("brief-reviews")
    wb_br.add_argument("--research-id", required=True)
    wb_br.add_argument("--out", default="data/research")
    wb_br.set_defaults(func=cmd_workbench)

    evidence = sub.add_parser("evidence", help="G3：Evidence 数据库业务入口")
    evidence_sub = evidence.add_subparsers(dest="evidence_action", required=True)

    ev_extract = evidence_sub.add_parser("extract")
    ev_extract.add_argument("--document-id", required=True)
    ev_extract.add_argument("--project-id", default="cli")
    ev_extract.add_argument("--task-key")
    ev_extract.add_argument("--chunk-id", action="append", dest="chunk_ids")
    ev_extract.add_argument("--prompt-version-id")
    ev_extract.add_argument("--max-chunks", type=int)
    ev_extract.add_argument("--batch-size", type=int, default=8)
    ev_extract.add_argument("--actor", default="evidence-extractor")
    ev_extract.set_defaults(func=cmd_evidence)

    bu_list = evidence_sub.add_parser("budget-unknown-list")
    bu_list.set_defaults(func=cmd_evidence)
    bu_resolve = evidence_sub.add_parser("budget-unknown-resolve")
    bu_resolve.add_argument("--reservation-id", required=True)
    bu_resolve.add_argument("--action", choices=["consume_estimate", "release"], required=True)
    bu_resolve.add_argument("--actor", default="budget-operator")
    bu_resolve.set_defaults(func=cmd_evidence)

    au_inspect = evidence_sub.add_parser("audit-inspect")
    au_inspect.add_argument("--request-id", required=True)
    au_inspect.add_argument("--audit-dir", default="data/ai_audit")
    au_inspect.set_defaults(func=cmd_evidence)

    au_recover = evidence_sub.add_parser("audit-recover")
    au_recover.add_argument("--request-id", required=True)
    au_recover.add_argument("--audit-dir", default="data/ai_audit")
    au_recover.add_argument("--document-id")
    au_recover.add_argument("--chunk-id")
    au_recover.add_argument("--task-id")
    au_recover.add_argument("--dry-run", action="store_true")
    au_recover.add_argument("--refuse", action="store_true")
    au_recover.add_argument("--reason")
    au_recover.add_argument("--actor", default="audit-recovery-cli")
    au_recover.set_defaults(func=cmd_evidence)

    ec_list = evidence_sub.add_parser("candidate-list")
    ec_list.add_argument("--limit", type=int, default=50)
    ec_list.set_defaults(func=cmd_evidence)

    ec_persist = evidence_sub.add_parser("candidate-persist")
    ec_persist.add_argument("--result-file", required=True)
    ec_persist.add_argument("--actor", default="extractor")
    ec_persist.set_defaults(func=cmd_evidence)

    ec_promote = evidence_sub.add_parser("candidate-promote")
    ec_promote.add_argument("--candidate-key", required=True)
    ec_promote.add_argument("--unit-code", required=True)
    ec_promote.add_argument("--reviewer")
    ec_promote.add_argument("--reason", required=True)
    ec_promote.add_argument("--actor", default="evidence-store")
    ec_promote.set_defaults(func=cmd_evidence)

    ev_show = evidence_sub.add_parser("show")
    ev_show.add_argument("--evidence-id", required=True)
    ev_show.set_defaults(func=cmd_evidence)

    ev_review = evidence_sub.add_parser("review")
    ev_review.add_argument("--evidence-id", required=True)
    ev_review.add_argument("--decision", required=True,
                           choices=["accepted", "rejected", "needs_revision"])
    ev_review.add_argument("--reviewer")
    ev_review.add_argument("--reason", required=True)
    ev_review.add_argument("--replacement-evidence-id")
    ev_review.set_defaults(func=cmd_evidence)

    ev_revise = evidence_sub.add_parser("revise")
    ev_revise.add_argument("--evidence-id", required=True)
    ev_revise.add_argument("--quote", required=True)
    ev_revise.add_argument("--reviewer")
    ev_revise.add_argument("--reason", required=True)
    ev_revise.add_argument("--actor", default="evidence-store")
    ev_revise.set_defaults(func=cmd_evidence)

    ev_versions = evidence_sub.add_parser("brief-versions")
    ev_versions.add_argument("--research-id", required=True)
    ev_versions.set_defaults(func=cmd_evidence)

    verify = sub.add_parser("verify-blobs", help="G2-A：巡检已登记 Blob 的完整性")
    verify.add_argument("--storage")
    verify.set_defaults(func=cmd_g2a_verify_blobs)

    brief = sub.add_parser("brief", help="G2-A：Evidence Brief（带引用校验）")
    brief.add_argument("--query", required=True)
    brief.add_argument("--out", required=True)
    brief.add_argument("--limit", type=int, default=5)
    brief.set_defaults(func=cmd_g2a_brief)

    ai = sub.add_parser("ai", help="AI 研究生产")
    ai_sub = ai.add_subparsers(dest="ai_cmd", required=True)
    syn = ai_sub.add_parser("synthesize", help="用 DeepSeek 生成证据链接的研究综合报告")
    syn.add_argument("--project-id", required=True)
    syn.add_argument("--title", required=True)
    syn.add_argument("--actor", default="ai-synthesis")
    syn.add_argument("--report-id")
    syn.add_argument("--confirm-paid", action="store_true",
                     help="明确确认发送资料并产生真实 API 费用")
    syn.set_defaults(func=cmd_ai_synthesis)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print("配置错误：%s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
