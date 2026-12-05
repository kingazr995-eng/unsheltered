"""DeepSeek Provider Adapter（OpenAI 兼容协议）。

Batch 1.1 修复点：
1. 解析失败时**保留 HTTP 状态**（200 就不该显示成 None）；
2. 先解析 usage，再做内容判定 —— 这样「200 但内容为空」也能记下供应商真实用量；
3. 记录 finish_reason 与 truncated（finish_reason == 'length'）；
4. 记录请求模型与响应回显模型，缺失不填、不一致要能被上层发现；
5. 记录下发时实际生效的 thinking 配置（不做全局默认）。

约定：厂商原始响应不出本文件；密钥只用于构造请求头，永不进入异常或日志。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional, Sequence, Tuple

from ..errors import ErrorCode, ProviderError, classify_http_status
from ..modelconfig import ModelSpec, Timeouts
from ..transport import HTTPRequest, HTTPTransport, TransportError
from .base import ChatCompletion, Message, Usage

CHAT_PATH = "/chat/completions"
THINKING_KEY = "thinking"
MAX_RAW_RESPONSE_CHARS = 2_000_000


def _raw_text(body: bytes) -> tuple[str, bool]:
    text = body.decode("utf-8", errors="replace")
    if len(text) > MAX_RAW_RESPONSE_CHARS:
        return text[:MAX_RAW_RESPONSE_CHARS], True
    return text, False


class DeepSeekProvider:
    def __init__(
        self,
        provider_name: str,
        model: ModelSpec,
        api_key: str,
        transport: HTTPTransport,
        base_url: str,
        timeouts: Timeouts,
    ) -> None:
        if not api_key:
            raise ValueError("缺少 API Key：应由调用方从环境变量注入")
        if not base_url.startswith("https://"):
            raise ValueError("base_url 必须是 https")
        self.name = provider_name
        self.model_name = model.name
        self._model = model
        self._api_key = api_key
        self._transport = transport
        self._base_url = base_url.rstrip("/")
        self._timeouts = timeouts

    # ---------------------------------------------------------------- 参数

    def _merge_params(self, params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged: Dict[str, Any] = dict(self._model.default_params)
        if params:
            merged.update(params)

        max_tokens = merged.get("max_tokens")
        if max_tokens is not None:
            try:
                value = int(max_tokens)
            except (TypeError, ValueError):
                raise ProviderError(ErrorCode.INVALID_REQUEST, "max_tokens 必须是整数") from None
            if value <= 0:
                raise ProviderError(ErrorCode.INVALID_REQUEST, "max_tokens 必须大于 0")
            if value > self._model.max_output:
                raise ProviderError(
                    ErrorCode.INVALID_REQUEST,
                    "max_tokens=%d 超过模型上限 %d" % (value, self._model.max_output),
                )
            merged["max_tokens"] = value
        return merged

    # ---------------------------------------------------------------- 请求

    def build_request(
        self,
        messages: Sequence[Message],
        params: Optional[Dict[str, Any]] = None,
        timeout_s: Optional[float] = None,
    ) -> HTTPRequest:
        return self._build_request(messages, self._merge_params(params), timeout_s)

    def _build_request(
        self,
        messages: Sequence[Message],
        merged: Dict[str, Any],
        timeout_s: Optional[float],
    ) -> HTTPRequest:
        if not messages:
            raise ProviderError(ErrorCode.INVALID_REQUEST, "messages 不能为空")

        body = {"model": self._model.name, "messages": list(messages)}
        body.update(merged)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = (
            ("content-type", "application/json"),
            ("accept", "application/json"),
            ("authorization", "Bearer " + self._api_key),
            ("user-agent", "unsheltered/0.2"),
        )
        return HTTPRequest(
            method="POST",
            url=self._base_url + CHAT_PATH,
            headers=headers,
            body=payload,
            timeout_s=timeout_s if timeout_s is not None else self._timeouts.read_s,
        )

    # ---------------------------------------------------------------- 调用

    def chat(
        self,
        messages: Sequence[Message],
        params: Optional[Dict[str, Any]] = None,
        timeout_s: Optional[float] = None,
    ) -> ChatCompletion:
        merged = self._merge_params(params)
        request = self._build_request(messages, merged, timeout_s)

        try:
            response = self._transport.send(request)
        except TransportError as exc:
            if exc.sent:
                raise ProviderError(
                    ErrorCode.OUTCOME_UNKNOWN,
                    "请求已发出但未收到响应（%s）：无法确定服务端是否已处理" % exc.kind,
                ) from None
            raise ProviderError(
                ErrorCode.CONNECTION_ERROR,
                "连接失败（%s）：请求未发出" % exc.kind,
            ) from None

        if response.status_code != 200:
            raise self._http_error(response.status_code, response.body)

        return self._parse_success(response.status_code, response.body, merged)

    # ---------------------------------------------------------------- 解析

    def _snapshot(self, usage: Optional[Usage], finish_reason: Optional[str],
                  response_model: Optional[str], merged: Dict[str, Any]) -> Dict[str, Any]:
        """供应商那一侧的观察。失败时也随异常带走，供账本记录。"""
        return {
            "usage": usage,
            "finish_reason": finish_reason,
            "request_model": self._model.name,
            "response_model": response_model,
            "truncated": finish_reason == "length",
            "thinking": merged.get(THINKING_KEY),
        }

    def _parse_success(self, status: int, body: bytes,
                       merged: Dict[str, Any]) -> ChatCompletion:
        # 结构层面的失败：没有可用的快照，但仍要保留 HTTP 状态
        raw, raw_truncated = _raw_text(body)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ProviderError(ErrorCode.RESPONSE_INVALID,
                                "响应不是合法 JSON（%d 字节）" % len(body),
                                http_status=status, raw_response=raw,
                                raw_truncated=raw_truncated) from None

        if not isinstance(payload, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应顶层不是对象",
                                http_status=status, raw_response=raw,
                                raw_truncated=raw_truncated)

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应缺少 choices",
                                http_status=status, raw_response=raw,
                                raw_truncated=raw_truncated)

        choice = choices[0]
        if not isinstance(choice, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "choices[0] 不是对象",
                                http_status=status, raw_response=raw,
                                raw_truncated=raw_truncated)
        message = choice.get("message")
        if not isinstance(message, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应缺少 message",
                                http_status=status, raw_response=raw,
                                raw_truncated=raw_truncated)

        content = message.get("content")
        finish_reason = choice.get("finish_reason")
        response_model = payload.get("model")
        if not isinstance(response_model, str) or not response_model.strip():
            response_model = None                     # 缺失就不填，标记 unverified

        # 先解析 usage：即使内容不可用，「花了多少」也必须能记下来
        usage_raw = payload.get("usage")
        usage: Optional[Usage] = None
        if isinstance(usage_raw, dict):
            try:
                usage = self._parse_usage(usage_raw)
            except ProviderError as exc:
                if exc.raw_response is None:
                    exc.raw_response = raw
                    exc.response_model = response_model
                    exc.raw_truncated = raw_truncated
                raise

        snapshot = self._snapshot(usage, finish_reason, response_model, merged)

        if not isinstance(content, str) or content == "":
            raise ProviderError(
                ErrorCode.RESPONSE_INVALID,
                "响应内容为空（finish_reason=%r）" % (finish_reason,),
                http_status=status,
                usage_snapshot=snapshot,
                raw_response=raw,
                response_model=response_model,
                raw_truncated=raw_truncated,
            )

        if usage is None:
            raise ProviderError(
                ErrorCode.RESPONSE_INVALID,
                "响应缺少 usage（无法计量，不做估算）",
                http_status=status,
                usage_snapshot=snapshot,
                raw_response=raw,
                response_model=response_model,
                raw_truncated=raw_truncated,
            )

        return ChatCompletion(
            text=content,
            finish_reason=finish_reason,
            usage=usage,
            http_status=status,
            model=self._model.name,
            response_model=response_model,
            truncated=(finish_reason == "length"),
            thinking_effective=merged.get(THINKING_KEY),
        )

    def _parse_usage(self, raw: Dict[str, Any]) -> Usage:
        def _int(name: str, default: Optional[int] = None) -> int:
            value = raw.get(name, default)
            if value is None:
                raise ProviderError(ErrorCode.RESPONSE_INVALID, "usage 缺少字段：%s" % name)
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ProviderError(ErrorCode.RESPONSE_INVALID,
                                    "usage.%s 不是整数" % name) from None
            if number < 0:
                raise ProviderError(ErrorCode.RESPONSE_INVALID, "usage.%s 为负数" % name)
            return number

        prompt_tokens = _int("prompt_tokens")
        completion = _int("completion_tokens")
        total = _int("total_tokens", prompt_tokens + completion)

        hit_raw = raw.get("prompt_cache_hit_tokens")
        hit = int(hit_raw) if hit_raw is not None else 0
        miss_raw = raw.get("prompt_cache_miss_tokens")
        miss = int(miss_raw) if miss_raw is not None else max(prompt_tokens - hit, 0)
        if hit + miss != prompt_tokens:
            miss = max(prompt_tokens - hit, 0)
        return Usage(cache_hit_input=hit, cache_miss_input=miss,
                     output=completion, total=total)

    def _http_error(self, status: int, body: bytes) -> ProviderError:
        raw, truncated = _raw_text(body)
        provider_message = ""
        try:
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, dict):
                error = data.get("error")
                if isinstance(error, dict):
                    provider_message = str(error.get("message") or "")[:200]
                elif isinstance(error, str):
                    provider_message = error[:200]
                elif data.get("message"):
                    provider_message = str(data.get("message"))[:200]
        except (UnicodeDecodeError, json.JSONDecodeError):
            provider_message = ""

        code = classify_http_status(status)
        return ProviderError(
            code,
            "%s（HTTP %d）" % (code.value, status),
            http_status=status,
            provider_message=provider_message,
            raw_response=raw,
            raw_truncated=truncated,
        )
