"""Model Gateway（Batch 2-A：幂等）。

本轮只加幂等。不做：自动重试、预算预留/扣减、崩溃巡检、Prompt Registry 扩展、自动恢复。

幂等的持久化边界（本轮最重要的一条设计）：
  ① 先用幂等键抢占并**提交** in_flight 行（数据库事务）
  ② 提交成功之后，才发出供应商请求
  ③ 请求回来后，在事务里写 attempt + provider_usage + 终态
数据库事务与外部 HTTP 不是同一个原子事务。因此：
  - 提交失败 → 请求绝不发出（顺序保证）；
  - 提交成功后崩溃 → 留下 in_flight，同键再次提交只会返回"处理中"，永不重发；
  - 这正是唯一能保证"最多发送一次"的边界。
"""
from __future__ import annotations

import logging
import time
from contextlib import nullcontext
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from .errors import ErrorCode, ProviderError
from .idempotency import (
    ExistingCall,
    IdempotencyConflict,
    IdempotentInProgress,
    build_scope,
    classify_hit,
    request_fingerprint,
    validate_key,
)
from .ledger import Ledger, LedgerError, new_request_id
from .modelconfig import Holidays, PricingConfig
from .pricing import CostEstimate, PriceTable, estimate, time_band
from .providers.base import ChatCompletion, ChatProvider, Message, Usage
from .budget import BudgetExceeded, BudgetGuard
from .audit import AuditError, AuditStore

log = logging.getLogger("unsheltered.gateway")


@dataclass(frozen=True)
class CallResult:
    request_id: str
    status: str                              # success | failed | outcome_unknown
    completion: Optional[ChatCompletion] = None
    error: Optional[ProviderError] = None
    cost: Optional[CostEstimate] = None
    latency_ms: int = 0
    attempts: int = 1
    warnings: Tuple[str, ...] = field(default_factory=tuple)
    replayed: bool = False                   # True = 命中已有调用，本次没有发请求
    attempt_ids: Tuple[int, ...] = field(default_factory=tuple)
    budget_estimated_usd: Optional[Decimal] = None
    budget_scope: Optional[str] = None
    budget_price_version: Optional[str] = None
    budget_status: str = "not_reserved"     # not_reserved | reserved | settled | released | held_unconfirmed

    @property
    def call_id(self) -> str:
        """逻辑调用 ID（系统生成）。"""
        return self.request_id

    @property
    def ok(self) -> bool:
        return self.status == "success"


