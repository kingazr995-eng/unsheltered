"""DeepSeek Provider Adapter（OpenAI 兼容协议）。

约束：
1. 模型 ID、地址、超时、参数全部来自配置，本文件不硬编码模型名与地址；
2. API Key 由调用方从安全配置注入，不写入日志、不进入异常消息；
3. 只做「构造请求 → 经 Transport 发送 → 解析响应 → 映射统一结构」；
4. 厂商原始响应不出本文件。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional, Sequence

from ..errors import ErrorCode, ProviderError, classify_http_status
from ..modelconfig import ModelSpec, Timeouts
from ..transport import HTTPRequest, HTTPTransport, TransportError
from .base import ChatCompletion, Message, Usage

CHAT_PATH = "/chat/completions"


class DeepSeekProvider:
    """DeepSeek（OpenAI 兼容）适配器。"""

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
        self._api_key = api_key      # 只用于构造请求头，永不外泄
        self._transport = transport
        self._base_url = base_url.rstrip("/")
        self._timeouts = timeouts

    # ---------------------------------------------------------------- 请求构造

    def build_request(
        self,
        messages: Sequence[Message],
        params: Optional[Dict[str, Any]] = None,
        timeout_s: Optional[float] = None,
    ) -> HTTPRequest:
        if not messages:
            raise ProviderError(ErrorCode.INVALID_REQUEST, "messages 不能为空")

        merged: Dict[str, Any] = dict(self._model.default_params)
        if params:
            merged.update(params)

        max_tokens = merged.get("max_tokens")
        if max_tokens is not None:
            try:
                max_tokens_int = int(max_tokens)
            except (TypeError, ValueError):
                raise ProviderError(ErrorCode.INVALID_REQUEST, "max_tokens 必须是整数") from None
            if max_tokens_int <= 0:
                raise ProviderError(ErrorCode.INVALID_REQUEST, "max_tokens 必须大于 0")
            if max_tokens_int > self._model.max_output:
                raise ProviderError(
                    ErrorCode.INVALID_REQUEST,
                    "max_tokens=%d 超过模型上限 %d" % (max_tokens_int, self._model.max_output),
                )
            merged["max_tokens"] = max_tokens_int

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
        request = self.build_request(messages, params, timeout_s)

        try:
            response = self._transport.send(request)
        except TransportError as exc:
            # 请求是否已发出决定错误性质：不能把"不确定"伪装成"失败"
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

        return self._parse_success(response.status_code, response.body)

    # ---------------------------------------------------------------- 响应解析

    def _parse_success(self, status: int, body: bytes) -> ChatCompletion:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ProviderError(ErrorCode.RESPONSE_INVALID,
                                "响应不是合法 JSON（%d 字节）" % len(body)) from None

        if not isinstance(payload, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应顶层不是对象")

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应缺少 choices")

        choice = choices[0]
        if not isinstance(choice, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "choices[0] 不是对象")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应缺少 message")

        content = message.get("content")
        if not isinstance(content, str) or content == "":
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应内容为空")

        usage_raw = payload.get("usage")
        if not isinstance(usage_raw, dict):
            raise ProviderError(ErrorCode.RESPONSE_INVALID, "响应缺少 usage（无法计量）")
        usage = self._parse_usage(usage_raw)

        return ChatCompletion(
            text=content,
            finish_reason=choice.get("finish_reason"),
            usage=usage,
            http_status=status,
            model=str(payload.get("model") or self._model.name),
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
                raise ProviderError(ErrorCode.RESPONSE_INVALID,
                                    "usage.%s 为负数" % name)
            return number

        prompt_tokens = _int("prompt_tokens")
        completion = _int("completion_tokens")
        total = _int("total_tokens", prompt_tokens + completion)

        hit_raw = raw.get("prompt_cache_hit_tokens")
        hit = int(hit_raw) if hit_raw is not None else 0
        miss_raw = raw.get("prompt_cache_miss_tokens")
        if miss_raw is not None:
            miss = int(miss_raw)
        else:
            miss = max(prompt_tokens - hit, 0)
        if hit + miss != prompt_tokens:
            # 官方字段自相矛盾时，以 prompt_tokens 为准，把差额算作未命中
            miss = max(prompt_tokens - hit, 0)
        return Usage(cache_hit_input=hit, cache_miss_input=miss, output=completion, total=total)

    def _http_error(self, status: int, body: bytes) -> ProviderError:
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
            provider_message = ""      # 不把原始 body 塞进异常（可能含请求回显）

        code = classify_http_status(status)
        return ProviderError(
            code,
            "%s（HTTP %d）" % (code.value, status),
            http_status=status,
            provider_message=provider_message,
        )
