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


def test_unknown_outcome_keeps_budget_held_and_manual_resolution(db):
    from datetime import datetime, timedelta, timezone
    from unsheltered.transport import FakeTransport
    gateway, transport = build(db, [FakeTransport.raise_error("timeout", sent=True)])
    scope = "test-unknown-" + uuid.uuid4().hex
    guard = _guard(db, scope, 1.0, 1.0)
    gateway._budget = guard
    result = gateway.call([{"role": "user", "content": "timeout"}])
    assert result.status == "outcome_unknown"
    holds = guard.unknown_holds()
    assert holds
    # TTL cleanup must not silently treat unknown as zero
    future = BudgetGuard(db, budget=guard.budget, model=guard.model, prices=guard.prices,
                         now=lambda: datetime.now(timezone.utc) + timedelta(hours=2))
    future.release_expired()
    assert future.unknown_holds()
    for hold in list(holds):
        future.resolve_unknown(hold["reservation_id"], "consume_estimate")
    assert not future.unknown_holds()
    assert db.execute("SELECT count(*) FROM audit_log WHERE action='budget.unknown.resolve'").fetchone()[0] >= 1


def test_release_does_not_swallow_failure():
    from unsheltered.budget import BudgetReleaseError
    class BadConn:
        autocommit = True
        def transaction(self):
            class C:
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return C()
        def execute(self, *a, **k):
            raise RuntimeError("db down")
    guard = BudgetGuard(BadConn(), budget=type("B", (), {
        "scope": "s", "daily_usd": 1, "monthly_usd": 1,
        "project_daily_usd": 1, "project_monthly_usd": 1,
        "on_exceed": "block", "reservation_ttl_minutes": 30})(),
        model=None, prices=None)
    r = type("R", (), {"global_ids": ("g",), "project_ids": ()})()
    try:
        guard.release(r)
    except BudgetReleaseError:
        pass
    else:
        raise AssertionError("release failure was swallowed")