class Gateway:
    def __init__(
        self,
        provider: ChatProvider,
        ledger: Ledger,
        prices: PriceTable,
        pricing: PricingConfig,
        holidays: Optional[Holidays],
        actor: str,
        conn: Any,
        clock: Optional[Callable[[], datetime]] = None,
        budget_guard: Optional[BudgetGuard] = None,
        audit: Optional[AuditStore] = None,
        limiter=None,
    ) -> None:
        if not getattr(conn, "autocommit", False):
            raise ValueError(
                "Gateway 需要 autocommit=True 的连接："
                "在已有事务的连接上，in_flight 无法在发送请求前提交"
            )
        self._provider = provider
        self._ledger = ledger
        self._prices = prices
        self._pricing = pricing
        self._holidays = holidays
        self._actor = actor
        self._conn = conn
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._budget = budget_guard
        self._audit = audit
        self._limiter = limiter
        if self._audit is None and os.environ.get("UNSHELTERED_TEST_MODE") != "1":
            raise ValueError("真实 AI Gateway 必须配置 AuditStore；禁止无审计执行")

    @property
    def provider_name(self) -> str:
        return self._provider.name

    @property
    def model_name(self) -> str:
        return self._provider.model_name

    # ---------------------------------------------------------------- 主流程

    def call(
        self,
        messages: Sequence[Message],
        params: Optional[Dict[str, Any]] = None,
        request_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        idempotency_scope: Optional[str] = None,
        prompt_version_id: Optional[str] = None,
        prompt_sha256: Optional[str] = None,
        audit_metadata: Optional[Dict[str, Any]] = None,
    ) -> CallResult:
        request_id = request_id or new_request_id()

        # ① 幂等抢占（有键才走这条路）。抢占行在这里就提交了。
        fingerprint: Optional[str] = None
        if idempotency_key is not None:
            key = validate_key(idempotency_key)
            scope = build_scope(self._actor, idempotency_scope)
            fingerprint = request_fingerprint(
                self.provider_name, self.model_name, messages, params)
            existing = self._ledger.claim_call(
                request_id=request_id,
                provider=self.provider_name,
                model=self.model_name,
                actor=self._actor,
                params=params,
                idempotency_scope=scope,
                idempotency_key=key,
                request_fingerprint=fingerprint,
                trace_id=trace_id,
                prompt_version_id=prompt_version_id,
                prompt_sha256=prompt_sha256,
            )
            if existing is not None:
                return self._replay(existing, fingerprint)
        else:
            with self._conn.transaction():
                self._ledger.start_call(
                    request_id=request_id,
                    provider=self.provider_name,
                    model=self.model_name,
                    actor=self._actor,
                    params=params,
                    trace_id=trace_id,
                    idempotency_key=None,
                    prompt_version_id=prompt_version_id,
                    prompt_sha256=prompt_sha256,
                )

        # ② 预算预留必须在发请求之前；预算不足时请求绝不发出。
        reservation = None
        if self._budget is not None:
            try:
                max_output = int((params or {}).get("max_tokens") or 8192)
                reservation = self._budget.reserve(messages, max_output=max_output,
                                                   request_id=request_id)
            except BudgetExceeded as exc:
                self._ledger.finish_budget_blocked(request_id, str(exc))
                return CallResult(
                    request_id=request_id, status="budget_blocked",
                    error=ProviderError(ErrorCode.BUDGET_EXCEEDED, str(exc)),
                    budget_status="blocked",
                )
            except Exception as exc:  # noqa: BLE001
                self._ledger.finish_budget_blocked(request_id, "budget_error:%s" % type(exc).__name__)
                return CallResult(
                    request_id=request_id, status="budget_blocked",
                    error=ProviderError(ErrorCode.BUDGET_EXCEEDED, "预算检查失败"),
                    budget_status="blocked",
                )

        # ③ 发请求前先写本地审计标记；不可写则绝不发请求。
        if self._audit is not None:
            try:
                self._audit.prepare(request_id, provider=self.provider_name,
                                    model=self.model_name, trace_id=trace_id,
                                    prompt_sha256=prompt_sha256,
                                    prompt_version_id=prompt_version_id,
                                    metadata=audit_metadata)
            except AuditError as exc:
                budget_status = "not_reserved"
                if reservation is not None:
                    try:
                        self._budget.release(reservation)
                        budget_status = "released"
                    except Exception:  # noqa: BLE001
                        budget_status = "held_unconfirmed"
                err = ProviderError(ErrorCode.AUDIT_UNAVAILABLE, str(exc))
                self._ledger.finish_failed(request_id, err, 0, attempt_count=0)
                return CallResult(request_id=request_id, status="failed",
                                  error=err, budget_status=budget_status)
            try:
                self._audit.request_sent(request_id)
            except AuditError as exc:
                status = "not_reserved"
                if reservation is not None:
                    try:
                        self._budget.release(reservation)
                        status = "released"
                    except Exception:  # noqa: BLE001
                        status = "held_unconfirmed"
                err = ProviderError(ErrorCode.AUDIT_UNAVAILABLE, str(exc))
                self._ledger.finish_failed(request_id, err, 0, attempt_count=0)
                return CallResult(request_id=request_id, status="failed",
                                  error=err, budget_status=status)

        # ④ 提交之后才发请求
        started = time.monotonic()
        try:
            with (self._limiter if self._limiter is not None else nullcontext()):
                completion = self._provider.chat(messages, params)
        except ProviderError as exc:
            if self._audit is not None:
                try:
                    self._audit.error(
                        request_id, error_code=exc.code.value,
                        http_status=exc.http_status, message=exc.safe_message,
                        outcome_unknown=exc.outcome_unknown,
                        raw_response=getattr(exc, "raw_response", None),
                        response_model=getattr(exc, "response_model", None),
                        usage=(getattr(exc, "usage_snapshot", None) or {}).get("usage"),
                        truncated=bool(getattr(exc, "raw_truncated", False)))
                except AuditError as audit_exc:
                    log.warning("model call %s: audit error write failed: %s", request_id,
                                type(audit_exc).__name__)
            return self._finalise_error(request_id, exc, started, reservation)
        except Exception as exc:  # noqa: BLE001
            log.warning("model call %s 发生未预期异常：%s", request_id, type(exc).__name__)
            wrapped = ProviderError(
                ErrorCode.OUTCOME_UNKNOWN,
                "未预期异常：%s（无法确认服务端是否处理）" % type(exc).__name__,
            )
            if self._audit is not None:
                try:
                    self._audit.error(request_id, error_code=wrapped.code.value,
                                      http_status=None, message=wrapped.safe_message,
                                      outcome_unknown=True)
                except AuditError:
                    pass
            return self._finalise_error(request_id, wrapped, started, reservation)

        latency_ms = _elapsed_ms(started)
        usage: Optional[Usage] = completion.usage

        # 原始响应先于费用估算、身份/usage/业务成功判定持久化。
        if self._audit is not None:
            try:
                self._audit.received(
                    request_id, http_status=completion.http_status,
                    request_model=completion.model,
                    response_model=completion.response_model)
                self._audit.response(
                    request_id, status=completion.http_status,
                    request_model=completion.model,
                    response_model=completion.response_model,
                    text=completion.text, usage=usage, cost=None,
                    finish_reason=completion.finish_reason,
                    latency_ms=latency_ms, truncated=completion.truncated)
            except AuditError as exc:
                # 请求已发出且响应已收到；不得继续成功账本/候选，预算保持占用。
                unknown = ProviderError(
                    ErrorCode.OUTCOME_UNKNOWN,
                    "响应已收到但原始响应审计持久化失败：%s" % type(exc).__name__,
                    http_status=completion.http_status,
                    raw_response=completion.text,
                    response_model=completion.response_model,
                )
                return self._finalise_error(request_id, unknown, started, reservation)

        try:
            cost = self._estimate(usage) if usage is not None else None
        except Exception as exc:  # noqa: BLE001
            err = ProviderError(ErrorCode.RESPONSE_INVALID,
                                "费用估算失败：%s" % type(exc).__name__,
                                http_status=completion.http_status,
                                raw_response=completion.text,
                                response_model=completion.response_model)
            return self._finalise_error(request_id, err, started, reservation)
        if self._audit is not None and cost is not None:
            self.mark_audit(request_id, "response_persisted", cost=cost)

        # 模型身份失败关闭：响应回显的模型与请求不一致时，不交付内容。
        # missing（响应未回显模型）按已批准策略：保留未验证警告，允许交付。
        if completion.response_model is not None and completion.response_model != completion.model:
            identity_error = ProviderError(
                ErrorCode.MODEL_IDENTITY_MISMATCH,
                "响应模型与请求模型不一致：请求 %s，响应 %s（内容不交付）"
                % (completion.model, completion.response_model),
                http_status=completion.http_status,
                usage_snapshot={
                    "usage": completion.usage,
                    "finish_reason": completion.finish_reason,
                    "request_model": completion.model,
                    "response_model": completion.response_model,
                    "truncated": completion.truncated,
                    "thinking": completion.thinking_effective,
                },
                raw_response=completion.text,
                response_model=completion.response_model,
            )
            return self._finalise_error(request_id, identity_error, started, reservation)

        if usage is None:
            err = ProviderError(ErrorCode.RESPONSE_INVALID,
                                "成功响应缺少 usage，无法计量",
                                http_status=completion.http_status,
                                raw_response=completion.text,
                                response_model=completion.response_model)
            return self._finalise_error(request_id, err, started, reservation)

        warnings = self._warnings(completion)
        for warning in warnings:
            log.warning("model call %s: %s", request_id, warning)

        # ③ 收尾（同一事务）
        with self._conn.transaction():
            attempt_id = self._ledger.record_attempt(
                request_id=request_id, attempt_no=1, status="success",
                http_status=completion.http_status, latency_ms=latency_ms,
                error_class=None, retryable=False,
            )
            self._ledger.record_provider_usage(
                request_id=request_id, attempt_no=1, usage_source="provider_response",
                usage=usage, cost=cost,
                finish_reason=completion.finish_reason,
                truncated=completion.truncated,
                request_model=completion.model,
                response_model=completion.response_model,
                response_model_state=_model_state(completion.model, completion.response_model),
                thinking_effective=completion.thinking_effective,
            )
            self._ledger.finish_success(
                request_id=request_id, usage=usage, cost=cost,
                latency_ms=latency_ms, http_status=completion.http_status, attempt_count=1,
            )

        budget_status = "not_reserved"
        if reservation is not None:
            try:
                self._budget.settle(reservation, cost.amount)
                budget_status = "settled"
            except Exception as exc:  # noqa: BLE001
                log.warning("model call %s: budget settle failed: %s", request_id, type(exc).__name__)
                budget_status = "held_unconfirmed"
                warnings = warnings + ("budget_settle_failed",)
        return CallResult(request_id=request_id, status="success", completion=completion,
                          cost=cost, latency_ms=latency_ms, attempts=1,
                          warnings=warnings, attempt_ids=(attempt_id,),
                          budget_estimated_usd=(reservation.estimated_usd if reservation else None),
                          budget_scope=(reservation.scope if reservation else None),
                          budget_price_version=(reservation.price_version if reservation else None),
                          budget_status=budget_status)

    # ---------------------------------------------------------------- 命中

    def _replay(self, existing: ExistingCall, fingerprint: str) -> CallResult:
        """同键命中：不发送任何请求。"""
        kind = classify_hit(existing, fingerprint)

        if kind == "conflict":
            raise IdempotencyConflict(existing.request_id)
        if kind == "in_flight":
            raise IdempotentInProgress(existing.request_id, existing.started_at)

        cost = None
        if existing.cost_estimated is not None:
            cost = CostEstimate(
                amount=Decimal(str(existing.cost_estimated)),
                currency=(existing.cost_currency or "USD").strip(),
                price_version=existing.price_version or "unknown",
                time_band=self._band_for(existing.request_id),
            )
        log.info("model call 命中幂等键，返回已有结果 %s（%s）", existing.request_id, existing.status)
        return CallResult(
            request_id=existing.request_id,
            status=existing.status,
            completion=None,                       # 原始响应不持久化，重放拿不回正文
            cost=cost,
            latency_ms=existing.latency_ms or 0,
            attempts=0,
            warnings=("replayed:existing_call",),
            replayed=True,
        )

    def _band_for(self, request_id: str) -> str:
        row = self._conn.execute(
            "SELECT time_band FROM provider_usage WHERE request_id = %s "
            "AND time_band IS NOT NULL LIMIT 1", (request_id,)).fetchone()
        return row[0] if row else "unknown"

    # ---------------------------------------------------------------- 收尾

    def mark_audit(self, request_id: str, status: str, **fields) -> None:
        if self._audit is None:
            return
        try:
            self._audit.mark(request_id, status, **fields)
        except AuditError as exc:
            log.warning("model call %s: audit mark %s failed: %s",
                        request_id, status, type(exc).__name__)

    def _finalise_error(self, request_id: str, error: ProviderError,
                        started: float, reservation=None) -> CallResult:
        latency_ms = _elapsed_ms(started)
        unknown = error.outcome_unknown
        attempt_status = "unknown" if unknown else "failed"

        snapshot = error.usage_snapshot or {}
        usage: Optional[Usage] = snapshot.get("usage")
        finish_reason = snapshot.get("finish_reason")
        request_model = snapshot.get("request_model") or self.model_name
        response_model = snapshot.get("response_model")
        truncated = bool(snapshot.get("truncated", finish_reason == "length"))
        thinking = snapshot.get("thinking")

        if snapshot == {}:
            if error.http_status is None:
                usage_source = "no_response"
            elif 200 <= error.http_status < 300:
                usage_source = "provider_no_usage"
            else:
                usage_source = "http_error"
        else:
            usage_source = "provider_response" if usage is not None else "provider_no_usage"

        cost = self._estimate(usage) if usage is not None else None
        warnings = tuple(self._warnings_from(error, snapshot))

        with self._conn.transaction():
            attempt_id = self._ledger.record_attempt(
                request_id=request_id, attempt_no=1, status=attempt_status,
                http_status=error.http_status, latency_ms=latency_ms,
                error_class=error.code.value, retryable=error.retryable,
            )
            self._ledger.record_provider_usage(
                request_id=request_id, attempt_no=1, usage_source=usage_source,
                usage=usage, cost=cost,
                finish_reason=finish_reason, truncated=truncated,
                request_model=request_model, response_model=response_model,
                response_model_state=_model_state(request_model, response_model),
                thinking_effective=thinking,
            )
            if unknown:
                self._ledger.finish_unknown(request_id, error, latency_ms, attempt_count=1)
            else:
                self._ledger.finish_failed(request_id, error, latency_ms, attempt_count=1)

        for warning in warnings:
            log.warning("model call %s: %s", request_id, warning)

        budget_status = "not_reserved"
        if reservation is not None:
            if unknown:
                budget_status = "held_unconfirmed"
            else:
                try:
                    self._budget.release(reservation)
                    budget_status = "released"
                except Exception:  # noqa: BLE001
                    budget_status = "held_unconfirmed"
        return CallResult(
            request_id=request_id,
            status="outcome_unknown" if unknown else "failed",
            error=error, cost=cost, latency_ms=latency_ms, attempts=1,
            warnings=warnings, attempt_ids=(attempt_id,),
            budget_estimated_usd=(reservation.estimated_usd if reservation else None),
            budget_scope=(reservation.scope if reservation else None),
            budget_price_version=(reservation.price_version if reservation else None),
            budget_status=budget_status,
        )

    # ---------------------------------------------------------------- 辅助

    def _estimate(self, usage: Usage) -> CostEstimate:
        band, assumptions = time_band(self._clock(), self._pricing, self._holidays)
        try:
            return estimate(self._prices, usage, band, assumptions)
        except Exception as exc:  # noqa: BLE001
            raise LedgerError("费用估算失败，调用无法收尾：%s" % type(exc).__name__) from None

    def _warnings(self, completion: ChatCompletion) -> Tuple[str, ...]:
        warnings = []
        if completion.truncated:
            warnings.append("response_truncated:finish_reason=length")
        if completion.response_model is None:
            warnings.append("response_model_missing:unverified")
        elif completion.response_model != completion.model:
            warnings.append("response_model_mismatch:%s!=%s"
                            % (completion.model, completion.response_model))
        return tuple(warnings)

    def _warnings_from(self, error: ProviderError, snapshot: Dict[str, Any]):
        warnings = []
        if snapshot.get("finish_reason") == "length":
            warnings.append("response_truncated:finish_reason=length")
        if snapshot:
            requested = snapshot.get("request_model") or self.model_name
            responded = snapshot.get("response_model")
            if responded is None:
                warnings.append("response_model_missing:unverified")
            elif responded != requested:
                warnings.append("response_model_mismatch:%s!=%s" % (requested, responded))
        if error.http_status is not None:
            warnings.append("http_status_preserved:%d" % error.http_status)
        return warnings


def _model_state(request_model: Optional[str], response_model: Optional[str]) -> str:
    if not response_model:
        return "missing"
    return "matched" if response_model == request_model else "mismatch"


def _elapsed_ms(started: float) -> int:
    return max(int((time.monotonic() - started) * 1000), 0)
