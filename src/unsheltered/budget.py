"""AI-1 预算守卫：调用前预留，成功结算，明确失败释放。

设计：
- 复用 migration 011 的 reserve_budget / settle_budget / release_budget；
- 同时约束全局 scope 与 project:<id> scope；
- 预留发生在 provider.chat 之前；
- 预算不足时调用标记 budget_blocked，不发请求；
- 估算 token/费用明确标记为 estimate，不冒充账单。
"""
from __future__ import annotations

import json
import math
import os
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from .modelconfig import BudgetConfig, ModelSpec, PricingConfig
from .pricing import CostEstimate, PriceTable, estimate
from .providers.base import Usage


class BudgetReleaseError(RuntimeError):
    pass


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
    reserved_input_tokens: int
    estimated_output_tokens: int
    scope: str
    price_version: str
    token_estimate_method: str = "official_ratio_heuristic_not_tokenizer"


CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def estimate_input_tokens(messages: Sequence[Dict[str, str]]) -> int:
    """官方比例启发式，不是严格上界/tokenizer。

    官方 Token & Token Usage：英文约 0.3 token/字符，中文约 0.6 token/字符。
    结果会乘安全系数用于预算预留，但实际 token 必须以 API usage 为准。
    """
    text = "".join(str(m.get("content", "")) for m in messages)
    cjk = len(CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    estimate = cjk * 0.6 + other * 0.3 + len(messages) * 4
    return max(1, int(math.ceil(estimate)))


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
            """SELECT br.id FROM budget_reservations br
               LEFT JOIN model_calls mc ON mc.request_id = br.request_id
               WHERE br.state='held' AND br.created_at < %s
                 AND (mc.request_id IS NULL OR mc.status <> 'outcome_unknown')
               LIMIT 100""", (cutoff,)).fetchall()
        released = 0
        failed = []
        for (rid,) in rows:
            try:
                self.conn.execute("SELECT release_budget(%s)", (rid,))
                released += 1
            except Exception as exc:  # noqa: BLE001
                failed.append((str(rid), type(exc).__name__))
        if failed:
            raise BudgetReleaseError("过期预留释放失败：%s" % failed[:5])
        return released

    def _estimate(self, messages, max_output: int):
        estimated_input = estimate_input_tokens(messages)
        # 预留使用安全系数；这是预算保护，不是严格 token 上界。
        reserved_input = max(1, int(math.ceil(estimated_input * 1.25)) + 256)
        usage = Usage(cache_hit_input=0, cache_miss_input=reserved_input,
                      output=max_output, total=reserved_input + max_output)
        # 预留按峰时价格，宁高不低；cache 全按 miss 估算，实际 usage 再拆。
        cost = estimate(self.prices, usage, "peak",
                        ("budget_reserve_conservative_peak", "cache_all_miss"))
        return cost, estimated_input, reserved_input, max_output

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
        cost, estimated_input, reserved_input, output_tokens = self._estimate(messages, max_output)
        amount = cost.amount
        day, month = _local_dates(self._now())
        # 全局 + 项目预留必须在同一数据库事务中完成：任一失败则全部回滚。
        try:
            with self.conn.transaction():
                global_ids = self._reserve_scope(
                    self.budget.scope, amount, day, month,
                    (Decimal(str(self.budget.daily_usd)), Decimal(str(self.budget.monthly_usd))), request_id)
                project_ids = ()
                if self.project_id:
                    project_ids = self._reserve_scope(
                        "project:%s" % self.project_id, amount, day, month,
                        (Decimal(str(self.budget.project_daily_usd)),
                         Decimal(str(self.budget.project_monthly_usd))), request_id)
        except Exception as exc:
            if isinstance(exc, BudgetExceeded):
                raise
            raise BudgetExceeded("预算检查失败：%s" % type(exc).__name__,
                                 scope="global", estimate_usd=amount) from None
        return BudgetReservation(global_ids=global_ids, project_ids=project_ids,
                                 estimated_usd=amount, estimated_input_tokens=estimated_input,
                                 reserved_input_tokens=reserved_input,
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
        except Exception as exc:  # noqa: BLE001
            raise BudgetReleaseError("预算释放失败：%s" % type(exc).__name__) from None

    def unknown_holds(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT br.id, br.scope, br.period_kind, br.period_start, br.amount_usd,
                      mc.request_id, mc.error_code, mc.finished_at
               FROM budget_reservations br
               JOIN model_calls mc ON mc.request_id = br.request_id
               WHERE br.state='held' AND mc.status='outcome_unknown'
               ORDER BY br.created_at""").fetchall()
        return [{"reservation_id": str(r[0]), "scope": r[1], "period_kind": r[2],
                 "period_start": r[3].isoformat() if r[3] else None,
                 "amount_usd": str(r[4]), "request_id": str(r[5]),
                 "error_code": r[6], "finished_at": r[7].isoformat() if r[7] else None}
                for r in rows]

    def resolve_unknown(self, reservation_id: str, action: str) -> None:
        """人工处理 unknown：consume_estimate 计入预留额，release 明确释放。

        不把 unknown 自动当成零费用；调用方必须显式选择。
        """
        if action not in ("consume_estimate", "release"):
            raise ValueError("action 必须是 consume_estimate 或 release")
        row = self.conn.execute(
            """SELECT br.state, br.amount_usd, mc.status, br.request_id
               FROM budget_reservations br
               LEFT JOIN model_calls mc ON mc.request_id=br.request_id
               WHERE br.id=%s""", (reservation_id,)).fetchone()
        if not row or row[0] != "held" or row[2] != "outcome_unknown":
            raise ValueError("只有 outcome_unknown 的 held 预留可人工处理")
        with self.conn.transaction():
            if action == "consume_estimate":
                self.conn.execute("SELECT settle_budget(%s,%s)", (reservation_id, row[1]))
            else:
                self.conn.execute("SELECT release_budget(%s)", (reservation_id,))
            self.conn.execute(
                """INSERT INTO audit_log (actor,action,entity,entity_id,detail)
                   VALUES (%s,'budget.unknown.resolve','budget_reservations',%s,%s)""",
                (self.actor, reservation_id,
                 json.dumps({"action": action, "amount_usd": str(row[1]),
                             "request_id": str(row[3]) if row[3] else None},
                            ensure_ascii=False)))

    def release_expired(self) -> int:
        return self._release_expired()
