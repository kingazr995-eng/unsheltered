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

from ..gateway import Gateway
from ..ledger import Ledger
from ..modelconfig import ModelConfigError, load_holidays, load_models_config
from ..pricing import PriceTable
from ..providers import build_provider
from ..transport import StdlibTransport
from .evidence_validate import validate_output, validation_summary

BUILTIN_PROMPT_VERSION = "evidence-extract-v1"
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


def build_gateway(conn, *, actor: str = "evidence-extractor",
                  env: Optional[Dict[str, str]] = None,
                  config_path: str = "config/models.yaml") -> Gateway:
    """构造真实 DeepSeek Gateway；Key 缺失时抛 ModelConfigError，不联网。"""
    cfg = load_models_config(config_path)
    provider = build_provider(cfg, StdlibTransport(), env=env)
    return Gateway(
        provider=provider,
        ledger=Ledger(conn),
        prices=PriceTable.load(conn, provider.name, provider.model_name),
        pricing=cfg.pricing,
        holidays=load_holidays(cfg.pricing.holidays_file),
        actor=actor,
        conn=conn,
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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
                "body": BUILTIN_PROMPT, "params": {}}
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


def _candidate(extraction_run_id: str, chunk: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
    cid = "CAND-%s" % _sha256("%s|%s|%s" % (extraction_run_id, chunk["chunk_id"], item["quote"]))[:20]
    return {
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
               extraction_run_id: str, attempt: int) -> Any:
    params = dict(prompt.get("params") or {})
    params.setdefault("response_format", {"type": "json_object"})
    key = "evidence_extract:%s:%s:%s" % (extraction_run_id, chunk["chunk_id"], attempt)
    return gateway.call(
        _messages(prompt["body"], chunk),
        params=params,
        idempotency_key=key,
        idempotency_scope="evidence_extraction",
        prompt_version_id=prompt.get("prompt_version_id"),
        prompt_sha256=_sha256(prompt["body"]),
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


def extract_evidence(conn, gateway: Gateway, *, document_id: str,
                     prompt_version_id: Optional[str] = None,
                     chunk_ids: Optional[Sequence[str]] = None,
                     options: Optional[ExtractOptions] = None,
                     provider_kind: str = "real") -> Dict[str, Any]:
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
            result = _call_once(gateway, chunk, prompt, run_id, 0)
            # 局部重试只针对调用失败/未知，不重试已成功但校验失败的响应。
            if not result.ok and opts.retry_failed:
                call_order += 1
                result = _call_once(gateway, chunk, prompt, run_id, 1)
            if not result.ok:
                error_class = (result.error.code.value if getattr(result, "error", None) else "ProviderError")
                status = "unknown" if result.status == "outcome_unknown" else "failed"
                _record_call(conn, extraction_run_id=run_id, call_order=call_order,
                             request_id=result.request_id, status=status,
                             result_count=0, error_class=error_class, chunk=chunk)
                calls.append({"chunk_id": chunk["chunk_id"], "status": status,
                              "error_class": error_class, "request_id": result.request_id})
                failures.append({"chunk_id": chunk["chunk_id"], "reason": error_class})
                continue

            validation = validate_output(result.completion.text, chunk["body"])
            emitted += validation["emitted"]
            if validation["status"] == "valid":
                kept += len(validation["candidates"])
                for item in validation["candidates"]:
                    candidates.append(_candidate(run_id, chunk, item))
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
            calls.append({"chunk_id": chunk["chunk_id"], "status": status,
                          "emitted": validation["emitted"],
                          "kept": len(validation["candidates"]),
                          "request_id": result.request_id,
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
    return {
        "status": run_status,
        "extraction_run_id": run_id,
        "document_id": document_id,
        "provider": gateway.provider_name,
        "model": gateway.model_name,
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
