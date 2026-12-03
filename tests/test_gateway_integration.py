"""检查点 D：完整集成测试（Fake Transport + 真实临时数据库）。

验证的是**真实调用链**：
  Gateway → Provider(DeepSeek adapter) → HTTPRequest → FakeTransport
  → 状态码/异常分类 → 解析 → 费用估算 → Ledger(in_flight → 终态)

全程不联网、不产生费用。
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from unsheltered import modelconfig
from unsheltered.gateway import Gateway
from unsheltered.ledger import Ledger
from unsheltered.modelconfig import load_holidays
from unsheltered.pricing import PriceTable
from unsheltered.providers import build_provider
from unsheltered.transport import FakeTransport

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")
KEY = "test-key"


@pytest.fixture
def db(pg_env):
    """autocommit 连接：Gateway 要求真实提交（见 gateway.py 的前置校验）。

    测试库是临时集群，写入的行不会污染持久开发库。
    """
    from dbtest import open_guarded

    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    yield conn
    conn.close()


def payload(text="回答", hit=7, miss=3, output=5):
    return {
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": hit + miss, "completion_tokens": output,
                  "total_tokens": hit + miss + output,
                  "prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": miss},
    }


def build(db, responses, clock=None):
    cfg = modelconfig.load_models_config(MODELS_YAML)
    transport = FakeTransport(responses)
    provider = build_provider(cfg, transport, env={"DEEPSEEK_API_KEY": KEY})
    prices = PriceTable.load(db, "deepseek", "deepseek-flash")
    holidays = load_holidays(cfg.pricing.holidays_file)
    gateway = Gateway(
        provider=provider,
        ledger=Ledger(db),
        prices=prices,
        pricing=cfg.pricing,
        holidays=holidays,
        actor="integration-test",
        conn=db,
        clock=clock or (lambda: datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc)),
    )
    return gateway, transport


MESSAGES = [{"role": "user", "content": "这是一个测试问题"}]


# ---------------------------------------------------------------- 成功路径

def test_success_writes_call_and_attempt(db):
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    result = gateway.call(MESSAGES)

    assert result.ok and result.status == "success"
    assert result.completion.text == "回答"
    assert len(transport.requests) == 1, "不得自动重试"

    row = Ledger(db).fetch(result.request_id)
    assert row["status"] == "success"
    assert (row["cache_hit_input"], row["cache_miss_input"],
            row["output_tokens"], row["total_tokens"]) == (7, 3, 5, 15)
    assert row["cost_basis"] == "price_sheet"
    assert row["price_version"] == "2026-12-official-docs"
    assert row["attempt_count"] == 1
    assert row["finished_at"] is not None

    attempts = Ledger(db).attempts(result.request_id)
    assert len(attempts) == 1
    assert attempts[0]["status"] == "success"
    assert attempts[0]["http_status"] == 200


def test_cost_matches_peak_price(db):
    gateway, _ = build(db, [FakeTransport.json(200, payload(hit=7, miss=3, output=5))])
    result = gateway.call(MESSAGES)
    # 7*0.006 + 3*0.3 + 5*1.2 = 6.942 (单位：每百万 token) → /1e6
    assert result.cost.amount == Decimal("0.00000694")
    assert result.cost.time_band == "peak"
    assert result.cost.is_estimate is True


def test_off_peak_clock_changes_cost(db):
    clock = lambda: datetime(2026, 6, 1, 20, 0, tzinfo=timezone.utc)   # 谷时
    gateway, _ = build(db, [FakeTransport.json(200, payload(hit=0, miss=1_000_000, output=0))],
                       clock=clock)
    result = gateway.call(MESSAGES)
    assert result.cost.time_band == "off_peak"
    assert result.cost.amount == Decimal("0.15000000")


def test_prompt_fields_are_null_not_faked(db):
    gateway, _ = build(db, [FakeTransport.json(200, payload())])
    result = gateway.call(MESSAGES)
    row = db.execute(
        "SELECT prompt_version_id, prompt_sha256 FROM model_calls WHERE request_id=%s",
        (result.request_id,)).fetchone()
    assert row == (None, None), "本轮没有 Prompt Registry，字段必须留空而不是编造"


def test_explicit_request_id_is_respected(db):
    gateway, _ = build(db, [FakeTransport.json(200, payload())])
    fixed = str(uuid.uuid4())
    result = gateway.call(MESSAGES, request_id=fixed, trace_id="trace-1")
    assert result.request_id == fixed
    row = db.execute("SELECT trace_id FROM model_calls WHERE request_id=%s",
                       (fixed,)).fetchone()
    assert row[0] == "trace-1"


# ---------------------------------------------------------------- 失败路径

@pytest.mark.parametrize("status,expected,http", [
    (400, "INVALID_REQUEST", 400),
    (401, "AUTHENTICATION_FAILED", 401),
    (402, "INSUFFICIENT_BALANCE", 402),
    (429, "RATE_LIMITED", 429),
    (500, "PROVIDER_SERVER_ERROR", 500),
    (503, "PROVIDER_UNAVAILABLE", 503),
    (504, "GATEWAY_TIMEOUT", 504),
])
def test_http_errors_are_recorded(db, status, expected, http):
    gateway, transport = build(db, [FakeTransport.json(status, {"error": {"message": "x"}})])
    result = gateway.call(MESSAGES)

    assert result.status == "failed"
    assert result.error.code.value == expected
    assert len(transport.requests) == 1

    row = Ledger(db).fetch(result.request_id)
    assert row["status"] == "failed"
    assert row["error_class"] == expected
    assert row["http_status"] == http
    assert row["cost_estimated"] is None, "失败不得带费用"
    assert Ledger(db).attempts(result.request_id)[0]["status"] == "failed"


def test_402_is_not_recorded_as_rate_limited(db):
    gateway, _ = build(db, [FakeTransport.json(402, {"error": {"message": "no balance"}})])
    result = gateway.call(MESSAGES)
    assert result.error.code.value == "INSUFFICIENT_BALANCE"
    row = Ledger(db).fetch(result.request_id)
    assert row["error_class"] != "RATE_LIMITED"


def test_connection_error_before_send_is_failed(db):
    gateway, _ = build(db, [FakeTransport.raise_error("connect", sent=False)])
    result = gateway.call(MESSAGES)
    assert result.status == "failed"
    assert result.error.code.value == "CONNECTION_ERROR"
    row = Ledger(db).fetch(result.request_id)
    assert row["status"] == "failed"


def test_timeout_after_send_is_outcome_unknown(db):
    gateway, _ = build(db, [FakeTransport.raise_error("timeout", sent=True)])
    result = gateway.call(MESSAGES)

    assert result.status == "outcome_unknown", "不能伪装成普通失败"
    assert result.error.outcome_unknown is True
    row = Ledger(db).fetch(result.request_id)
    assert row["status"] == "outcome_unknown"
    assert row["error_class"] == "OUTCOME_UNKNOWN"
    assert row["cost_estimated"] is None
    assert Ledger(db).attempts(result.request_id)[0]["status"] == "unknown"


def test_invalid_response_is_recorded(db):
    gateway, _ = build(db, [FakeTransport.text(200, "not json at all")])
    result = gateway.call(MESSAGES)
    assert result.status == "failed"
    assert result.error.code.value == "RESPONSE_INVALID"
    assert Ledger(db).fetch(result.request_id)["error_class"] == "RESPONSE_INVALID"


def test_unexpected_exception_becomes_outcome_unknown(db):
    class ExplodingProvider:
        name = "deepseek"
        model_name = "deepseek-flash"

        def chat(self, messages, params=None, timeout_s=None):
            raise ValueError("内部 bug")

    cfg = modelconfig.load_models_config(MODELS_YAML)
    gateway = Gateway(
        provider=ExplodingProvider(),
        ledger=Ledger(db),
        prices=PriceTable.load(db, "deepseek", "deepseek-flash"),
        pricing=cfg.pricing,
        holidays=load_holidays(cfg.pricing.holidays_file),
        actor="integration-test",
        conn=db,
    )
    result = gateway.call(MESSAGES)
    assert result.status == "outcome_unknown", "未知异常时无法确认服务端是否处理"
    row = Ledger(db).fetch(result.request_id)
    assert row["status"] == "outcome_unknown"


# ---------------------------------------------------------------- 状态不可变

def test_terminal_record_cannot_be_modified(db):
    import psycopg

    gateway, _ = build(db, [FakeTransport.json(200, payload())])
    result = gateway.call(MESSAGES)

    with pytest.raises(psycopg.Error) as exc:
        with db.transaction():
            db.execute("UPDATE model_calls SET latency_ms = 1 WHERE request_id = %s",
                         (result.request_id,))
    assert "已是终态" in str(exc.value)


# ---------------------------------------------------------------- 崩溃可见性

def test_in_flight_is_committed_before_the_request_is_sent(pg_env):
    """用第二个连接观察：请求发出时，账本里必须已经有 in_flight。

    这是"崩溃也能看到发生过什么"的唯一可验证方式。
    """
    from dbtest import open_guarded

    settings = pg_env["settings"]
    conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)   # 允许真实提交
    observer = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    fixed_id = str(uuid.uuid4())
    seen = {}

    class ProbingTransport:
        def send(self, request):
            row = observer.execute(
                "SELECT status, finished_at FROM model_calls WHERE request_id = %s",
                (fixed_id,)).fetchone()
            seen["row"] = row
            return FakeTransport.json(200, payload())

    cfg = modelconfig.load_models_config(MODELS_YAML)
    provider = build_provider(cfg, ProbingTransport(), env={"DEEPSEEK_API_KEY": KEY})
    gateway = Gateway(
        provider=provider,
        ledger=Ledger(conn),
        prices=PriceTable.load(conn, "deepseek", "deepseek-flash"),
        pricing=cfg.pricing,
        holidays=load_holidays(cfg.pricing.holidays_file),
        actor="integration-test",
        conn=conn,
        clock=lambda: datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc),
    )
    result = gateway.call(MESSAGES, request_id=fixed_id)

    assert seen["row"] == ("in_flight", None), "发送前必须已提交 in_flight（实际：%r）" % (seen["row"],)
    assert result.ok
    final = observer.execute(
        "SELECT status FROM model_calls WHERE request_id = %s", (fixed_id,)).fetchone()[0]
    assert final == "success"
    observer.close()
    conn.close()
