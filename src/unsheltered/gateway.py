"""Model Gateway（Batch 1.1）。

在 Batch 1 基础上修复五件事：
1. 解析失败保留 HTTP 状态；
2. 「供应商那一侧」的用量与费用单独记入 provider_usage（业务失败也记）；
3. finish_reason / truncated 入库并告警；
4. 请求模型与响应模型分别记录，不一致/缺失都告警；
5. 记录下发时实际生效的 thinking 配置。

不做：自动重试、幂等、预算、Prompt Registry（Batch 2）。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from .errors import ErrorCode, ProviderError
from .ledger import Ledger, LedgerError, new_request_id
from .modelconfig import Holidays, PricingConfig
from .pricing import CostEstimate, PriceTable, estimate, time_band
from .providers.base import ChatCompletion, ChatProvider, Message, Usage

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
        # 必须用 autocommit 连接：否则已有隐式事务时 in_flight 不会被真正提交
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
            log.warning("model call %s 发生未预期异常：%s", request_id, type(exc).__name__)
            wrapped = ProviderError(
                ErrorCode.OUTCOME_UNKNOWN,
                "未预期异常：%s（无法确认服务端是否处理）" % type(exc).__name__,
            )
            return self._finalise_error(request_id, wrapped, started)

        latency_ms = _elapsed_ms(started)
        usage: Optional[Usage] = completion.usage
        if usage is None:
            # 防御：成功路径必须有 usage，否则无法计量（provider 侧已拦，这里兜底）
            err = ProviderError(ErrorCode.RESPONSE_INVALID,
                                "成功响应缺少 usage，无法计量", http_status=completion.http_status)
            return self._finalise_error(request_id, err, started)

        cost = self._estimate(usage)
        warnings = self._warnings(completion)
        for warning in warnings:
            log.warning("model call %s: %s", request_id, warning)

        with self._conn.transaction():
            self._ledger.record_attempt(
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

        return CallResult(request_id=request_id, status="success", completion=completion,
                          cost=cost, latency_ms=latency_ms, attempts=1, warnings=warnings)

    # ---------------------------------------------------------------- 收尾

    def _finalise_error(self, request_id: str, error: ProviderError,
                        started: float) -> CallResult:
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
            # 没拿到可用快照时的三种情形
            if error.http_status is None:
                usage_source = "no_response"          # 连接失败/超时/中断
            elif 200 <= error.http_status < 300:
                usage_source = "provider_no_usage"    # 拿到了 200 但没有可用结构
            else:
                usage_source = "http_error"           # 非 200 响应
        else:
            usage_source = "provider_response" if usage is not None else "provider_no_usage"

        cost = self._estimate(usage) if usage is not None else None
        warnings = tuple(self._warnings_from(error, snapshot))

        with self._conn.transaction():
            self._ledger.record_attempt(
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

        return CallResult(
            request_id=request_id,
            status="outcome_unknown" if unknown else "failed",
            error=error,
            cost=cost,
            latency_ms=latency_ms,
            attempts=1,
            warnings=warnings,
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
        finish_reason = snapshot.get("finish_reason")
        if finish_reason == "length":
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
