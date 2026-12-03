"""检查点 C-1：费用估算（6 档价格 + 峰谷判定）。

这部分决定账本里写进去的钱数。钱算错比功能缺失更危险，所以边界要测满。
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from unsheltered import modelconfig, pricing
from unsheltered.modelconfig import Holidays, HolidayYear, PricingConfig
from unsheltered.providers.base import Usage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")


def pricing_cfg(**over):
    base = dict(currency="USD", peak_hours_utc=((1, 4), (6, 10)),
                peak_weekdays=(1, 2, 3, 4, 5),
                holidays_file="config/holidays.yaml",
                on_missing_holiday_data="conservative_peak")
    base.update(over)
    return PricingConfig(**base)


def holidays_complete(dates=("2026-01-01",), workdays=("2026-01-04",)):
    year = HolidayYear(year=2026, data_complete=True, dates=dates, workdays=workdays,
                       source="测试", source_url="https://example.com", version=1,
                       updated_at="2026-12-03")
    return Holidays(timezone="Asia/Shanghai", years={2026: year})


def holidays_incomplete():
    year = HolidayYear(year=2026, data_complete=False, dates=(), workdays=(),
                       source="", source_url="", version=0, updated_at="")
    return Holidays(timezone="Asia/Shanghai", years={2026: year})


def utc(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


# ---------------------------------------------------------------- 峰谷判定

def test_weekday_peak_window_is_peak():
    band, assumptions = pricing.time_band(utc(2026, 6, 1, 2), pricing_cfg(), holidays_complete())
    assert band == "peak" and assumptions == ()


def test_outside_window_is_off_peak():
    for hour in (0, 4, 5, 6 - 1, 10, 23):
        band, _ = pricing.time_band(utc(2026, 6, 1, hour), pricing_cfg(), holidays_complete())
        assert band == "off_peak", "UTC %d 点应当是谷时" % hour


def test_window_boundaries_are_half_open():
    cfg = pricing_cfg()
    h = holidays_complete()
    assert pricing.time_band(utc(2026, 6, 1, 1, 0), cfg, h)[0] == "peak"    # 含起点
    assert pricing.time_band(utc(2026, 6, 1, 3, 59), cfg, h)[0] == "peak"
    assert pricing.time_band(utc(2026, 6, 1, 4, 0), cfg, h)[0] == "off_peak"  # 不含终点


def test_weekend_is_off_peak():
    # 2026-06-06 是周六
    band, _ = pricing.time_band(utc(2026, 6, 6, 2), pricing_cfg(), holidays_complete())
    assert band == "off_peak"


def test_holiday_is_off_peak_even_in_window():
    band, _ = pricing.time_band(utc(2026, 1, 1, 2), pricing_cfg(), holidays_complete())
    assert band == "off_peak", "法定节假日按谷时计价"


def test_make_up_workday_on_weekend_counts_as_working_day():
    # 2026-01-04 是周日，但在 workdays 里（调休上班）
    band, _ = pricing.time_band(utc(2026, 1, 4, 2), pricing_cfg(), holidays_complete())
    assert band == "peak"


# ---------------------------------------------------------------- 缺数据

def test_missing_holiday_data_conservative_ignores_weekday():
    """缺数据时保守：峰时窗口内一律算峰时，包括周日。"""
    band, assumptions = pricing.time_band(
        utc(2026, 6, 7, 2), pricing_cfg(on_missing_holiday_data="conservative_peak"),
        holidays_incomplete())
    assert band == "peak"
    assert any("holiday_data_incomplete" in a for a in assumptions)


def test_missing_holiday_data_assume_working_day_uses_weekday_rule():
    band, assumptions = pricing.time_band(
        utc(2026, 6, 7, 2), pricing_cfg(on_missing_holiday_data="assume_working_day"),
        holidays_incomplete())
    assert band == "off_peak"
    assert any("weekday_rule" in a for a in assumptions)


def test_missing_holiday_data_still_off_peak_outside_window():
    band, _ = pricing.time_band(utc(2026, 6, 7, 20),
                                pricing_cfg(on_missing_holiday_data="conservative_peak"),
                                holidays_incomplete())
    assert band == "off_peak"


# ---------------------------------------------------------------- 价格表

def test_loads_six_quotes_from_database(conn):
    table = pricing.PriceTable.load(conn, "deepseek", "deepseek-flash")
    assert table.price_version == "2026-12-official-docs"
    assert table.currency == "USD"
    assert table.quote("output", "peak").price_per_million == Decimal("1.2")
    assert table.quote("cache_hit_input", "off_peak").price_per_million == Decimal("0.003")


def test_missing_model_prices_fail_loudly(conn):
    with pytest.raises(pricing.PriceUnavailable) as exc:
        pricing.PriceTable.load(conn, "deepseek", "model-without-prices")
    assert "缺少" in str(exc.value)


# ---------------------------------------------------------------- 计算

def test_estimate_uses_all_three_token_types(conn):
    table = pricing.PriceTable.load(conn, "deepseek", "deepseek-flash")
    usage = Usage(cache_hit_input=1_000_000, cache_miss_input=1_000_000,
                  output=1_000_000, total=3_000_000)
    cost = pricing.estimate(table, usage, "peak")
    # 0.006 + 0.300 + 1.200 = 1.506
    assert cost.amount == Decimal("1.50600000")
    assert cost.currency == "USD"
    assert cost.price_version == "2026-12-official-docs"
    assert cost.is_estimate is True


def test_estimate_off_peak_is_half(conn):
    table = pricing.PriceTable.load(conn, "deepseek", "deepseek-flash")
    usage = Usage(cache_hit_input=0, cache_miss_input=1_000_000, output=0, total=1_000_000)
    assert pricing.estimate(table, usage, "peak").amount == Decimal("0.30000000")
    assert pricing.estimate(table, usage, "off_peak").amount == Decimal("0.15000000")


def test_estimate_rounds_to_eight_decimals(conn):
    table = pricing.PriceTable.load(conn, "deepseek", "deepseek-flash")
    # 1 个 output token = 1.2 / 1e6 = 0.0000012 → 8 位小数
    cost = pricing.estimate(table, Usage(output=1, total=1), "peak")
    assert cost.amount == Decimal("0.00000120")


def test_zero_usage_is_zero(conn):
    table = pricing.PriceTable.load(conn, "deepseek", "deepseek-flash")
    assert pricing.estimate(table, Usage(), "peak").amount == Decimal("0")


def test_estimate_never_returns_float(conn):
    table = pricing.PriceTable.load(conn, "deepseek", "deepseek-flash")
    cost = pricing.estimate(table, Usage(cache_miss_input=7, output=3, total=10), "off_peak")
    assert isinstance(cost.amount, Decimal)
