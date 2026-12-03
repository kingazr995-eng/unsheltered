"""费用估算（最小实现）。

为什么 Batch 1 就需要它：
数据库约束 `cost_only_on_success` 要求"成功必须有费用"，`cost_null_when_not_success`
要求"非成功必须无费用"。没有费用估算，成功的调用根本写不进账本。
这不是绕过约束，而是遵守约束所必需的最小实现。

规则（与官方定价一致）：
- 6 档：3 种 token 类型 × 峰/谷；
- 峰时 = UTC 01:00–04:00、06:00–10:00，周一至周五，**不含中国法定节假日**；
- 节假日数据不完整时，`conservative_peak` 会把整年按峰时计价（宁可高估，不可低估）；
- 费用一律是**估算**，不是账单。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from .modelconfig import Holidays, PricingConfig
from .providers.base import Usage

TOKEN_TYPES = ("cache_hit_input", "cache_miss_input", "output")
MICRO = Decimal(1_000_000)
QUANT = Decimal("0.00000001")     # numeric(14,8)


class PriceUnavailable(RuntimeError):
    """价格表缺项：宁可在调用前失败，也不要在写账本时才发现。"""


@dataclass(frozen=True)
class PriceQuote:
    token_type: str
    time_band: str
    price_per_million: Decimal
    currency: str
    price_version: str


@dataclass(frozen=True)
class CostEstimate:
    amount: Decimal
    currency: str
    price_version: str
    time_band: str
    assumptions: Tuple[str, ...] = ()

    @property
    def is_estimate(self) -> bool:
        return True


class PriceTable:
    """某个 (provider, model) 在某个生效日的 6 档价格。"""

    def __init__(self, quotes: Dict[Tuple[str, str], PriceQuote]) -> None:
        self._quotes = quotes

    @classmethod
    def load(cls, conn, provider: str, model: str,
             on_date: Optional[date] = None) -> "PriceTable":
        on_date = on_date or datetime.now(timezone.utc).date()
        rows = conn.execute(
            """
            SELECT token_type, time_band, price_per_million, currency, price_version
            FROM model_prices
            WHERE provider = %s AND model = %s
              AND effective_from <= %s
              AND (effective_to IS NULL OR effective_to > %s)
            ORDER BY effective_from DESC
            """,
            (provider, model, on_date, on_date),
        ).fetchall()
        quotes: Dict[Tuple[str, str], PriceQuote] = {}
        for token_type, time_band, price, currency, version in rows:
            key = (str(token_type), str(time_band))
            if key in quotes:
                continue          # 同一 key 只取最新生效的一档
            quotes[key] = PriceQuote(
                token_type=str(token_type),
                time_band=str(time_band),
                price_per_million=Decimal(str(price)),
                currency=str(currency).strip(),
                price_version=str(version),
            )

        missing = [(t, b) for t in TOKEN_TYPES for b in ("peak", "off_peak")
                   if (t, b) not in quotes]
        if missing:
            raise PriceUnavailable(
                "价格表缺少 %d 档：%s（provider=%s model=%s）"
                % (len(missing), ", ".join("%s/%s" % m for m in missing), provider, model)
            )
        return cls(quotes)

    def quote(self, token_type: str, time_band: str) -> PriceQuote:
        key = (token_type, time_band)
        if key not in self._quotes:
            raise PriceUnavailable("没有价格：%s / %s" % key)
        return self._quotes[key]

    @property
    def price_version(self) -> str:
        return next(iter(self._quotes.values())).price_version

    @property
    def currency(self) -> str:
        return next(iter(self._quotes.values())).currency


def local_date(at_utc: datetime, holidays: Optional[Holidays]) -> date:
    if at_utc.tzinfo is None:
        raise ValueError("时间必须带时区")
    tz = "Asia/Shanghai"
    if holidays is not None and holidays.timezone:
        tz = holidays.timezone
    return at_utc.astimezone(ZoneInfo(tz)).date()


def time_band(at_utc: datetime, cfg: PricingConfig,
              holidays: Optional[Holidays]) -> Tuple[str, Tuple[str, ...]]:
    """返回 (peak|off_peak, 假设说明)。

    规则优先级：
    1. 节假日数据完整：法定节假日 → 谷时；调休上班日（周末）→ 按工作日算；
    2. 数据不完整时按配置决定，两种策略都与"完整"有区别：
       - conservative_peak：只要落在峰时窗口就算峰时（不区分星期，覆盖调休上班）
       - assume_working_day：仍按周一至周五规则（承认可能漏掉调休上班日）
    """
    if at_utc.tzinfo is None:
        raise ValueError("时间必须带时区")
    at_utc = at_utc.astimezone(timezone.utc)

    year_entry = holidays.for_year(local_date(at_utc, holidays).year) if holidays else None
    complete = bool(year_entry and year_entry.data_complete)
    in_window = any(start <= at_utc.hour < end for start, end in cfg.peak_hours_utc)

    if complete:
        local = local_date(at_utc, holidays)
        stamp = "%04d-%02d-%02d" % (local.year, local.month, local.day)
        if stamp in year_entry.dates:
            return "off_peak", ()
        if stamp in year_entry.workdays:
            return ("peak" if in_window else "off_peak"), ()
        within_week = at_utc.isoweekday() in cfg.peak_weekdays
        return ("peak" if (in_window and within_week) else "off_peak"), ()

    if cfg.on_missing_holiday_data == "conservative_peak":
        assumption = ("holiday_data_incomplete:ignore_weekday",)
        return ("peak" if in_window else "off_peak"), assumption

    assumption = ("holiday_data_incomplete:weekday_rule",)
    within_week = at_utc.isoweekday() in cfg.peak_weekdays
    return ("peak" if (in_window and within_week) else "off_peak"), assumption


def estimate(table: PriceTable, usage: Usage, band: str,
             assumptions: Sequence[str] = ()) -> CostEstimate:
    """按 6 档价格估算费用。返回 Decimal，绝不使用 float。"""
    total = Decimal(0)
    currency = None
    version = None
    for token_type, tokens in (
        ("cache_hit_input", usage.cache_hit_input),
        ("cache_miss_input", usage.cache_miss_input),
        ("output", usage.output),
    ):
        quote = table.quote(token_type, band)
        total += quote.price_per_million * Decimal(tokens) / MICRO
        currency = quote.currency
        version = quote.price_version

    return CostEstimate(
        amount=total.quantize(QUANT, rounding=ROUND_HALF_UP),
        currency=currency or "USD",
        price_version=version or "unknown",
        time_band=band,
        assumptions=tuple(assumptions),
    )
