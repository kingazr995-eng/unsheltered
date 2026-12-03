"""检查点 B：错误分类。

重点不是"能抛出异常"，而是**分对类、且该重试的不该重试的分得清**。
Batch 1 不实现自动重试，这里断言的是"分类正确"与"没有偷偷重试"。
"""
from __future__ import annotations

import os

import pytest

from unsheltered import modelconfig
from unsheltered.errors import (
    NOT_RETRYABLE_ALWAYS,
    ErrorCode,
    ProviderError,
    classify_http_status,
    is_retryable,
)
from unsheltered.providers import build_provider
from unsheltered.transport import FakeTransport

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")


def make_provider(responses):
    cfg = modelconfig.load_models_config(MODELS_YAML)
    transport = FakeTransport(responses)
    return build_provider(cfg, transport, env={"DEEPSEEK_API_KEY": "k"}), transport


# ---------------------------------------------------------------- 映射

@pytest.mark.parametrize("status,code", [
    (400, ErrorCode.INVALID_REQUEST),
    (401, ErrorCode.AUTHENTICATION_FAILED),
    (402, ErrorCode.INSUFFICIENT_BALANCE),
    (403, ErrorCode.AUTHENTICATION_FAILED),
    (408, ErrorCode.GATEWAY_TIMEOUT),
    (413, ErrorCode.INVALID_REQUEST),
    (422, ErrorCode.INVALID_REQUEST),
    (429, ErrorCode.RATE_LIMITED),
    (500, ErrorCode.PROVIDER_SERVER_ERROR),
    (502, ErrorCode.PROVIDER_UNAVAILABLE),
    (503, ErrorCode.PROVIDER_UNAVAILABLE),
    (504, ErrorCode.GATEWAY_TIMEOUT),
])
def test_status_mapping(status, code):
    assert classify_http_status(status) is code


def test_unknown_4xx_and_5xx_fall_back_by_range():
    assert classify_http_status(418) is ErrorCode.INVALID_REQUEST
    assert classify_http_status(599) is ErrorCode.PROVIDER_SERVER_ERROR


def test_2xx_is_not_treated_as_an_error_code():
    """不该被当成错误的码若真被传入，归为结构问题而不是静默成功。"""
    assert classify_http_status(200) is ErrorCode.RESPONSE_INVALID


# ---------------------------------------------------------------- 402 vs 429

def test_402_is_balance_not_rate_limit():
    """402 是余额不足，绝不能当成限流：重试只会更贵，处理方式完全不同。"""
    assert classify_http_status(402) is ErrorCode.INSUFFICIENT_BALANCE
    assert classify_http_status(402) is not ErrorCode.RATE_LIMITED
    assert is_retryable(ErrorCode.INSUFFICIENT_BALANCE) is False


def test_401_and_402_are_not_retryable():
    assert is_retryable(ErrorCode.AUTHENTICATION_FAILED) is False
    assert is_retryable(ErrorCode.INSUFFICIENT_BALANCE) is False


def test_429_is_classified_retryable_but_not_executed():
    """分类上可重试；Batch 1 没有任何重试代码，所以实际只发一次。"""
    assert is_retryable(ErrorCode.RATE_LIMITED) is True
    provider, transport = make_provider([FakeTransport.json(429, {"error": {"message": "slow down"}})])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.RATE_LIMITED
    assert len(transport.requests) == 1, "本批不得自动重试"


def test_5xx_is_classified_retryable_but_not_executed():
    for status in (500, 503, 504):
        provider, transport = make_provider([FakeTransport.json(status, {})])
        with pytest.raises(ProviderError):
            provider.chat([{"role": "user", "content": "q"}])
        assert len(transport.requests) == 1


def test_outcome_unknown_is_never_retryable():
    """结果未知意味着可能已计费，重试 = 双重扣费风险。"""
    assert is_retryable(ErrorCode.OUTCOME_UNKNOWN) is False
    assert ErrorCode.OUTCOME_UNKNOWN in NOT_RETRYABLE_ALWAYS


def test_connection_error_is_retryable_by_classification():
    """连接失败时请求确定未发出，重试是安全的（虽然本批不执行）。"""
    assert is_retryable(ErrorCode.CONNECTION_ERROR) is True


def test_invalid_request_and_response_invalid_are_not_retryable():
    assert is_retryable(ErrorCode.INVALID_REQUEST) is False
    assert is_retryable(ErrorCode.RESPONSE_INVALID) is False


# ---------------------------------------------------------------- 异常对象

def test_error_carries_ledger_fields():
    provider, _ = make_provider([FakeTransport.json(402, {"error": {"message": "no money"}})])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    fields = exc.value.to_ledger_fields()
    assert fields["error_class"] == "INSUFFICIENT_BALANCE"
    assert fields["error_code"] == "insufficient_balance"
    assert "no money" not in fields["error_message_redacted"], "厂商原文与脱敏消息分开存"


def test_long_messages_are_truncated():
    err = ProviderError(ErrorCode.INVALID_REQUEST, "x" * 900)
    assert len(err.safe_message) <= 300
    assert len(err.to_ledger_fields()["error_message_redacted"]) <= 300


def test_error_does_not_carry_headers_or_key():
    provider, _ = make_provider([FakeTransport.json(401, {"error": {"message": "bad key"}})])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    text = str(exc.value) + exc.value.safe_message + exc.value.provider_message
    assert "Bearer" not in text
    assert "authorization" not in text.lower()
