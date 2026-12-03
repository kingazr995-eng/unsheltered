"""Model Gateway（Batch 1：单次调用 + 账本 + 状态管理）。

不做：自动重试、预算预留、Prompt Registry、原始响应持久化。
做：发请求前落 in_flight、每次物理请求记 attempt、结束时写终态、费用按价格表估算。

状态名以数据库枚举为准：in_flight / success / failed / invalid_output /
budget_blocked / outcome_unknown。本模块只产生 success / failed / outcome_unknown。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Sequence

from .errors import ErrorCode, ProviderError
from .ledger import Ledger, LedgerError, new_request_id
from .modelconfig import Holidays, PricingConfig
from .pricing import CostEstimate, PriceTable, estimate, time_band
from .providers.base import ChatCompletion, ChatProvider, Message


@dataclass(frozen=True)
class CallResult:
    request_id: str
    status: str                              # success | failed | outcome_unknown
    completion: Optional[ChatCompletion] = None
    error: Optional[ProviderError] = None
    cost: Optional[CostEstimate] = None
    latency_ms: int = 0
    attempts: int = 1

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
    ) -> None:
        # 必须用 autocommit 连接：否则连接上若已有隐式事务，
        # `conn.transaction()` 会退化成 SAVEPOINT，in_flight 不会被真正提交，
        # "崩溃后仍能看到记录"这条保证就失效了（这个 bug 是集成测试抓出来的）。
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
        prompt_version_id: Optional[str] = None,
        prompt_sha256: Optional[str] = None,
    ) -> CallResult:
        request_id = request_id or new_request_id()

        # ① 先落 in_flight 并提交。崩溃时这条记录就是唯一的现场。
        with self._conn.transaction():
            self._ledger.start_call(
                request_id=request_id,
                provider=self.provider_name,
                model=self.model_name,
                actor=self._actor,
                params=params,
                trace_id=trace_id,
                idempotency_key=idempotency_key,
                prompt_version_id=prompt_version_id,
                prompt_sha256=prompt_sha256,
            )

        started = time.monotonic()
        try:
            completion = self._provider.chat(messages, params)
        except ProviderError as exc:
            return self._finalise_error(request_id, exc, started)
        except Exception as exc:  # noqa: BLE001 - 未知异常不能伪装成失败
            wrapped = ProviderError(
                ErrorCode.OUTCOME_UNKNOWN,
                "未预期异常：%s（无法确认服务端是否处理）" % type(exc).__name__,
            )
            return self._finalise_error(request_id, wrapped, started)

        latency_ms = _elapsed_ms(started)
        band, assumptions = time_band(self._clock(), self._pricing, self._holidays)
        try:
            cost = estimate(self._prices, completion.usage, band, assumptions)
        except Exception as exc:  # noqa: BLE001 - 没有费用就写不进 success（约束要求）
            raise LedgerError("费用估算失败，调用无法收尾：%s" % type(exc).__name__) from None

        with self._conn.transaction():
            self._ledger.record_attempt(
                request_id=request_id, attempt_no=1, status="success",
                http_status=completion.http_status, latency_ms=latency_ms,
                error_class=None, retryable=False,
            )
            self._ledger.finish_success(
                request_id=request_id, usage=completion.usage, cost=cost,
                latency_ms=latency_ms, http_status=completion.http_status, attempt_count=1,
            )

        return CallResult(request_id=request_id, status="success", completion=completion,
                          cost=cost, latency_ms=latency_ms, attempts=1)

    # ---------------------------------------------------------------- 收尾

    def _finalise_error(self, request_id: str, error: ProviderError,
                        started: float) -> CallResult:
        latency_ms = _elapsed_ms(started)
        unknown = error.outcome_unknown
        attempt_status = "unknown" if unknown else "failed"

        with self._conn.transaction():
            self._ledger.record_attempt(
                request_id=request_id, attempt_no=1, status=attempt_status,
                http_status=error.http_status, latency_ms=latency_ms,
                error_class=error.code.value, retryable=error.retryable,
            )
            if unknown:
                self._ledger.finish_unknown(request_id, error, latency_ms, attempt_count=1)
            else:
                self._ledger.finish_failed(request_id, error, latency_ms, attempt_count=1)

        return CallResult(
            request_id=request_id,
            status="outcome_unknown" if unknown else "failed",
            error=error,
            latency_ms=latency_ms,
            attempts=1,
        )


def _elapsed_ms(started: float) -> int:
    return max(int((time.monotonic() - started) * 1000), 0)
