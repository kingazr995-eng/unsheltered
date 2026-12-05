"""AI-1 预算守卫：调用前预留，成功结算，明确失败释放。

设计：
- 复用 migration 011 的 reserve_budget / settle_budget / release_budget；
- 同时约束全局 scope 与 project:<id> scope；
- 预留发生在 provider.chat 之前；
- 预算不足时调用标记 budget_blocked，不发请求；
- 估算 token/费用明确标记为 estimate，不冒充账单。
"""
from __future__ import annotations

import math
import os
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from .modelconfig import BudgetConfig, ModelSpec, PricingConfig
from .pricing import CostEstimate, PriceTable, estimate
from .providers.base import Usage


class BudgetExceeded(RuntimeError):
    def __init__(self, message: str, *, scope: str, estimate_usd: Decimal):
        self.scope = scope
        self.estimate_usd = estimate_usd
        super().__init__(message)


@dataclass(frozen=True)
class BudgetReservation:
    global_ids: tuple
    project_ids: tuple
    estimated_usd: Decimal
    estimated_input_tokens: int
    estimated_output_tokens: int
    scope: str
    price_version: str
    token_estimate_method: str = "chars_as_upper_bound"


def estimate_input_tokens(messages: Sequence[Dict[str, str]]) -> int:
    """保守估算：字符数作为 token 上限，不调用 tokenizer。"""
    chars = sum(len(str(m.get("content", ""))) for m in messages)
    return max(1, chars)


def _local_dates(now: Optional[datetime] = None):
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    day = local.date()
    month = day.replace(day=1)
    return day, month


class BudgetGuard:
    def __init__(self, conn, *, budget: BudgetConfig, model: ModelSpec,
                 prices: PriceTable, project_id: Optional[str] = None,
                 actor: str = "budget", now=None):
        self.conn = conn
        self.budget = budget
        self.model = model
        self.prices = prices
        self.project_id = project_id
        self.actor = actor
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _release_expired(self) -> int:
        cutoff = self._now() - timedelta(minutes=self.budget.reservation_ttl_minutes)
        rows = self.conn.execute(
            """SELECT id FROM budget_reservations
               WHERE state='held' AND created_at < %s LIMIT 100""", (cutoff,)).fetchall()
        released = 0
        for (rid,) in rows:
            try:
                self.conn.execute("SELECT release_budget(%s)", (rid,))
                released += 1
            except Exception:
                pass
        return released

    def _estimate(self, messages, max_output: int):
        input_tokens = estimate_input_tokens(messages)
        usage = Usage(cache_hit_input=0, cache_miss_input=input_tokens,
                      output=max_output, total=input_tokens + max_output)
        # 预留按峰时价格，宁高不低
        cost = estimate(self.prices, usage, "peak", ("budget_reserve_conservative_peak",))
        return cost, input_tokens, max_output

    def _reserve_scope(self, scope: str, amount: Decimal, day: date, month: date,
                       caps: tuple, request_id=None) -> tuple:
        row = self.conn.execute(
            """SELECT day_reservation, month_reservation
               FROM reserve_budget(%s,%s,%s,%s,%s,%s,%s)""",
            (scope, day, month, caps[0], caps[1], amount, request_id)).fetchone()
        if not row:
            raise BudgetExceeded("预算预留失败：%s" % scope, scope=scope, estimate_usd=amount)
        return (str(row[0]), str(row[1]))

    def reserve(self, messages, *, max_output: int, request_id=None) -> BudgetReservation:
        self._release_expired()
        cost, input_tokens, output_tokens = self._estimate(messages, max_output)
        amount = cost.amount
        day, month = _local_dates(self._now())
        global_ids = ()
        project_ids = ()
        try:
            global_ids = self._reserve_scope(
                self.budget.scope, amount, day, month,
                (Decimal(str(self.budget.daily_usd)), Decimal(str(self.budget.monthly_usd))), request_id)
            if self.project_id:
                project_ids = self._reserve_scope(
                    "project:%s" % self.project_id, amount, day, month,
                    (Decimal(str(self.budget.project_daily_usd)),
                     Decimal(str(self.budget.project_monthly_usd))), request_id)
        except Exception as exc:
            for rid in global_ids + project_ids:
                try:
                    self.conn.execute("SELECT release_budget(%s)", (rid,))
                except Exception:
                    pass
            if isinstance(exc, BudgetExceeded):
                raise
            raise BudgetExceeded("预算检查失败：%s" % type(exc).__name__,
                                 scope="global", estimate_usd=amount) from None
        return BudgetReservation(global_ids=global_ids, project_ids=project_ids,
                                 estimated_usd=amount, estimated_input_tokens=input_tokens,
                                 estimated_output_tokens=output_tokens,
                                 scope=(("project:%s" % self.project_id) if self.project_id else self.budget.scope),
                                 price_version=cost.price_version)

    def settle(self, reservation: BudgetReservation, actual: Decimal) -> None:
        with self.conn.transaction():
            for rid in reservation.global_ids + reservation.project_ids:
                self.conn.execute("SELECT settle_budget(%s,%s)", (rid, actual))

    def release(self, reservation: BudgetReservation) -> None:
        try:
            with self.conn.transaction():
                for rid in reservation.global_ids + reservation.project_ids:
                    self.conn.execute("SELECT release_budget(%s)", (rid,))
        except Exception:
            pass

    def release_expired(self) -> int:
        return self._release_expired()
