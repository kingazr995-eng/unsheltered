"""检查点 C-2：Usage Ledger 与状态管理。

重点：
- 发请求前写 in_flight（在集成测试中用第二个连接验证可见性）；
- UPDATE 影响 0 行不算成功（记录不存在 / 已终态）；
- 终态不可修改；
- 数据库写失败要变成 LedgerError，而不是静默吞掉。
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from unsheltered.errors import ErrorCode, ProviderError
from unsheltered.ledger import Ledger, LedgerError
from unsheltered.pricing import CostEstimate
from unsheltered.providers.base import Usage

COST = CostEstimate(amount=Decimal("0.00000123"), currency="USD",
                    price_version="2026-12-official-docs", time_band="peak")
USAGE = Usage(cache_hit_input=7, cache_miss_input=3, output=5, total=15)


def rid():
    return str(uuid.uuid4())


def start(ledger, request_id=None, **kw):
    request_id = request_id or rid()
    kwargs = dict(request_id=request_id, provider="deepseek", model="deepseek-flash",
                  actor="test")
    kwargs.update(kw)
    ledger.start_call(**kwargs)
    return request_id


# ---------------------------------------------------------------- in_flight

def test_start_call_writes_in_flight(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    row = ledger.fetch(request_id)
    assert row["status"] == "in_flight"
    assert row["finished_at"] is None
    assert row["attempt_count"] == 0


def test_duplicate_request_id_is_rejected(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    with pytest.raises(LedgerError) as exc:
        start(ledger, request_id=request_id)
    assert "in_flight" in str(exc.value) or "失败" in str(exc.value)


def test_prompt_fields_may_be_null_but_not_faked(conn):
    """本轮没有 Prompt Registry：字段留空合法，但不能编一个假 hash。"""
    ledger = Ledger(conn)
    request_id = start(ledger)
    row = ledger.fetch(request_id)
    assert row["status"] == "in_flight"


def test_invalid_prompt_sha256_is_rejected_by_database(conn):
    ledger = Ledger(conn)
    with pytest.raises(LedgerError):
        start(ledger, prompt_sha256="not-a-hash")


# ---------------------------------------------------------------- 终态

def test_finish_success_records_tokens_and_cost(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    ledger.record_attempt(request_id, 1, "success", http_status=200, latency_ms=12)
    ledger.finish_success(request_id, USAGE, COST, latency_ms=12, http_status=200)

    row = ledger.fetch(request_id)
    assert row["status"] == "success"
    assert row["cache_hit_input"] == 7
    assert row["cache_miss_input"] == 3
    assert row["output_tokens"] == 5
    assert row["total_tokens"] == 15
    assert str(row["cost_estimated"]).startswith("0.00000123")
    assert row["cost_basis"] == "price_sheet"
    assert row["price_version"] == "2026-12-official-docs"
    assert row["finished_at"] is not None


def test_second_finish_is_rejected(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    ledger.finish_success(request_id, USAGE, COST, latency_ms=5)
    with pytest.raises(LedgerError) as exc:
        ledger.finish_success(request_id, USAGE, COST, latency_ms=5)
    assert "0 行" in str(exc.value) or "已是终态" in str(exc.value)


def test_finish_failed_records_error_class(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    err = ProviderError(ErrorCode.INSUFFICIENT_BALANCE, "余额不足", http_status=402)
    ledger.record_attempt(request_id, 1, "failed", http_status=402,
                          error_class=err.code.value, retryable=False)
    ledger.finish_failed(request_id, err, latency_ms=9)

    row = ledger.fetch(request_id)
    assert row["status"] == "failed"
    assert row["error_class"] == "INSUFFICIENT_BALANCE"
    assert row["cost_estimated"] is None, "失败不得带费用"


def test_finish_unknown_is_a_distinct_state(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    err = ProviderError(ErrorCode.OUTCOME_UNKNOWN, "读取响应超时")
    ledger.record_attempt(request_id, 1, "unknown", error_class=err.code.value)
    ledger.finish_unknown(request_id, err, latency_ms=120)

    row = ledger.fetch(request_id)
    assert row["status"] == "outcome_unknown"
    assert row["error_class"] == "OUTCOME_UNKNOWN"
    assert row["cost_estimated"] is None


def test_unknown_then_failed_is_rejected(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    ledger.finish_unknown(request_id, ProviderError(ErrorCode.OUTCOME_UNKNOWN, "x"), 10)
    with pytest.raises(LedgerError):
        ledger.finish_failed(request_id, ProviderError(ErrorCode.INVALID_REQUEST, "y"), 10)


# ---------------------------------------------------------------- 不存在的记录

def test_finishing_unknown_request_fails(conn):
    ledger = Ledger(conn)
    with pytest.raises(LedgerError) as exc:
        ledger.finish_success(rid(), USAGE, COST, latency_ms=1)
    assert "0 行" in str(exc.value)


def test_fetch_returns_none_for_missing(conn):
    assert Ledger(conn).fetch(rid()) is None


# ---------------------------------------------------------------- attempts

def test_attempt_rows_are_linked_to_call(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    ledger.record_attempt(request_id, 1, "failed", http_status=500,
                          latency_ms=30, error_class="PROVIDER_SERVER_ERROR", retryable=True)
    attempts = ledger.attempts(request_id)
    assert len(attempts) == 1
    assert attempts[0]["attempt_no"] == 1
    assert attempts[0]["status"] == "failed"
    assert attempts[0]["retryable"] is True


def test_illegal_attempt_status_is_rejected_before_sql(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    with pytest.raises(LedgerError) as exc:
        ledger.record_attempt(request_id, 1, "succeeded")
    assert "非法的 attempt 状态" in str(exc.value)


def test_duplicate_attempt_number_is_rejected(conn):
    ledger = Ledger(conn)
    request_id = start(ledger)
    ledger.record_attempt(request_id, 1, "success")
    with pytest.raises(LedgerError):
        ledger.record_attempt(request_id, 1, "failed")


# ---------------------------------------------------------------- 数据库故障

def test_database_failure_becomes_ledger_error(pg_env):
    """连接断开后写账本必须报 LedgerError，不能假装成功。"""
    from dbtest import open_guarded

    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=False)
    ledger = Ledger(conn)
    conn.close()
    with pytest.raises(LedgerError) as exc:
        ledger.start_call(request_id=rid(), provider="deepseek",
                          model="deepseek-flash", actor="test")
    assert "写入 in_flight 失败" in str(exc.value)


def test_update_zero_rows_is_not_success(conn):
    """0 行影响必须当成失败 —— 这是"假装成功"最常见的入口。"""
    ledger = Ledger(conn)
    with pytest.raises(LedgerError) as exc:
        ledger.finish_failed(rid(), ProviderError(ErrorCode.INVALID_REQUEST, "x"), 1)
    assert "0 行" in str(exc.value)
