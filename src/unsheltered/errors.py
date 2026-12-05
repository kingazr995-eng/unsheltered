"""统一错误分类（Provider 无关）。

设计要点：
1. 402（余额不足）与 429（限流）是两件完全不同的事：前者重试无用、必须熔断；
2. 401/402 不重试；
3. 「请求已发出但没拿到响应」不能算普通失败 —— 必须能标记为 OUTCOME_UNKNOWN；
4. 异常消息里不允许出现密钥、认证头或完整请求体。
"""
from __future__ import annotations

from enum import Enum
from typing import Optional


class ErrorCode(str, Enum):
    INVALID_REQUEST = "INVALID_REQUEST"                 # 400 / 413 / 422 / 其他 4xx
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"     # 401
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"       # 402 —— 不是限流
    RATE_LIMITED = "RATE_LIMITED"                       # 429
    PROVIDER_SERVER_ERROR = "PROVIDER_SERVER_ERROR"     # 500 及 5xx
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"       # 503
    GATEWAY_TIMEOUT = "GATEWAY_TIMEOUT"                 # 504
    CONNECTION_ERROR = "CONNECTION_ERROR"               # 连接建立失败（请求确定未发出）
    RESPONSE_INVALID = "RESPONSE_INVALID"               # 有响应但无法解析/结构不符
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"                 # 已发出，无法确定服务端是否处理
    MODEL_IDENTITY_MISMATCH = "MODEL_IDENTITY_MISMATCH" # 响应模型与请求模型不一致（失败关闭）
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"                 # 调用前预算不足，请求未发出
    AUDIT_UNAVAILABLE = "AUDIT_UNAVAILABLE"             # 本地审计不可写，请求未发出


# HTTP 状态码 → 错误分类
HTTP_STATUS_MAP = {
    400: ErrorCode.INVALID_REQUEST,
    401: ErrorCode.AUTHENTICATION_FAILED,
    402: ErrorCode.INSUFFICIENT_BALANCE,
    403: ErrorCode.AUTHENTICATION_FAILED,
    404: ErrorCode.INVALID_REQUEST,
    408: ErrorCode.GATEWAY_TIMEOUT,
    413: ErrorCode.INVALID_REQUEST,
    422: ErrorCode.INVALID_REQUEST,
    429: ErrorCode.RATE_LIMITED,
    500: ErrorCode.PROVIDER_SERVER_ERROR,
    502: ErrorCode.PROVIDER_UNAVAILABLE,
    503: ErrorCode.PROVIDER_UNAVAILABLE,
    504: ErrorCode.GATEWAY_TIMEOUT,
}

# 本轮**不执行**自动重试（Batch 1 范围），但分类必须准确，供后续使用。
# 可重试不等于会重试：429 在这里是 True，但当前没有任何重试代码。
RETRYABLE = {
    ErrorCode.RATE_LIMITED,
    ErrorCode.PROVIDER_SERVER_ERROR,
    ErrorCode.PROVIDER_UNAVAILABLE,
    ErrorCode.GATEWAY_TIMEOUT,
    ErrorCode.CONNECTION_ERROR,
}

# 结果未知：可能已计费，**不得**自动重试（会造成重复扣费/重复结果）
NOT_RETRYABLE_ALWAYS = {
    ErrorCode.INVALID_REQUEST,
    ErrorCode.AUTHENTICATION_FAILED,
    ErrorCode.INSUFFICIENT_BALANCE,
    ErrorCode.RESPONSE_INVALID,
    ErrorCode.OUTCOME_UNKNOWN,
    ErrorCode.MODEL_IDENTITY_MISMATCH,
    ErrorCode.BUDGET_EXCEEDED,
    ErrorCode.AUDIT_UNAVAILABLE,
}

MAX_MESSAGE_CHARS = 300


def classify_http_status(status: int) -> ErrorCode:
    if status in HTTP_STATUS_MAP:
        return HTTP_STATUS_MAP[status]
    if 400 <= status < 500:
        return ErrorCode.INVALID_REQUEST
    if 500 <= status < 600:
        return ErrorCode.PROVIDER_SERVER_ERROR
    # 2xx/3xx 走到这里说明调用方不该按错误处理，按结构不符处理
    return ErrorCode.RESPONSE_INVALID


def is_retryable(code: ErrorCode) -> bool:
    if code in NOT_RETRYABLE_ALWAYS:
        return False
    return code in RETRYABLE


class ProviderError(Exception):
    """Provider 层统一异常。调用方只看 code / retryable / outcome_unknown。"""

    def __init__(
        self,
        code: ErrorCode,
        message: str = "",
        http_status: Optional[int] = None,
        provider_message: str = "",
        usage_snapshot: Optional[dict] = None,
        raw_response: Optional[str] = None,
        response_model: Optional[str] = None,
        raw_truncated: bool = False,
    ) -> None:
        self.code = code
        self.http_status = http_status
        self.retryable = is_retryable(code)
        self.outcome_unknown = code is ErrorCode.OUTCOME_UNKNOWN
        # 只保留截断后的、不含敏感内容的说明
        self.safe_message = (message or code.value)[:MAX_MESSAGE_CHARS]
        self.provider_message = (provider_message or "")[:MAX_MESSAGE_CHARS]
        # 供应商那一侧的观察（可能含可确认的 usage）。失败也要能记账。
        self.usage_snapshot = usage_snapshot
        self.raw_response = raw_response
        self.response_model = response_model
        self.raw_truncated = raw_truncated
        super().__init__("%s: %s" % (code.value, self.safe_message))

    def to_ledger_fields(self):
        """写账本用的字段（error_class / error_code / 脱敏消息）。"""
        return {
            "error_class": self.code.value,
            "error_code": self.code.value.lower(),
            "error_message_redacted": self.safe_message,
        }
