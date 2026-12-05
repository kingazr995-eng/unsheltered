"""独立 Canary 授权边界：只做规格校验，不执行真实调用。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional


class CanaryAuthorizationError(RuntimeError):
    pass


@dataclass(frozen=True)
class CanarySpec:
    model: str
    provider: str
    max_calls: int = 1
    max_output_tokens: int = 512
    global_budget_usd: float = 0.05
    project_budget_usd: float = 0.05
    allow_retry: bool = False
    approval_env: str = "UNSHELTERED_CANARY_APPROVED"

    def validate(self, env: Optional[Mapping[str, str]] = None) -> None:
        source = os.environ if env is None else env
        if source.get(self.approval_env) != "yes":
            raise CanaryAuthorizationError("缺少 Canary 明确授权（%s=yes）" % self.approval_env)
        if source.get("UNSHELTERED_TEST_MODE") == "1":
            raise CanaryAuthorizationError("测试模式禁止 Canary")
        if source.get("UNSHELTERED_ALLOW_REAL_PROVIDER") != "1":
            raise CanaryAuthorizationError("未显式允许真实 Provider")
        from .modelconfig import load_models_config
        cfg = load_models_config()
        active = cfg.resolve_active()
        if self.provider != active.provider or self.model != active.model:
            raise CanaryAuthorizationError("Canary 模型/供应商不在当前配置授权范围")
        if self.max_calls != 1:
            raise CanaryAuthorizationError("Canary 只允许 max_calls=1")
        if self.max_output_tokens > 512 or self.max_output_tokens <= 0:
            raise CanaryAuthorizationError("Canary max_output_tokens 必须 1..512")
        if self.global_budget_usd > 0.05 or self.project_budget_usd > 0.05:
            raise CanaryAuthorizationError("Canary 预算不得超过 USD 0.05")
        if self.allow_retry:
            raise CanaryAuthorizationError("Canary 禁止自动重试")
