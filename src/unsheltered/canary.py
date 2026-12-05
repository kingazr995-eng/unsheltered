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


class CanaryRunError(RuntimeError):
    pass


class CanaryRunner:
    """可审计 Canary 生命周期；本轮只允许注入 FakeTransport 做 Mock 验收。"""

    def __init__(self, spec: CanarySpec, root: str, *, env=None,
                 cleanup_on_success: bool = False):
        self.spec = spec
        self.root = root
        self.env = env
        self.cleanup_on_success = cleanup_on_success
        self.workspace = None

    def prepare(self) -> "CanaryRunner":
        self.spec.validate(self.env)
        from .audit_workspace import AuditWorkspace
        self.workspace = AuditWorkspace.create(self.root)
        return self

    def run(self, conn, gateway, *, document_id: str, chunk_id: str,
            task_key: str, actor: str = "canary-runner"):
        if self.workspace is None:
            raise CanaryRunError("CanaryRunner.prepare() 未执行")
        if self.spec.max_calls != 1 or self.spec.allow_retry:
            raise CanaryRunError("Canary 只允许一次调用且禁止自动重试")
        from .audit import AuditStore
        from .budget import BudgetGuard
        from .modelconfig import BudgetConfig, load_models_config
        from .services.evidence_extract import ExtractOptions, extract_evidence
        cfg = load_models_config()
        active = cfg.resolve_active()
        model = cfg.model(active.provider, active.model)
        prices = gateway._prices
        guard = BudgetGuard(
            conn, budget=BudgetConfig(
                scope="canary-global-%s" % self.workspace.root,
                daily_usd=self.spec.global_budget_usd,
                monthly_usd=self.spec.global_budget_usd,
                on_exceed="block", reservation_ttl_minutes=30,
                project_daily_usd=self.spec.project_budget_usd,
                project_monthly_usd=self.spec.project_budget_usd),
            model=model, prices=prices, project_id="canary-project")
        gateway._budget = guard
        gateway._audit = AuditStore(self.workspace.root)
        opts = ExtractOptions(actor=actor, batch_size=1, max_chunks=1,
                              retry_failed=False,
                              max_output_tokens=self.spec.max_output_tokens,
                              persist_candidates=True)
        try:
            result = extract_evidence(conn, gateway, document_id=document_id,
                                      chunk_ids=[chunk_id], options=opts,
                                      task_key=task_key)
            files = sorted(x for x in __import__("os").listdir(self.workspace.root)
                           if x.endswith(".json") and x != "workspace.json")
            complete = (result.get("status") in ("succeeded", "partial")
                        and len(files) >= 1)
            self.workspace.mark_audit(files, complete=complete,
                                      note="canary status=%s" % result.get("status"))
            verified = self.workspace.verify_audit(
                files, required_fields={f: ["request_id", "status", "raw_response"]
                                        for f in files})
            if verified:
                self.workspace.mark_cleanup_eligible()
            cleanup_error = None
            cleaned = False
            if self.cleanup_on_success and verified:
                try:
                    self.workspace.cleanup()
                    cleaned = True
                except Exception as exc:  # noqa: BLE001
                    cleanup_error = "%s: %s" % (type(exc).__name__, str(exc)[:300])
            return {"result": result, "audit_files": files,
                    "audit_verified": verified,
                    "workspace": self.workspace.root,
                    "cleaned": cleaned, "cleanup_error": cleanup_error}
        except Exception:
            self.workspace.mark_audit([], complete=False, note="runner exception")
            raise
