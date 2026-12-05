"""AI-1A: concurrent budget reservations must be atomic and capped."""
from __future__ import annotations

import dataclasses
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from unsheltered.budget import BudgetExceeded, BudgetGuard
from unsheltered.modelconfig import BudgetConfig, load_models_config
from unsheltered.pricing import PriceTable

ROOT = "config/models.yaml"


def _open(env):
    from dbtest import open_guarded
    return open_guarded(env["settings"], env["pgdata"], autocommit=True)


def _guard(conn, scope, daily, monthly):
    cfg = load_models_config(ROOT)
    model = cfg.model("deepseek", "deepseek-flash")
    prices = PriceTable.load(conn, "deepseek", "deepseek-flash")
    b = BudgetConfig(scope=scope, daily_usd=daily, monthly_usd=monthly,
                     on_exceed="block", reservation_ttl_minutes=30,
                     project_daily_usd=daily, project_monthly_usd=monthly)
    return BudgetGuard(conn, budget=b, model=model, prices=prices,
                       project_id="project-concurrent")


def _amount(env):
    conn = _open(env)
    try:
        g = _guard(conn, "probe-" + uuid.uuid4().hex, 100.0, 100.0)
        cost, _, _, _ = g._estimate([{"role": "user", "content": "x" * 200}], 1)
        return cost.amount
    finally:
        conn.close()


def test_concurrent_reservations_do_not_exceed_global_or_project(pg_env):
    amount = _amount(pg_env)
    scope = "concurrent-" + uuid.uuid4().hex
    project_scope = "project-concurrent-" + uuid.uuid4().hex
    global_cap = float(amount * 5)
    project_cap = float(amount * 2)
    successes = []
    failures = []

    def worker(i):
        conn = _open(pg_env)
        try:
            cfg = load_models_config(ROOT)
            model = cfg.model("deepseek", "deepseek-flash")
            prices = PriceTable.load(conn, "deepseek", "deepseek-flash")
            b = BudgetConfig(scope=scope, daily_usd=global_cap, monthly_usd=global_cap,
                             on_exceed="block", reservation_ttl_minutes=30,
                             project_daily_usd=project_cap, project_monthly_usd=project_cap)
            g = BudgetGuard(conn, budget=b, model=model, prices=prices,
                            project_id=project_scope)
            try:
                r = g.reserve([{"role": "user", "content": "x" * 200}], max_output=1)
                successes.append(r)
                return True
            except BudgetExceeded as exc:
                failures.append(str(exc))
                return False
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(worker, range(8)))
    assert successes, "至少应有一个成功预留"
    assert len(successes) <= 2, "项目上限应阻止第三个并发预留"
    assert failures

    conn = _open(pg_env)
    try:
        rows = conn.execute(
            """SELECT scope,period_kind,cap_usd,reserved_usd,spent_usd
               FROM budget_periods WHERE scope IN (%s,'project:' || %s)
               ORDER BY scope,period_kind""", (scope, project_scope)).fetchall()
        for scope_name, kind, cap, reserved, spent in rows:
            assert Decimal(str(reserved)) + Decimal(str(spent)) <= Decimal(str(cap)), (
                scope_name, kind, cap, reserved, spent)
    finally:
        conn.close()


def test_project_failure_rolls_back_global_reservation(pg_env):
    amount = _amount(pg_env)
    scope = "rollback-" + uuid.uuid4().hex
    conn = _open(pg_env)
    try:
        cfg = load_models_config(ROOT)
        model = cfg.model("deepseek", "deepseek-flash")
        prices = PriceTable.load(conn, "deepseek", "deepseek-flash")
        b = BudgetConfig(scope=scope, daily_usd=float(amount * 10),
                         monthly_usd=float(amount * 10), on_exceed="block",
                         reservation_ttl_minutes=30, project_daily_usd=float(amount * Decimal("0.5")),
                         project_monthly_usd=float(amount * Decimal("0.5")))
        g = BudgetGuard(conn, budget=b, model=model, prices=prices,
                        project_id="project-rollback-" + uuid.uuid4().hex)
        with pytest.raises(BudgetExceeded):
            g.reserve([{"role": "user", "content": "x" * 200}], max_output=1)
        rows = conn.execute(
            """SELECT period_kind,reserved_usd,spent_usd FROM budget_periods
               WHERE scope=%s ORDER BY period_kind""", (scope,)).fetchall()
        assert all(Decimal(str(r[1])) == 0 and Decimal(str(r[2])) == 0 for r in rows)
    finally:
        conn.close()


def test_global_cap_blocks_second_reservation(pg_env):
    amount = _amount(pg_env)
    scope = "global-cap-" + uuid.uuid4().hex
    conn = _open(pg_env)
    try:
        cfg = load_models_config(ROOT)
        model = cfg.model("deepseek", "deepseek-flash")
        prices = PriceTable.load(conn, "deepseek", "deepseek-flash")
        b = BudgetConfig(scope=scope, daily_usd=float(amount),
                         monthly_usd=float(amount), on_exceed="block",
                         reservation_ttl_minutes=30,
                         project_daily_usd=float(amount * 10),
                         project_monthly_usd=float(amount * 10))
        g = BudgetGuard(conn, budget=b, model=model, prices=prices,
                        project_id="project-global-cap")
        g.reserve([{"role": "user", "content": "x" * 200}], max_output=1)
        with pytest.raises(BudgetExceeded):
            g.reserve([{"role": "user", "content": "x" * 200}], max_output=1)
    finally:
        conn.close()
