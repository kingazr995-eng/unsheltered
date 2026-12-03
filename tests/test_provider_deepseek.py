"""检查点 A：Provider Adapter + 可注入 Transport。

这些测试**不联网**：全部通过 FakeTransport 注入脚本化响应，
但走的是真实路径 —— build_provider → DeepSeekProvider.chat → HTTP 请求构造
→ transport.send → 状态码处理 → 响应解析 → 统一结构。
"""
from __future__ import annotations

import json
import os

import pytest

from unsheltered import modelconfig
from unsheltered.errors import ErrorCode, ProviderError
from unsheltered.providers import build_provider
from unsheltered.transport import FakeTransport, HTTPRequest, HTTPResponse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")
FAKE_KEY = "test-key-not-a-real-secret"


def make_provider(responses):
    cfg = modelconfig.load_models_config(MODELS_YAML)
    transport = FakeTransport(responses)
    provider = build_provider(cfg, transport, env={"DEEPSEEK_API_KEY": FAKE_KEY})
    return provider, transport


def ok_payload(text="你好", hit=7, miss=3, output=5):
    return {
        "id": "chatcmpl-test",
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": hit + miss, "completion_tokens": output,
                  "total_tokens": hit + miss + output,
                  "prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": miss},
    }


# ---------------------------------------------------------------- 请求构造

def test_builds_request_from_config():
    provider, _ = make_provider([])
    req = provider.build_request([{"role": "user", "content": "hi"}])
    assert isinstance(req, HTTPRequest)
    assert req.method == "POST"
    assert req.url.endswith("/chat/completions")
    assert req.url.startswith("https://")
    assert req.header("content-type") == "application/json"
    assert req.header("authorization") == "Bearer " + FAKE_KEY
    body = json.loads(req.body.decode("utf-8"))
    assert body["model"] == "deepseek-flash"
    assert body["messages"][0]["content"] == "hi"
    # 模型默认参数被带上（来自 config/models.yaml，不是硬编码）
    assert body["max_tokens"] == 8192


def test_params_override_defaults():
    provider, _ = make_provider([])
    req = provider.build_request([{"role": "user", "content": "x"}],
                                 params={"max_tokens": 128, "temperature": 0.2})
    body = json.loads(req.body.decode("utf-8"))
    assert body["max_tokens"] == 128
    assert body["temperature"] == 0.2


def test_max_tokens_over_model_limit_is_rejected_without_sending():
    provider, transport = make_provider([])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "x"}], params={"max_tokens": 400000})
    assert exc.value.code is ErrorCode.INVALID_REQUEST
    assert transport.requests == [], "被本地拒绝的请求不应该发出"


def test_empty_messages_rejected():
    provider, transport = make_provider([])
    with pytest.raises(ProviderError) as exc:
        provider.chat([])
    assert exc.value.code is ErrorCode.INVALID_REQUEST
    assert transport.requests == []


def test_build_provider_requires_api_key():
    cfg = modelconfig.load_models_config(MODELS_YAML)
    with pytest.raises(modelconfig.ModelConfigError):
        build_provider(cfg, FakeTransport([]), env={})


# ---------------------------------------------------------------- 响应解析

def test_parses_text_and_finish_reason():
    provider, _ = make_provider([FakeTransport.json(200, ok_payload("一段回答"))])
    result = provider.chat([{"role": "user", "content": "q"}])
    assert result.text == "一段回答"
    assert result.finish_reason == "stop"
    assert result.http_status == 200
    assert result.model == "deepseek-flash"


def test_parses_usage_with_cache_fields():
    provider, _ = make_provider([FakeTransport.json(200, ok_payload(hit=40, miss=60, output=25))])
    usage = provider.chat([{"role": "user", "content": "q"}]).usage
    assert usage.cache_hit_input == 40
    assert usage.cache_miss_input == 60
    assert usage.output == 25
    assert usage.total == 125
    assert usage.input_total == 100


