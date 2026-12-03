"""幂等键：校验、作用域、请求指纹、命中语义。

本轮只做幂等，不做重试/预算/巡检/自动恢复。

四条硬规则：
1. 幂等键**由上层提供**，系统不自动生成、不从 Prompt 内容派生；
2. 键只在「调用主体 + 业务边界」这个作用域内唯一，不是全局字符串；
3. 同键不同请求 → 冲突，拒绝执行、不覆盖原记录；
4. 同键命中任何已有状态都不重发请求（包括 outcome_unknown）。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Sequence

KEY_MIN_LEN = 8
KEY_MAX_LEN = 128
SCOPE_PART_MAX = 100
ACTOR_MAX = 64

KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
SCOPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

DEFAULT_BUSINESS_SCOPE = "default"


# ---------------------------------------------------------------- 异常

class IdempotencyError(Exception):
    """幂等相关的基类。消息里不含请求内容与密钥。"""


class InvalidIdempotencyKey(IdempotencyError):
    pass


class InvalidIdempotencyScope(IdempotencyError):
    pass


class IdempotencyConflict(IdempotencyError):
    """同一个键，但请求内容不同。拒绝执行，不覆盖原记录。"""

    def __init__(self, existing_request_id: str) -> None:
        self.existing_request_id = existing_request_id
        super().__init__(
            "幂等键冲突：该键已绑定到调用 %s，但本次请求内容不同；已拒绝执行（未发送请求）"
            % existing_request_id
        )


class IdempotentInProgress(IdempotencyError):
    """同键的调用仍在进行中。不重发、不等待。"""

    def __init__(self, existing_request_id: str, started_at: Any = None) -> None:
        self.existing_request_id = existing_request_id
        self.started_at = started_at
        super().__init__(
            "同键调用正在进行中（%s）：未重复发送请求" % existing_request_id
        )


# ---------------------------------------------------------------- 校验

def validate_key(key: str) -> str:
    if not isinstance(key, str):
        raise InvalidIdempotencyKey("幂等键必须是字符串")
    if key != key.strip() or not key:
        raise InvalidIdempotencyKey("幂等键不能为空、不能带首尾空白")
    if not (KEY_MIN_LEN <= len(key) <= KEY_MAX_LEN):
        raise InvalidIdempotencyKey(
            "幂等键长度必须在 %d—%d 之间（当前 %d）" % (KEY_MIN_LEN, KEY_MAX_LEN, len(key))
        )
    if not KEY_RE.match(key):
        raise InvalidIdempotencyKey(
            "幂等键只允许字母数字与 . _ : - ，且必须以字母数字开头"
        )
    return key


def validate_scope_part(value: str, what: str, max_len: int) -> str:
    if not isinstance(value, str) or not value:
        raise InvalidIdempotencyScope("%s 不能为空" % what)
    if len(value) > max_len:
        raise InvalidIdempotencyScope("%s 不能超过 %d 字符" % (what, max_len))
    if not (SCOPE_RE.match(value) if what != "actor" else ACTOR_RE.match(value)):
        raise InvalidIdempotencyScope("%s 含有不允许的字符" % what)
    return value


def build_scope(actor: str, business_scope: Optional[str]) -> str:
    """作用域 = 调用主体 + 业务边界。

    例：`researcher-agent#ED-SEL-0007`。
    这样同一个键在两个不同选题里互不影响，也不会被一个全局字符串串味。
    """
    actor_part = validate_scope_part(actor, "actor", ACTOR_MAX)
    business_part = validate_scope_part(
        business_scope or DEFAULT_BUSINESS_SCOPE, "business_scope", SCOPE_PART_MAX)
    combined = "%s#%s" % (actor_part, business_part)
    if len(combined) > 200:
        raise InvalidIdempotencyScope("作用域合计不能超过 200 字符")
    return combined


# ---------------------------------------------------------------- 请求指纹

def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def request_fingerprint(
    provider: str,
    model: str,
    messages: Sequence[Dict[str, Any]],
    params: Optional[Dict[str, Any]],
) -> str:
    """请求内容的稳定指纹（SHA-256）。

    覆盖：供应商、模型、消息、参数。任一变化都会产生不同的指纹，
    从而把「同一个键表示不同请求」识别为冲突。
    """
    payload = {
        "provider": str(provider or ""),
        "model": str(model or ""),
        "messages": _canonical(list(messages or [])),
        "params": _canonical(params or {}),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 命中判定

@dataclass(frozen=True)
class ExistingCall:
    request_id: str
    status: str
    fingerprint: str
    started_at: Any = None
    cost_estimated: Any = None
    cost_currency: Optional[str] = None
    price_version: Optional[str] = None
    latency_ms: Optional[int] = None


def classify_hit(existing: ExistingCall, fingerprint: str) -> str:
    """返回 'conflict' | 'in_flight' | 'success' | 'failed' | 'outcome_unknown'。"""
    if existing.fingerprint != fingerprint:
        return "conflict"
    if existing.status == "in_flight":
        return "in_flight"
    if existing.status in ("success", "failed", "outcome_unknown"):
        return existing.status
    # budget_blocked / invalid_output 也属于终态，按已有结果返回
    return existing.status
