"""Provider 装配（组合根）。

这里是唯一把「配置里的 protocol」映射到「具体适配器」的地方。
业务代码通过 build_provider() 拿对象，不认识任何厂商类。
"""
from __future__ import annotations

from typing import Dict, Optional

from ..modelconfig import AppConfig, ModelConfigError
from ..transport import HTTPTransport
from .base import ChatProvider
from .deepseek import DeepSeekProvider

SUPPORTED_PROTOCOLS = {"openai_chat"}


def build_provider(
    config: AppConfig,
    transport: HTTPTransport,
    env: Optional[Dict[str, str]] = None,
) -> ChatProvider:
    active = config.resolve_active(env)
    provider = config.provider(active.provider)      # 未配置的供应商会在这里报错
    if provider.protocol not in SUPPORTED_PROTOCOLS:
        raise ModelConfigError(
            "协议 %r 暂无适配器（支持：%s）" % (provider.protocol, ",".join(sorted(SUPPORTED_PROTOCOLS)))
        )
    spec = config.model(active.provider, active.model)
    api_key = provider.api_key(env)                  # 缺 Key 时报错，不静默

    if provider.protocol == "openai_chat":
        return DeepSeekProvider(
            provider_name=provider.name,
            model=spec,
            api_key=api_key,
            transport=transport,
            base_url=provider.base_url,
            timeouts=provider.timeouts,
        )
    raise ModelConfigError("未知协议：%s" % provider.protocol)   # pragma: no cover