def test_usage_without_cache_fields_treats_all_input_as_miss():
    payload = ok_payload()
    payload["usage"] = {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40}
    provider, _ = make_provider([FakeTransport.json(200, payload)])
    usage = provider.chat([{"role": "user", "content": "q"}]).usage
    assert usage.cache_hit_input == 0
    assert usage.cache_miss_input == 30


def test_inconsistent_usage_is_normalised():
    """命中数大于 prompt_tokens 时，以 prompt_tokens 为准，差额算未命中（=0）。"""
    payload = ok_payload()
    payload["usage"] = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                        "prompt_cache_hit_tokens": 50}
    provider, _ = make_provider([FakeTransport.json(200, payload)])
    usage = provider.chat([{"role": "user", "content": "q"}]).usage
    assert usage.cache_miss_input == 0
    assert usage.input_total == 50   # 不修正 hit，但保证 miss 不为负


def test_missing_usage_is_invalid():
    payload = ok_payload()
    payload.pop("usage")
    provider, _ = make_provider([FakeTransport.json(200, payload)])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.RESPONSE_INVALID


def test_empty_content_is_invalid():
    payload = ok_payload()
    payload["choices"][0]["message"]["content"] = ""
    provider, _ = make_provider([FakeTransport.json(200, payload)])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.RESPONSE_INVALID


def test_non_json_body_is_invalid():
    provider, _ = make_provider([FakeTransport.text(200, "<html>oops</html>")])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.RESPONSE_INVALID


def test_missing_choices_is_invalid():
    provider, _ = make_provider([FakeTransport.json(200, {"model": "x", "usage": {}})])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.RESPONSE_INVALID


# ---------------------------------------------------------------- 状态码

@pytest.mark.parametrize("status,expected", [
    (400, ErrorCode.INVALID_REQUEST),
    (401, ErrorCode.AUTHENTICATION_FAILED),
    (402, ErrorCode.INSUFFICIENT_BALANCE),
    (429, ErrorCode.RATE_LIMITED),
    (500, ErrorCode.PROVIDER_SERVER_ERROR),
    (503, ErrorCode.PROVIDER_UNAVAILABLE),
    (504, ErrorCode.GATEWAY_TIMEOUT),
])
def test_http_status_classification(status, expected):
    provider, _ = make_provider([FakeTransport.json(status, {"error": {"message": "boom"}})])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is expected
    assert exc.value.http_status == status


def test_provider_message_is_captured_but_body_is_not_echoed():
    provider, _ = make_provider([
        FakeTransport.json(400, {"error": {"message": "invalid max_tokens"}})])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "secret-prompt-text"}])
    assert "invalid max_tokens" in exc.value.provider_message
    assert "secret-prompt-text" not in str(exc.value), "用户输入不能回显进异常"


# ---------------------------------------------------------------- 连接异常

def test_connection_error_before_send_is_not_outcome_unknown():
    provider, _ = make_provider([FakeTransport.raise_error("connect", sent=False)])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.CONNECTION_ERROR
    assert exc.value.outcome_unknown is False


def test_timeout_after_send_is_outcome_unknown():
    """已发出但没拿到响应：不能伪装成普通失败，也不能当成功。"""
    provider, _ = make_provider([FakeTransport.raise_error("timeout", sent=True)])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert exc.value.code is ErrorCode.OUTCOME_UNKNOWN
    assert exc.value.outcome_unknown is True
    assert exc.value.retryable is False, "结果未知不得自动重试（可能已计费）"


def test_api_key_never_appears_in_error_messages():
    provider, _ = make_provider([FakeTransport.raise_error("timeout", sent=True)])
    with pytest.raises(ProviderError) as exc:
        provider.chat([{"role": "user", "content": "q"}])
    assert FAKE_KEY not in str(exc.value)
    assert "Bearer" not in str(exc.value)
