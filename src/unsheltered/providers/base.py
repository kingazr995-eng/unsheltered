"""Provider 无关的数据结构。

业务模块只依赖这里的类型，绝不依赖任何厂商的原始响应格式。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, Sequence


@dataclass(frozen=True)
class Usage:
    """Token 用量。字段与数据库列一一对应。

    cache_hit_input  : 命中缓存的输入 token
    cache_miss_input : 未命中缓存的输入 token
    output           : 输出 token
    total            : 官方返回的总数（若未返回则由三者相加）
    """

    cache_hit_input: int = 0
    cache_miss_input: int = 0
    output: int = 0
    total: int = 0

    def __post_init__(self) -> None:
        for name in ("cache_hit_input", "cache_miss_input", "output", "total"):
            value = getattr(self, name)
            if value < 0:
                raise ValueError("token 数不能为负：%s=%r" % (name, value))

    @property
    def input_total(self) -> int:
        return self.cache_hit_input + self.cache_miss_input


@dataclass(frozen=True)
class ChatCompletion:
    """一次成功调用的统一结果。"""

    text: str
    finish_reason: Optional[str]
    usage: Usage
    http_status: int
    model: str


Message = Dict[str, str]


class ChatProvider(Protocol):
    name: str
    model_name: str

    def chat(
        self,
        messages: Sequence[Message],
        params: Optional[Dict[str, Any]] = None,
        timeout_s: Optional[float] = None,
    ) -> ChatCompletion:  # pragma: no cover - 协议
        ...
