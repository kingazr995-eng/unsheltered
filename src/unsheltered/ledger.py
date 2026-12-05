"""Usage Ledger：model_calls（逻辑调用）+ model_attempts（物理请求）。

三条硬规则：
1. 发请求**之前**先写 in_flight（崩溃也能看到发生过什么）；
2. 终态只能从 in_flight 转入一次，之后不可改（数据库触发器兜底，这里不重复造）；
3. UPDATE 影响 0 行**不算成功** —— 说明记录不存在或已是终态，必须报错。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Optional

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

from .errors import ProviderError
from .providers.base import Usage
from .pricing import CostEstimate


class LedgerError(RuntimeError):
    """账本写入失败。消息里只有操作名与原因，不含请求内容。"""


class Ledger:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    # ---------------------------------------------------------------- 写

    def start_call(
        self,
        request_id: str,
        provider: str,
        model: str,
        actor: str,
        params: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        prompt_version_id: Optional[str] = None,
        prompt_sha256: Optional[str] = None,
        idempotency_scope: Optional[str] = None,
        request_fingerprint: Optional[str] = None,
    ) -> str:
        """写入 in_flight 记录。必须在发送请求之前调用并被提交。"""
        try:
            self._conn.execute(
                """
                INSERT INTO model_calls
                    (request_id, provider, model, status, actor, params,
                     trace_id, idempotency_key, idempotency_scope, request_fingerprint,
                     prompt_version_id, prompt_sha256)
                VALUES (%s, %s, %s, 'in_flight', %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
                """,
                (request_id, provider, model, actor,
                 json.dumps(params or {}, ensure_ascii=False),
                 trace_id, idempotency_key, idempotency_scope, request_fingerprint,
                 prompt_version_id, prompt_sha256),
            )
        except Exception as exc:  # noqa: BLE001 - 统一转成 LedgerError
            raise LedgerError("写入 in_flight 失败：%s" % _reason(exc)) from None
        return request_id

    def record_attempt(
        self,
        request_id: str,
        attempt_no: int,
        status: str,
        http_status: Optional[int] = None,
        latency_ms: Optional[int] = None,
        error_class: Optional[str] = None,
        retryable: bool = False,
        backoff_ms: Optional[int] = None,
    ) -> int:
        """记录一次物理请求，返回系统生成的 attempt_id。status ∈ success/failed/unknown。"""
        if status not in ("success", "failed", "unknown"):
            raise LedgerError("非法的 attempt 状态：%s" % status)
        try:
            attempt_id = self._conn.execute(
                """
                INSERT INTO model_attempts
                    (request_id, attempt_no, status, http_status, latency_ms,
                     error_class, retryable, backoff_ms, finished_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                RETURNING id
                """,
                (request_id, attempt_no, status, http_status, latency_ms,
                 error_class, retryable, backoff_ms),
            ).fetchone()[0]
        except Exception as exc:  # noqa: BLE001
            raise LedgerError("写入 attempt 失败：%s" % _reason(exc)) from None
        return attempt_id

    def finish_success(
        self,
        request_id: str,
        usage: Usage,
        cost: CostEstimate,
        latency_ms: int,
        http_status: int = 200,
        attempt_count: int = 1,
    ) -> None:
        self._update_one(
            """
            UPDATE model_calls SET
                status = 'success',
                finished_at = now(),
                input_cache_hit_tokens = %s,
                input_cache_miss_tokens = %s,
                output_tokens = %s,
                total_tokens = %s,
                cost_estimated = %s,
                cost_currency = %s,
                cost_basis = 'price_sheet',
                price_version = %s,
                latency_ms = %s,
                http_status = %s,
                attempt_count = %s
            WHERE request_id = %s AND status = 'in_flight'
            """,
            (usage.cache_hit_input, usage.cache_miss_input, usage.output, usage.total,
             cost.amount, cost.currency, cost.price_version,
             latency_ms, http_status, attempt_count, request_id),
            "结束调用（success）",
        )

    def finish_failed(
        self, request_id: str, error: ProviderError, latency_ms: int, attempt_count: int = 1
    ) -> None:
        fields = error.to_ledger_fields()
        self._update_one(
            """
            UPDATE model_calls SET
                status = 'failed', finished_at = now(), latency_ms = %s,
                http_status = %s, attempt_count = %s,
                error_class = %s, error_code = %s, error_message_redacted = %s
            WHERE request_id = %s AND status = 'in_flight'
            """,
            (latency_ms, error.http_status, attempt_count,
             fields["error_class"], fields["error_code"], fields["error_message_redacted"],
             request_id),
            "结束调用（failed）",
        )

    def finish_budget_blocked(self, request_id: str, message: str) -> None:
        """预算不足，供应商请求从未发出；这不是 provider 失败。"""
        self._update_one(
            """UPDATE model_calls SET status='budget_blocked', finished_at=now(),
                   error_class='BUDGET_EXCEEDED', error_code='budget_exceeded',
                   error_message_redacted=%s
               WHERE request_id=%s AND status='in_flight'""",
            (message[:300], request_id), "结束调用（budget_blocked）")

    def finish_unknown(
        self, request_id: str, error: ProviderError, latency_ms: int, attempt_count: int = 1
    ) -> None:
        """结果未知：既不是成功也不是普通失败，必须单独标记。"""
        fields = error.to_ledger_fields()
        self._update_one(
            """
            UPDATE model_calls SET
                status = 'outcome_unknown', finished_at = now(), latency_ms = %s,
                http_status = %s, attempt_count = %s,
                error_class = %s, error_code = %s, error_message_redacted = %s
            WHERE request_id = %s AND status = 'in_flight'
            """,
            (latency_ms, error.http_status, attempt_count,
             fields["error_class"], fields["error_code"], fields["error_message_redacted"],
             request_id),
            "结束调用（outcome_unknown）",
        )


    def claim_call(
        self,
        request_id: str,
        provider: str,
        model: str,
        actor: str,
        params: Optional[Dict[str, Any]],
        idempotency_scope: str,
        idempotency_key: str,
        request_fingerprint: str,
        trace_id: Optional[str] = None,
        prompt_version_id: Optional[str] = None,
        prompt_sha256: Optional[str] = None,
    ):
        """以幂等键抢占执行权。

        返回 None 表示抢到（已写入 in_flight，可以发请求）；
        否则返回已存在的调用（ExistingCall），由上层按命中语义处理。

        并发安全完全依赖数据库唯一约束：
        `ON CONFLICT DO NOTHING` 会让第二个写入者阻塞到第一个事务提交，
        然后拿到 0 行 —— 不需要任何进程内锁。
        """
        from .idempotency import ExistingCall

        try:
            row = self._conn.execute(
                """
                INSERT INTO model_calls
                    (request_id, provider, model, status, actor, params,
                     trace_id, idempotency_key, idempotency_scope, request_fingerprint,
                     prompt_version_id, prompt_sha256)
                VALUES (%s, %s, %s, 'in_flight', %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (idempotency_scope, idempotency_key) DO NOTHING
                RETURNING request_id
                """,
                (request_id, provider, model, actor,
                 json.dumps(params or {}, ensure_ascii=False),
                 trace_id, idempotency_key, idempotency_scope, request_fingerprint,
                 prompt_version_id, prompt_sha256),
            ).fetchone()
        except Exception as exc:  # noqa: BLE001
            raise LedgerError("幂等抢占失败：%s" % _reason(exc)) from None

        if row is not None:
            return None

        existing = self._conn.execute(
            """
            SELECT request_id, status, request_fingerprint, started_at,
                   cost_estimated, cost_currency, price_version, latency_ms
            FROM model_calls
            WHERE idempotency_scope = %s AND idempotency_key = %s
            """,
            (idempotency_scope, idempotency_key),
        ).fetchone()
        if existing is None:
            raise LedgerError("幂等键冲突但查不到已存在记录（作用域 %s）" % idempotency_scope)
        return ExistingCall(
            request_id=str(existing[0]), status=str(existing[1]),
            fingerprint=str(existing[2]), started_at=existing[3],
            cost_estimated=existing[4], cost_currency=existing[5],
            price_version=existing[6], latency_ms=existing[7],
        )

    # ---------------------------------------------------------------- 供应商用量

    def record_provider_usage(
        self,
        request_id: str,
        attempt_no: int,
        usage_source: str,
        request_model: str,
        response_model_state: str,
        usage: Optional[Usage] = None,
        cost: Optional["CostEstimate"] = None,
        finish_reason: Optional[str] = None,
        truncated: bool = False,
        response_model: Optional[str] = None,
        thinking_effective=None,
    ) -> None:
        """记录「供应商那一侧」发生了什么（Batch 1.1）。

        与 model_calls 独立：业务失败也可能已经花了钱，这张表负责把花费记下来。
        只有 usage_source='provider_response' 才允许带 token 与费用；其余一律 NULL。
        """
        if usage_source not in ("provider_response", "provider_no_usage",
                                "http_error", "no_response"):
            raise LedgerError("非法的 usage_source：%s" % usage_source)
        if usage_source == "provider_response":
            if usage is None or cost is None:
                raise LedgerError("provider_response 必须同时提供 usage 与 cost")
        else:
            if usage is not None or cost is not None:
                raise LedgerError("%s 不得携带 token 或费用（不允许伪造）" % usage_source)

        import json as _json
        try:
            self._conn.execute(
                """
                INSERT INTO provider_usage
                    (request_id, attempt_no, usage_source,
                     input_cache_hit_tokens, input_cache_miss_tokens,
                     output_tokens, total_tokens,
                     cost_estimated, cost_currency, price_version, time_band,
                     finish_reason, truncated,
                     request_model, response_model, response_model_state,
                     thinking_effective)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    request_id, attempt_no, usage_source,
                    usage.cache_hit_input if usage else None,
                    usage.cache_miss_input if usage else None,
                    usage.output if usage else None,
                    usage.total if usage else None,
                    cost.amount if cost else None,
                    cost.currency if cost else None,
                    cost.price_version if cost else None,
                    cost.time_band if cost else None,
                    finish_reason, truncated,
                    request_model, response_model, response_model_state,
                    _json.dumps(thinking_effective, ensure_ascii=False)
                    if thinking_effective is not None else None,
                ),
            )
        except LedgerError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise LedgerError("写入 provider_usage 失败：%s" % _reason(exc)) from None

    def fetch_provider_usage(self, request_id: str):
        row = self._conn.execute(
            """
            SELECT usage_source, input_cache_hit_tokens, input_cache_miss_tokens,
                   output_tokens, total_tokens, cost_estimated, cost_currency,
                   price_version, time_band, finish_reason, truncated,
                   request_model, response_model, response_model_state
            FROM provider_usage WHERE request_id = %s ORDER BY attempt_no
            """,
            (request_id,),
        ).fetchall()
        keys = ("usage_source", "cache_hit_input", "cache_miss_input", "output_tokens",
                "total_tokens", "cost_estimated", "cost_currency", "price_version",
                "time_band", "finish_reason", "truncated", "request_model",
                "response_model", "response_model_state")
        return [dict(zip(keys, r)) for r in row]

    # ---------------------------------------------------------------- 读

    def fetch(self, request_id: str) -> Optional[Dict[str, Any]]:
        try:
            row = self._conn.execute(
                """
                SELECT request_id, status, provider, model,
                       input_cache_hit_tokens, input_cache_miss_tokens,
                       output_tokens, total_tokens, cost_estimated, cost_currency,
                       cost_basis, price_version, latency_ms, http_status,
                       error_class, error_code, attempt_count, retry_count,
                       started_at, finished_at
                FROM model_calls WHERE request_id = %s
                """,
                (request_id,),
            ).fetchone()
        except Exception as exc:  # noqa: BLE001
            raise LedgerError("读取调用失败：%s" % _reason(exc)) from None
        if row is None:
            return None
        keys = ("request_id", "status", "provider", "model", "cache_hit_input",
                "cache_miss_input", "output_tokens", "total_tokens", "cost_estimated",
                "cost_currency", "cost_basis", "price_version", "latency_ms",
                "http_status", "error_class", "error_code", "attempt_count",
                "retry_count", "started_at", "finished_at")
        return dict(zip(keys, row))

    def attempts(self, request_id: str) -> list:
        rows = self._conn.execute(
            "SELECT attempt_no, status, http_status, latency_ms, error_class, retryable "
            "FROM model_attempts WHERE request_id = %s ORDER BY attempt_no",
            (request_id,),
        ).fetchall()
        return [dict(zip(("attempt_no", "status", "http_status", "latency_ms",
                          "error_class", "retryable"), row)) for row in rows]

    # ---------------------------------------------------------------- 内部

    def _update_one(self, sql: str, params, action: str) -> None:
        """执行必须恰好影响 1 行的更新；0 行视为失败。"""
        try:
            cursor = self._conn.execute(sql, params)
        except Exception as exc:  # noqa: BLE001
            raise LedgerError("%s 失败：%s" % (action, _reason(exc))) from None
        if cursor.rowcount != 1:
            raise LedgerError(
                "%s 失败：影响 %d 行（记录不存在或已处于终态）" % (action, cursor.rowcount)
            )


def new_request_id() -> str:
    return str(uuid.uuid4())


def _reason(exc: Exception) -> str:
    """只保留异常类型与首行，避免把 SQL 参数（可能含内容）写进日志。"""
    text = str(exc).splitlines()[0] if str(exc) else ""
    return ("%s: %s" % (type(exc).__name__, text))[:200]
