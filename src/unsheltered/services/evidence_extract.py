"""G2-C-02A：AI Evidence 提取编排。

复用现有 Gateway / Ledger / Provider / model_calls / extraction_runs。
本轮不持久化提取候选（schema 无独立 candidate 表），只记录 extraction run 与
model call；候选作为结构化返回对象交给后续 C-02B。
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from ..audit import AuditStore
from ..budget import BudgetGuard
from ..gateway import Gateway
from ..serialization import json_safe
from ..ledger import Ledger
from ..limits import get_limiter
from ..modelconfig import ModelConfigError, load_holidays, load_models_config
from ..pricing import PriceTable
from ..providers import build_provider
from ..runtime_lock import RuntimeBusy, acquire_runtime_lock, release_runtime_lock
from ..transport import StdlibTransport
from .evidence_validate import validate_output, validation_summary

BUILTIN_PROMPT_VERSION = "evidence-extract-v2"
EXTRACT_CONFIG_VERSION = "ai-extract-config-v1"
AUTO_RETRY_ERROR_CODES = {"CONNECTION_ERROR", "RATE_LIMITED"}
BUILTIN_PROMPT = """你是资料证据提取器。只根据用户给出的 chunk 原文提取候选 Evidence。
不得编造、不得补全、不得返回 source/document/chunk/evidence/page/locator 等数据库字段。
返回严格 JSON，不要 Markdown：
{
  "status": "ok" | "insufficient",
  "items": [{
    "quote": "原文连续子串，1-200字符",
    "statement": "可核验的陈述，1-500字符",
    "evidence_type": "direct|derived|model_interpretation|uncertain",
    "temporal": {"text": "可选", "start_year": 可选整数, "end_year": 可选整数},
    "subjects": ["最多10个，每个<=80字符"],
    "uncertainty": "none|low|medium|high",
    "insufficient_reason": null
  }],
  "insufficient_reason": "status=insufficient 时必填"
}
如果没有足够证据，返回 status=insufficient，items 为空，不要强行编造。
direct 仅用于原文直接陈述；derived/model_interpretation/uncertain 不得伪装成 direct。"""


@dataclass(frozen=True)
class ExtractOptions:
    actor: str = "evidence-extractor"
    batch_size: int = 8
    max_chunks: Optional[int] = None
    retry_failed: bool = True
    provider_kind: str = "real"
    max_chunk_chars: int = 16000
    max_output_tokens: int = 4096
    persist_candidates: bool = False


def build_gateway(conn, *, actor: str = "evidence-extractor",
                  env: Optional[Dict[str, str]] = None,
                  config_path: str = "config/models.yaml",
                  transport=None, project_id: Optional[str] = None,
                  enable_budget: bool = True, audit_dir: Optional[str] = None) -> Gateway:
    """构造 DeepSeek Gateway；Key 缺失时抛 ModelConfigError，不联网。

    transport 仅供隔离测试注入 FakeTransport；生产默认 StdlibTransport。
    """
    cfg = load_models_config(config_path)
    active = cfg.resolve_active(env)
    provider_cfg = cfg.providers[active.provider]
    acquired_lock = False
    if transport is None:
        try:
            acquired_lock = acquire_runtime_lock()
        except RuntimeBusy as exc:
            raise ModelConfigError(str(exc)) from None
    try:
        provider = build_provider(cfg, transport or StdlibTransport(), env=env)
        model_spec = cfg.model(active.provider, active.model)
        prices = PriceTable.load(conn, provider.name, provider.model_name)
        budget = (BudgetGuard(conn, budget=cfg.budget, model=model_spec,
                              prices=prices, project_id=project_id, actor=actor)
                  if enable_budget else None)
        audit_path = audit_dir or os.environ.get("UNSHELTERED_AI_AUDIT_DIR")
        # 真实 Transport 默认必须落审计；测试注入 FakeTransport 时不隐式创建目录。
        if audit_path is None and transport is None:
            audit_path = "data/ai_audit"
        audit = AuditStore(audit_path) if audit_path else None
        limiter = (get_limiter("%s:%s" % (provider.name, provider.model_name),
                               provider_cfg.limits.max_concurrency,
                               provider_cfg.limits.qps)
                   if transport is None else None)
        gateway = Gateway(
            provider=provider,
            ledger=Ledger(conn),
            prices=prices,
            pricing=cfg.pricing,
            holidays=load_holidays(cfg.pricing.holidays_file),
            actor=actor,
            conn=conn,
            budget_guard=budget,
            audit=audit,
            limiter=limiter,
        )
    except Exception:
        if acquired_lock:
            release_runtime_lock()
        raise
    gateway.model_display_name = model_spec.display_name
    gateway.audit_dir = audit_path
    return gateway


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extraction_task_key(conn, *, project_id: str, document_id: str, model: str,
                        prompt_version: str, prompt_sha256: str,
                        max_chunks: Optional[int] = None,
                        max_chunk_chars: int = 16000,
                        max_output_tokens: int = 4096,
                        chunk_ids: Optional[Sequence[str]] = None,
                        config_version: str = EXTRACT_CONFIG_VERSION) -> str:
    """稳定任务键：项目/文档内容/模型/Prompt/配置/选择范围全部参与。"""
    row = conn.execute("SELECT file_sha256 FROM documents WHERE id=%s", (document_id,)).fetchone()
    if not row:
        raise ValueError("document 不存在：%s" % document_id)
    import json as _json
    payload = {
        "config_version": config_version,
        "project_id": project_id,
        "document_id": document_id,
        "document_fingerprint": row[0],
        "model": model,
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256,
        "max_chunks": max_chunks,
        "max_chunk_chars": max_chunk_chars,
        "max_output_tokens": max_output_tokens,
        "chunk_ids": sorted(str(x) for x in (chunk_ids or [])),
    }
    digest = _sha256(_json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return "ai_extract:%s" % digest[:48]


def build_extraction_task_key(conn, *, project_id: str, document_id: str,
                              gateway, prompt_version_id: Optional[str],
                              options: ExtractOptions,
                              chunk_ids: Optional[Sequence[str]] = None) -> str:
    prompt = _load_prompt(conn, prompt_version_id)
    return extraction_task_key(
        conn, project_id=project_id, document_id=document_id,
        model=gateway.model_name, prompt_version=prompt["version"],
        prompt_sha256=_sha256(prompt["body"]), max_chunks=options.max_chunks,
        max_chunk_chars=options.max_chunk_chars,
        max_output_tokens=options.max_output_tokens,
        chunk_ids=chunk_ids, config_version=EXTRACT_CONFIG_VERSION)


def _load_chunks(conn, document_id: str,
                 chunk_ids: Optional[Sequence[str]]) -> List[Dict[str, Any]]:
    if chunk_ids:
        rows = conn.execute(
            """SELECT c.id,c.document_id,c.ordinal,c.body,c.locator,c.page_start,c.page_end,
                      c.char_start,c.char_end,c.ranges,d.source_id,d.file_sha256
               FROM chunks c JOIN documents d ON d.id=c.document_id
               WHERE c.id = ANY(%s) ORDER BY c.ordinal""", (list(chunk_ids),)).fetchall()
        found = {str(r[0]) for r in rows}
        missing = [str(c) for c in chunk_ids if str(c) not in found]
        if missing:
            raise ValueError("chunk 不存在：%s" % ",".join(missing))
    else:
        rows = conn.execute(
            """SELECT c.id,c.document_id,c.ordinal,c.body,c.locator,c.page_start,c.page_end,
                      c.char_start,c.char_end,c.ranges,d.source_id,d.file_sha256
               FROM chunks c JOIN documents d ON d.id=c.document_id
               WHERE c.document_id=%s ORDER BY c.ordinal""", (document_id,)).fetchall()
    result = []
    for r in rows:
        if str(r[1]) != str(document_id):
            raise ValueError("chunk 不属于指定 document：%s" % r[0])
        result.append({
            "chunk_id": str(r[0]), "document_id": str(r[1]), "ordinal": r[2],
            "body": r[3], "locator": r[4], "page_start": r[5], "page_end": r[6],
            "char_start": r[7], "char_end": r[8], "ranges": r[9],
            "source_id": str(r[10]), "file_sha256": r[11],
        })
    return result


def _load_prompt(conn, prompt_version_id: Optional[str]) -> Dict[str, Any]:
    if not prompt_version_id:
        return {"prompt_version_id": None, "version": BUILTIN_PROMPT_VERSION,
                "body": BUILTIN_PROMPT,
                # 提取任务不需要思维链；显式关闭，避免默认 thinking 带来未计量输出。
                "params": {"thinking": {"type": "disabled"}}}
    row = conn.execute(
        """SELECT id, prompt_key, version, body, params, status
           FROM prompt_versions WHERE id=%s""", (prompt_version_id,)).fetchone()
    if row is None:
        raise ValueError("prompt_version 不存在：%s" % prompt_version_id)
    if row[5] != "active":
        raise ValueError("prompt_version 不是 active：%s（当前 %s）" % (prompt_version_id, row[5]))
    return {"prompt_version_id": str(row[0]), "version": "%s.v%s" % (row[1], row[2]),
            "body": row[3], "params": row[4] or {}}


def _messages(prompt: str, chunk: Dict[str, Any]) -> List[Dict[str, str]]:
    return [
        {"role": "system", "content": prompt},
        {"role": "user", "content": "chunk 原文：\n" + chunk["body"]},
    ]


def _candidate(extraction_run_id: str, chunk: Dict[str, Any], item: Dict[str, Any],
               gateway=None, prompt=None) -> Dict[str, Any]:
    # 稳定键：同一来源/同一 chunk/同一 quote+statement 在不同任务重试时不重复写入。
    prompt_sha = ((prompt or {}).get("sha256")
                  or _sha256((prompt or {}).get("body", "")))
    cid = "CAND-%s" % _sha256("%s|%s|%s|%s|%s|%s|%s|%s" % (
        chunk.get("file_sha256") or "", chunk["source_id"], chunk["chunk_id"],
        item["quote"], item["statement"], getattr(gateway, "model_name", ""),
        prompt_sha, EXTRACT_CONFIG_VERSION))[:20]
    return {
        "model": getattr(gateway, "model_name", None),
        "model_display_name": getattr(gateway, "model_display_name", None),
        "prompt_version": (prompt or {}).get("version"),
        "prompt_version_id": (prompt or {}).get("prompt_version_id"),
        "prompt_sha256": prompt_sha,
        "candidate_id": cid,
        "extraction_run_id": extraction_run_id,
        "chunk_id": chunk["chunk_id"],
        "document_id": chunk["document_id"],
        "source_id": chunk["source_id"],
        "file_sha256": chunk["file_sha256"],
        "locator": chunk["locator"],
        "page_start": chunk["page_start"],
        "page_end": chunk["page_end"],
        "char_start": chunk["char_start"],
        "char_end": chunk["char_end"],
        "ranges": chunk["ranges"],
        "quote": item["quote"],
        "statement": item["statement"],
        "evidence_type": item["evidence_type"],
        "temporal": item["temporal"],
        "subjects": item["subjects"],
        "uncertainty": item["uncertainty"],
        "stance": "supports" if item["evidence_type"] == "direct" else "context",
        "requires_human_review": True,
        "semantic_verification_required": True,
        "validation_status": "valid",
        "note": "确定性校验通过不等于语义核实；候选不是正式 Evidence。",
    }


def _call_once(gateway: Gateway, chunk: Dict[str, Any], prompt: Dict[str, Any],
               extraction_run_id: str, attempt: int, max_output_tokens: int = 4096,
               task_id: Optional[str] = None) -> Any:
    params = dict(prompt.get("params") or {})
    params.setdefault("response_format", {"type": "json_object"})
    params.setdefault("max_tokens", max_output_tokens)
    key = "evidence_extract:%s:%s:%s" % (extraction_run_id, chunk["chunk_id"], attempt)
    return gateway.call(
        _messages(prompt["body"], chunk),
        params=params,
        idempotency_key=key,
        idempotency_scope="evidence_extraction",
        trace_id=extraction_run_id,
        prompt_version_id=prompt.get("prompt_version_id"),
        prompt_sha256=_sha256(prompt["body"]),
        audit_metadata={
            "task_id": task_id,
            "extraction_run_id": extraction_run_id,
            "document_id": chunk.get("document_id"),
            "chunk_id": chunk.get("chunk_id"),
        },
    )


def _record_call(conn, *, extraction_run_id: str, call_order: int,
                 request_id: str, status: str, result_count: int,
                 error_class: Optional[str], chunk: Dict[str, Any]) -> None:
    conn.execute(
        """INSERT INTO extraction_run_calls
           (extraction_run_id, model_call_request_id, call_order, purpose,
            chunk_seq_start, chunk_seq_end, status, result_unit_count, error_class)
           VALUES (%s,%s,%s,'extract',%s,%s,%s,%s,%s)""",
        (extraction_run_id, request_id, call_order, chunk["ordinal"], chunk["ordinal"],
         status, result_count, error_class))


def _extract_impl(conn, gateway: Gateway, *, document_id: str,
                     prompt_version_id: Optional[str] = None,
                     chunk_ids: Optional[Sequence[str]] = None,
                     options: Optional[ExtractOptions] = None,
                     provider_kind: str = "real",
                     task_id: Optional[str] = None) -> Dict[str, Any]:
    """对文档的 chunks 执行 AI 候选 Evidence 提取。

    只持久化 extraction_run / extraction_run_calls / model_calls。
    候选不写入 knowledge_evidence（候选表等待 C-02B）。
    """
    opts = options or ExtractOptions(provider_kind=provider_kind)
    if not document_id:
        raise ValueError("document_id 不能为空")
    if not getattr(conn, "autocommit", False):
        raise ValueError("extract_evidence 需要 autocommit=True 的连接（Gateway 约束）")
    prompt = _load_prompt(conn, prompt_version_id)
    chunks = _load_chunks(conn, document_id, chunk_ids)
    if opts.max_chunks is not None:
        chunks = chunks[:max(0, opts.max_chunks)]
    if not chunks:
        raise ValueError("没有可提取的 chunk")
    if not (1 <= opts.batch_size <= 100):
        raise ValueError("batch_size 必须在 1–100")
    if opts.max_chunk_chars < 100:
        raise ValueError("max_chunk_chars 必须 >= 100")
    too_long = [c["chunk_id"] for c in chunks if len(c["body"] or "") > opts.max_chunk_chars]
    if too_long:
        raise ValueError("chunk 超过单 chunk 输入上限 %d：%s" % (opts.max_chunk_chars, ",".join(too_long[:5])))

    run_id = str(conn.execute(
        """INSERT INTO extraction_runs (document_id, prompt_version_id, status, created_by)
           VALUES (%s,%s,'running',%s) RETURNING id""",
        (document_id, prompt.get("prompt_version_id"), opts.actor)).fetchone()[0])

    candidates: List[Dict[str, Any]] = []
    calls: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    emitted = 0
    kept = 0
    succeeded = 0
    call_order = 0

    for batch_start in range(0, len(chunks), opts.batch_size):
        batch = chunks[batch_start:batch_start + opts.batch_size]
        for chunk in batch:
            call_order += 1
            result = _call_once(gateway, chunk, prompt, run_id, 0,
                                opts.max_output_tokens, task_id=task_id)
            # 局部重试只针对调用失败/未知，不重试已成功但校验失败的响应。
            error_code = (getattr(getattr(result, "error", None), "code", None).value
                          if getattr(getattr(result, "error", None), "code", None) is not None
                          else "")
            if (not result.ok and opts.retry_failed
                    and error_code in AUTO_RETRY_ERROR_CODES):
                call_order += 1
                result = _call_once(gateway, chunk, prompt, run_id, 1,
                                    opts.max_output_tokens, task_id=task_id)
            if not result.ok:
                error_class = (result.error.code.value if getattr(result, "error", None) else "ProviderError")
                status = "unknown" if result.status == "outcome_unknown" else "failed"
                _record_call(conn, extraction_run_id=run_id, call_order=call_order,
                             request_id=result.request_id, status=status,
                             result_count=0, error_class=error_class, chunk=chunk)
                calls.append({"chunk_id": chunk["chunk_id"], "status": status,
                              "error_class": error_class, "request_id": result.request_id,
                              "budget_estimated_usd": (str(result.budget_estimated_usd)
                                                       if getattr(result, "budget_estimated_usd", None) is not None else None),
                              "budget_status": getattr(result, "budget_status", None)})
                failures.append({"chunk_id": chunk["chunk_id"], "reason": error_class})
                continue

            validation = validate_output(result.completion.text, chunk["body"])
            emitted += validation["emitted"]
            if validation["status"] == "valid":
                kept += len(validation["candidates"])
                for item in validation["candidates"]:
                    candidates.append(_candidate(run_id, chunk, item, gateway, prompt))
                status = "succeeded"
                error_class = None
                succeeded += 1
                result_count = len(validation["candidates"])
            elif validation["status"] == "insufficient":
                status = "succeeded"
                error_class = None
                succeeded += 1
                result_count = 0
            else:
                status = "failed"
                error_class = "ValidationError"
                result_count = 0
                failures.append({"chunk_id": chunk["chunk_id"], "reason": "validation",
                                 "errors": validation["errors"]})
            _record_call(conn, extraction_run_id=run_id, call_order=call_order,
                         request_id=result.request_id, status=status,
                         result_count=result_count, error_class=error_class, chunk=chunk)
            gateway.mark_audit(
                result.request_id, "response_validated",
                validation_status=validation["status"],
                candidate_count=result_count,
                validation_errors=validation.get("errors") or [],
            )
            calls.append({"chunk_id": chunk["chunk_id"], "status": status,
                          "emitted": validation["emitted"],
                          "kept": len(validation["candidates"]),
                          "request_id": result.request_id,
                          "budget_estimated_usd": (str(result.budget_estimated_usd)
                                                   if getattr(result, "budget_estimated_usd", None) is not None else None),
                          "budget_status": getattr(result, "budget_status", None),
                          "validation": validation_summary(validation)})

    total_calls = len(calls)
    if succeeded == 0:
        run_status = "failed"
        error_class = "AllCallsFailed"
    elif succeeded < total_calls or kept == 0:
        run_status = "partial"
        error_class = None
    else:
        run_status = "succeeded"
        error_class = None
    conn.execute(
        """UPDATE extraction_runs
           SET status=%s, candidates_emitted=%s, candidates_kept=%s,
               calls_total=%s, calls_succeeded=%s, error_class=%s, finished_at=now()
           WHERE id=%s AND status='running'""",
        (run_status, emitted, kept, total_calls, succeeded, error_class, run_id))
    row = conn.execute(
        """SELECT status,candidates_emitted,candidates_kept,calls_total,calls_succeeded,
                  error_class,finished_at FROM extraction_runs WHERE id=%s""", (run_id,)).fetchone()
    usage_row = conn.execute(
        """SELECT coalesce(sum(total_tokens),0), coalesce(sum(cost_estimated),0),
                  min(cost_currency), min(price_version),
                  count(*) FILTER (WHERE status IN ('failed','outcome_unknown')),
                  count(*) FILTER (WHERE status='outcome_unknown'),
                  coalesce(sum(input_cache_hit_tokens),0),
                  coalesce(sum(input_cache_miss_tokens),0),
                  coalesce(sum(output_tokens),0)
           FROM model_calls WHERE trace_id=%s""", (run_id,)).fetchone()
    budget_rows = conn.execute(
        """SELECT br.scope, br.state, sum(br.amount_usd), sum(br.actual_usd)
           FROM budget_reservations br JOIN model_calls mc ON mc.request_id=br.request_id
           WHERE mc.trace_id=%s GROUP BY br.scope,br.state ORDER BY br.scope,br.state""",
        (run_id,)).fetchall()
    cost_summary = {
        "tokens_total": int(usage_row[0] or 0),
        "cache_hit_input_tokens": int(usage_row[6] or 0),
        "cache_miss_input_tokens": int(usage_row[7] or 0),
        "output_tokens": int(usage_row[8] or 0),
        "cost_estimated": str(usage_row[1] or 0),
        "currency": usage_row[2] or "USD",
        "price_version": usage_row[3] or "unknown",
        "cost_basis": "price_sheet_estimate_not_bill",
        "failed_calls": int(usage_row[4] or 0),
        "unconfirmed_calls": int(usage_row[5] or 0),
        "thinking_mode": ("disabled_by_prompt"
                          if ((prompt.get("params") or {}).get("thinking") or {}).get("type") == "disabled"
                          else "configured_or_default_by_prompt"),
        "thinking_tokens_status": ("not_applicable_when_disabled"
                                   if ((prompt.get("params") or {}).get("thinking") or {}).get("type") == "disabled"
                                   else "unverified_by_provider_usage"),
        "budget_reservations": [
            {"scope": r[0], "state": r[1], "reserved_usd": str(r[2] or 0),
             "actual_usd": str(r[3]) if r[3] is not None else None} for r in budget_rows],
    }
    return {
        "status": run_status,
        "extraction_run_id": run_id,
        "audit_dir": getattr(gateway, "audit_dir", None),
        "cost_summary": cost_summary,
        "document_id": document_id,
        "provider": gateway.provider_name,
        "model": gateway.model_name,
        "model_display_name": getattr(gateway, "model_display_name", gateway.model_name),
        "provider_kind": provider_kind,
        "prompt_version": prompt["version"],
        "prompt_version_id": prompt.get("prompt_version_id"),
        "candidates": candidates,
        "calls": calls,
        "failures": failures,
        "counts": {
            "chunks": len(chunks), "calls": total_calls, "succeeded": succeeded,
            "emitted": emitted, "kept": kept,
        },
        "extraction_run": {
            "status": row[0], "candidates_emitted": row[1],
            "candidates_kept": row[2], "calls_total": row[3],
            "calls_succeeded": row[4], "error_class": row[5],
            "finished_at": row[6].isoformat() if row[6] else None,
        },
        "persistence": {
            "extraction_run": "database",
            "model_calls": "database",
            "extraction_run_calls": "database",
            "candidates": "memory_only_pending_C02B",
            "formal_evidence": "not_written",
        },
        "limitations": [
            "候选未写入正式 Evidence；候选独立表等待 G2-C-02B/Migration 026。",
            "确定性校验不证明语义正确；所有候选 requires_human_review=True。",
            "本轮未实现 Page-level Evidence；page_start/page_end/locator 继承真实 Chunk。",
        ],
    }


def _task_get(conn, key):
    return conn.execute(
        """SELECT id,status,output,attempts,max_attempts,
                  coalesce(started_at,created_at) FROM task_runs
           WHERE idempotency_key=%s""", (key,)).fetchone()


def _output_has_unknown_call(output: Any) -> bool:
    if not isinstance(output, dict):
        return False
    return any((c or {}).get("status") in ("unknown", "outcome_unknown")
               for c in output.get("calls", []) or [])


def _task_start(conn, key, input_data, actor):
    row = _task_get(conn, key)
    if row:
        task_id, status, output, attempts, max_attempts, created_at = row
        if status in ("succeeded", "partial") and output:
            out = dict(output)
            out["idempotent"] = True
            out["task_id"] = str(task_id)
            return str(task_id), out
        if status == "needs_review":
            raise ValueError("AI 提取任务需要人工审计恢复：%s" % task_id)
        if status == "running":
            from datetime import datetime, timedelta, timezone
            started = created_at
            if started is None or started > datetime.now(timezone.utc) - timedelta(minutes=30):
                raise ValueError("AI 提取任务正在运行，请稍后查看：%s" % task_id)
            # 进程中断留下的 running 任务可能已扣费/响应未知：不得自动重跑。
            conn.execute(
                """UPDATE task_runs SET status='needs_review', finished_at=now(),
                       error_class='StaleTask',
                       error_message_redacted='stale running task requires audit recovery'
                   WHERE id=%s AND status='running'""", (task_id,))
            raise ValueError("AI 提取任务中断，已转 needs_review，需人工审计恢复：%s" % task_id)
        if status == "failed" and output and _output_has_unknown_call(output):
            conn.execute(
                """UPDATE task_runs SET status='needs_review',
                       error_class='UnknownOutcomeRequiresReview',
                       error_message_redacted='unknown outcome requires audit recovery'
                   WHERE id=%s AND status='failed'""", (task_id,))
            raise ValueError("AI 提取任务存在 outcome_unknown，禁止自动重试：%s" % task_id)
        if attempts >= max_attempts:
            raise ValueError("AI 提取任务重试次数已达上限：%s" % task_id)
        conn.execute(
            """UPDATE task_runs SET status='running', attempts=attempts+1,
                   started_at=now(), finished_at=NULL, error_class=NULL,
                   error_message_redacted=NULL, heartbeat_at=now() WHERE id=%s""",
            (task_id,))
        return str(task_id), None
    try:
        task_id = str(conn.execute(
            """INSERT INTO task_runs (task_type,status,idempotency_key,input,created_by,
                                      started_at,heartbeat_at)
               VALUES ('extract','running',%s,%s::jsonb,%s,now(),now()) RETURNING id""",
            (key, json.dumps(input_data, ensure_ascii=False), actor)).fetchone()[0])
    except Exception:
        # 并发同 key：唯一约束竞态。重新读取已有任务，按幂等语义处理。
        if _task_get(conn, key):
            return _task_start(conn, key, input_data, actor)
        raise
    return task_id, None


def _task_finish(conn, task_id, status, output=None, error_class=None, error_message=None):
    conn.execute(
        """UPDATE task_runs SET status=%s, output=%s::jsonb, error_class=%s,
               error_message_redacted=%s, finished_at=now(), heartbeat_at=now()
           WHERE id=%s""",
        (status, json.dumps(json_safe(output), ensure_ascii=False) if output is not None else None,
         error_class, (error_message or "")[:800], task_id))


def extract_evidence(conn, gateway: Gateway, *, document_id: str,
                     prompt_version_id: Optional[str] = None,
                     chunk_ids: Optional[Sequence[str]] = None,
                     options: Optional[ExtractOptions] = None,
                     provider_kind: str = "real",
                     task_key: Optional[str] = None) -> Dict[str, Any]:
    """AI-1 包装：稳定 task key + 候选持久化 + 任务状态。

    无 task_key 时保持原有行为。task_key 有值时：
    - succeeded/partial 重复提交返回已有输出，不发请求、不重复候选；
    - running 明确拒绝；
    - failed 可在 max_attempts 内重新运行。
    """
    opts = options or ExtractOptions(provider_kind=provider_kind)
    task_id = None
    if task_key:
        existing = None
        task_id, existing = _task_start(conn, task_key, {
            "document_id": document_id, "chunk_ids": list(chunk_ids or []),
            "prompt_version_id": prompt_version_id, "actor": opts.actor,
            "model": gateway.model_name,
        }, opts.actor)
        if existing is not None:
            return existing
    try:
        result = _extract_impl(conn, gateway, document_id=document_id,
                               prompt_version_id=prompt_version_id, chunk_ids=chunk_ids,
                               options=opts, provider_kind=provider_kind, task_id=task_id)
        if opts.persist_candidates:
            from .evidence_store import persist_candidates
            result["candidate_db_ids"] = persist_candidates(conn, result, actor=opts.actor)
            for call in result.get("calls", []):
                if call.get("status") == "succeeded":
                    gateway.mark_audit(call["request_id"], "completed",
                                       candidate_db_ids=result.get("candidate_db_ids") or [])
        if task_id:
            result["task_id"] = task_id
            result["task_key"] = task_key
            status = result.get("status")
            task_status = "succeeded" if status == "succeeded" else ("partial" if status == "partial" else "failed")
            _task_finish(conn, task_id, task_status, result,
                         None if task_status != "failed" else result.get("extraction_run", {}).get("error_class"),
                         None)
        return result
    except Exception as exc:
        if task_id:
            # 异常可能发生在请求已发出/候选已部分写入之后：不得自动重跑，交人工审计。
            _task_finish(conn, task_id, "needs_review", None,
                         "ExtractionError", "%s: %s" % (type(exc).__name__, str(exc)[:400]))
        raise


def _existing_recovery(conn, request_id: str):
    return conn.execute(
        """SELECT entity_id, detail FROM audit_log
           WHERE action='ai.extract.recover'
             AND detail->>'request_id'=%s
           ORDER BY at DESC LIMIT 1""", (request_id,)).fetchone()


def _recovery_result(conn, request_id, recovery_run_id, task_id,
                     candidates=None, inserted=None, existing=None):
    from ..audit import AuditStore  # noqa: F401
    task_status = None
    if task_id:
        row = conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()
        task_status = row[0] if row else None
    run_status = conn.execute("SELECT status FROM extraction_runs WHERE id=%s",
                              (recovery_run_id,)).fetchone()
    budget_rows = conn.execute(
        """SELECT state, count(*) FROM budget_reservations
           WHERE request_id=%s GROUP BY state""", (request_id,)).fetchall()
    return {"status": "recovered", "extraction_run_id": str(recovery_run_id),
            "source_extraction_run_id": None, "candidates": candidates or [],
            "candidate_db_ids": inserted or [], "existing_candidate_db_ids": existing or [],
            "inserted_count": len(inserted or []), "existing_count": len(existing or []),
            "run_status": run_status[0] if run_status else None,
            "task_status": task_status,
            "budget_states": {r[0]: r[1] for r in budget_rows}}


def recover_candidates_from_audit(conn, *, audit_dir: str, request_id: str,
                                  document_id: Optional[str] = None,
                                  chunk_id: Optional[str] = None,
                                  extraction_run_id: Optional[str] = None,
                                  prompt_version_id: Optional[str] = None,
                                  task_id: Optional[str] = None,
                                  actor: str = "audit-recovery",
                                  dry_run: bool = False) -> Dict[str, Any]:
    """从审计恢复候选并联动 recovery run/task；绝不调用模型。

    DB 写入（run/candidate/task/audit_log）在同一事务；审计文件 mark 在提交后，
    这是跨文件/DB 的最终一致设计，不声称跨存储原子事务。
    """
    from types import SimpleNamespace
    from ..audit import AuditError, AuditStore
    from .evidence_store import persist_candidates

    audit = AuditStore(audit_dir)
    record = audit.load(request_id)
    recoverable = ("response_persisted", "response_validated", "processed", "completed")
    if record.get("status") not in recoverable:
        raise ValueError("审计状态不可恢复")
    document_id = document_id or record.get("document_id")
    chunk_id = chunk_id or record.get("chunk_id")
    task_id = task_id or record.get("task_id")
    source_run_id = extraction_run_id or record.get("extraction_run_id") or record.get("trace_id")
    if not source_run_id:
        raise ValueError("审计缺少 extraction_run_id/trace_id")
    # 已有恢复记录：直接幂等返回，不再创建 run/candidate。
    prior = _existing_recovery(conn, request_id)
    if prior:
        rid = str(prior[0])
        existing = [str(r[0]) for r in conn.execute(
            "SELECT id FROM extraction_candidates WHERE extraction_run_id=%s",
            (rid,)).fetchall()]
        return _recovery_result(conn, request_id, rid, task_id, existing=existing)
    # 恢复不得绕过模型身份/计量校验。
    request_model = record.get("model")
    response_model = record.get("response_model")
    if response_model and request_model and response_model != request_model:
        return {"status": "refused", "reason": "MODEL_IDENTITY_MISMATCH",
                "request_model": request_model, "response_model": response_model}
    if record.get("usage") is None:
        return {"status": "refused", "reason": "USAGE_UNAVAILABLE"}
    source = conn.execute(
        """SELECT calls_total FROM extraction_runs WHERE id=%s""",
        (source_run_id,)).fetchone()
    source_call_count = int(source[0]) if source else 0
    unknown_calls = 0
    if source:
        unknown_calls = conn.execute(
            """SELECT count(*) FROM model_calls mc
               JOIN extraction_run_calls erc ON erc.model_call_request_id=mc.request_id
               WHERE erc.extraction_run_id=%s AND mc.status='outcome_unknown'""",
            (source_run_id,)).fetchone()[0]
    # completed 审计可能已有候选：只做任务/状态结案，不创建新 run。
    if record.get("status") == "completed" and document_id and chunk_id:
        existing = [str(r[0]) for r in conn.execute(
            """SELECT id FROM extraction_candidates
               WHERE document_id=%s AND chunk_id=%s""",
            (document_id, chunk_id)).fetchall()]
        if existing:
            safe = source_call_count <= 1 and unknown_calls == 0
            if dry_run:
                return {"status": "would_reconcile", "task_id": task_id,
                        "existing_candidate_db_ids": existing,
                        "safe_success": safe, "dry_run": True}
            with conn.transaction():
                if safe:
                    conn.execute(
                        """UPDATE extraction_runs SET status='succeeded',
                               candidates_kept=greatest(candidates_kept,1),
                               candidates_emitted=greatest(candidates_emitted,1),
                               finished_at=coalesce(finished_at,now()), error_class=NULL
                           WHERE id=%s AND status IN ('running','failed','partial')""",
                        (source_run_id,))
                    if task_id:
                        conn.execute(
                            """UPDATE task_runs SET status='succeeded', error_class=NULL,
                                   error_message_redacted=NULL, output=%s::jsonb,
                                   finished_at=now(), heartbeat_at=now()
                               WHERE id=%s AND status IN ('running','failed','needs_review')""",
                            (json.dumps({"status": "succeeded", "reconciled": True,
                                         "extraction_run_id": source_run_id,
                                         "request_id": request_id,
                                         "candidate_db_ids": existing}, ensure_ascii=False),
                             task_id))
                else:
                    if task_id:
                        conn.execute(
                            """UPDATE task_runs SET status='needs_review',
                                   error_class='RecoveryIncomplete',
                                   error_message_redacted='completed audit requires review',
                                   finished_at=now() WHERE id=%s""", (task_id,))
                conn.execute(
                    """INSERT INTO audit_log (actor,action,entity,entity_id,detail)
                       VALUES (%s,'ai.extract.recover','model_calls',%s,%s)""",
                    (actor, request_id, json.dumps({
                        "request_id": request_id, "task_id": task_id,
                        "mode": "completed_reconcile", "candidate_count": len(existing),
                        "safe_success": safe}, ensure_ascii=False)))
            try:
                audit.mark(request_id, "processed", recovered_run_id=source_run_id,
                           recovered_task_status=("succeeded" if safe else "needs_review"))
            except AuditError as exc:
                return {"status": "db_committed_audit_mark_failed",
                        "extraction_run_id": source_run_id, "task_status":
                        ("succeeded" if safe else "needs_review"),
                        "audit_mark_error": str(exc)}
            return _recovery_result(conn, request_id, source_run_id, task_id,
                                    inserted=existing)
    raw = record.get("raw_response")
    if not isinstance(raw, str):
        return {"status": "refused", "reason": "RAW_RESPONSE_UNAVAILABLE"}
    document_id = document_id or record.get("document_id")
    chunk_id = chunk_id or record.get("chunk_id")
    if not document_id or not chunk_id:
        raise ValueError("审计/参数缺少 document_id 或 chunk_id")
    chunk = _load_chunks(conn, document_id, [chunk_id])[0]
    validation = validate_output(raw, chunk["body"])
    if validation["status"] != "valid":
        return {"status": "invalid", "validation": validation, "candidates": []}
    prompt = {"version": record.get("prompt_version_id") or "audit-recovered",
              "prompt_version_id": record.get("prompt_version_id"),
              "sha256": record.get("prompt_sha256"), "body": ""}
    fake = SimpleNamespace(model_name=record.get("model"),
                           model_display_name=record.get("model"))
    # 先查已有候选，再插入；existing 不包含本次新插入。
    candidate_keys = [_candidate("DRY", chunk, item, fake, prompt)["candidate_id"]
                      for item in validation["candidates"]]
    existing = [str(r[0]) for r in conn.execute(
        "SELECT id FROM extraction_candidates WHERE candidate_key = ANY(%s)",
        (candidate_keys,)).fetchall()]
    if dry_run:
        return {"status": "would_recover", "source_run_id": source_run_id,
                "candidate_keys": candidate_keys,
                "existing_candidate_db_ids": existing,
                "task_id": task_id, "dry_run": True}
    recovery_run_id = None
    try:
        with conn.transaction():
            recovery_run_id = str(conn.execute(
                """INSERT INTO extraction_runs
                   (document_id, prompt_version_id, status, created_by)
                   VALUES (%s,%s,'running','audit-recovery') RETURNING id""",
                (document_id, prompt_version_id or record.get("prompt_version_id"))).fetchone()[0])
            candidates = [_candidate(recovery_run_id, chunk, item, fake, prompt)
                          for item in validation["candidates"]]
            ids = persist_candidates(conn, {"candidates": candidates}, actor=actor)
            safe_success = (source_call_count <= 1 and unknown_calls == 0
                            and len(candidates) >= 1)
            run_status = "succeeded" if safe_success else "partial"
            conn.execute(
                """UPDATE extraction_runs
                   SET status=%s, candidates_emitted=%s, candidates_kept=%s,
                       calls_total=1, calls_succeeded=1, finished_at=now(),
                       error_class=%s WHERE id=%s""",
                (run_status, len(candidates), len(candidates),
                 None if run_status == "succeeded" else "RecoveryIncomplete",
                 recovery_run_id))
            task_status = None
            if task_id:
                task_row = conn.execute("SELECT status FROM task_runs WHERE id=%s",
                                        (task_id,)).fetchone()
                if task_row and task_row[0] not in ("succeeded", "partial", "canceled"):
                    task_status = "succeeded" if safe_success else "needs_review"
                    conn.execute(
                        """UPDATE task_runs SET status=%s, output=%s::jsonb,
                               error_class=%s, error_message_redacted=%s,
                               finished_at=now(), heartbeat_at=now() WHERE id=%s""",
                        (task_status, json.dumps(json_safe({
                            "status": task_status, "recovered": True,
                            "extraction_run_id": recovery_run_id,
                            "source_extraction_run_id": source_run_id,
                            "request_id": request_id,
                            "candidate_db_ids": ids,
                            "existing_candidate_db_ids": existing,
                            "audit_dir": audit_dir}), ensure_ascii=False),
                         None if task_status == "succeeded" else "RecoveryIncomplete",
                         None if task_status == "succeeded" else "recovery did not validate all calls",
                         task_id))
                elif task_row:
                    task_status = task_row[0]
            conn.execute(
                """INSERT INTO audit_log (actor,action,entity,entity_id,detail)
                   VALUES (%s,'ai.extract.recover','extraction_runs',%s,%s)""",
                (actor, recovery_run_id, json.dumps({
                    "request_id": request_id, "task_id": task_id,
                    "source_run_id": source_run_id,
                    "recovery_run_id": recovery_run_id,
                    "candidate_count": len(candidates), "inserted": len(ids),
                    "existing": len(existing), "run_status": run_status,
                    "task_status": task_status, "unknown_calls": unknown_calls,
                }, ensure_ascii=False)))
    except Exception:
        # transaction 已回滚；不得留下 recovery run/candidate/task/audit_log 半提交。
        raise
    try:
        audit.mark(request_id, "processed", recovered_run_id=recovery_run_id,
                   recovered_source_run_id=source_run_id,
                   recovered_candidate_count=len(candidates),
                   recovered_inserted=len(ids), recovered_existing=len(existing),
                   recovered_task_status=task_status)
    except AuditError as exc:
        return {"status": "db_committed_audit_mark_failed",
                "extraction_run_id": recovery_run_id,
                "task_status": task_status, "audit_mark_error": str(exc)}
    return {"status": "recovered", "extraction_run_id": recovery_run_id,
            "source_extraction_run_id": source_run_id,
            "candidates": candidates, "candidate_db_ids": ids,
            "existing_candidate_db_ids": existing,
            "inserted_count": len(ids), "existing_count": len(existing),
            "run_status": run_status, "task_status": task_status,
            "budget_states": {r[0]: r[1] for r in conn.execute(
                """SELECT state, count(*) FROM budget_reservations
                   WHERE request_id=%s GROUP BY state""", (request_id,)).fetchall()}}
