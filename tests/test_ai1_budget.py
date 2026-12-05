"""AI-1: budget must be reserved before the provider call."""
from __future__ import annotations

import uuid

from unsheltered.budget import BudgetExceeded, BudgetGuard
from unsheltered.modelconfig import BudgetConfig, load_models_config
from unsheltered.pricing import PriceTable
from unsheltered.providers.deepseek import DeepSeekProvider
from unsheltered.transport import FakeTransport
from test_gateway_integration import KEY, MODELS_YAML, build, db, payload  # noqa: F401


def _guard(db, scope, daily, monthly):
    cfg = load_models_config(MODELS_YAML)
    model = cfg.model("deepseek", "deepseek-flash")
    prices = PriceTable.load(db, "deepseek", "deepseek-flash")
    budget = BudgetConfig(scope=scope, daily_usd=daily, monthly_usd=monthly,
                          on_exceed="block", reservation_ttl_minutes=30,
                          project_daily_usd=daily, project_monthly_usd=monthly)
    return BudgetGuard(db, budget=budget, model=model, prices=prices)


def test_budget_block_happens_before_provider_call(db):
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    guard = _guard(db, "test-block-" + uuid.uuid4().hex, 0.00000001, 0.00000002)
    gateway._budget = guard
    result = gateway.call([{"role": "user", "content": "x" * 100}])
    assert result.status == "budget_blocked"
    assert result.ok is False
    assert transport.requests == []
    row = db.execute("SELECT status, error_code FROM model_calls WHERE request_id=%s",
                     (result.request_id,)).fetchone()
    assert row[0] == "budget_blocked"
    assert row[1] == "budget_exceeded"


def test_budget_settles_actual_cost_on_success(db):
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    scope = "test-settle-" + uuid.uuid4().hex
    gateway._budget = _guard(db, scope, 1.0, 1.0)
    result = gateway.call([{"role": "user", "content": "hello"}])
    assert result.status == "success"
    assert len(transport.requests) == 1
    reservations = db.execute(
        """SELECT state, actual_usd FROM budget_reservations
           WHERE scope=%s ORDER BY period_kind""", (scope,)).fetchall()
    assert len(reservations) == 2
    assert all(r[0] == "consumed" for r in reservations)
    assert all(r[1] == result.cost.amount for r in reservations)
