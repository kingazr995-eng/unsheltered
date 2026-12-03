"""Batch 2-A：幂等的九种场景 + 校验 + 并发 + 崩溃边界。

原则：断言"供应商请求次数"，而不是只看返回值。
幂等的全部意义就是——同一个键绝不让供应商收到第二次请求。
"""
from __future__ import annotations

import threading
import uuid

import pytest

from unsheltered import modelconfig
from unsheltered.gateway import Gateway
from unsheltered.idempotency import (
    IdempotencyConflict,
    IdempotentInProgress,
    InvalidIdempotencyKey,
    InvalidIdempotencyScope,
    build_scope,
    request_fingerprint,
    validate_key,
)
from unsheltered.ledger import Ledger, LedgerError
from unsheltered.modelconfig import load_holidays
from unsheltered.pricing import PriceTable
from unsheltered.providers import build_provider
from unsheltered.transport import FakeTransport

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")
KEY = "test-key"
ACTOR = "researcher-agent"
MESSAGES = [{"role": "user", "content": "同一个问题"}]


class CountingTransport:
    """记录调用次数；没有脚本化响应时抛错（用来证明"根本没发"）。"""

    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = 0

    def send(self, request):
        self.calls += 1
        if not self.responses:
            raise AssertionError("不应该发送请求")
        return self.responses.pop(0)


def payload(text="答案"):
    return {
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16,
                  "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 12},
    }


@pytest.fixture
def db(pg_env):
    from dbtest import open_guarded

    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    yield conn
    conn.close()


def build(conn, transport, actor=ACTOR):
    cfg = modelconfig.load_models_config(MODELS_YAML)
    provider = build_provider(cfg, transport, env={"DEEPSEEK_API_KEY": KEY})
    return Gateway(
        provider=provider, ledger=Ledger(conn),
        prices=PriceTable.load(conn, "deepseek", "deepseek-flash"),
        pricing=cfg.pricing, holidays=load_holidays(cfg.pricing.holidays_file),
        actor=actor, conn=conn,
    )


def calls_of(conn, key=None):
    if key is None:
        return conn.execute("SELECT count(*) FROM model_calls").fetchone()[0]
    return conn.execute("SELECT count(*) FROM model_calls WHERE idempotency_key = %s",
                        (key,)).fetchone()[0]


# ---------------------------------------------------------------- 1. 新键

def test_new_key_creates_call_and_executes(db):
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    result = gateway.call(MESSAGES, idempotency_key="job-0001-run", idempotency_scope="ED-SEL-0001")

    assert result.ok and result.replayed is False
    assert transport.calls == 1
    assert result.call_id == result.request_id
    assert len(result.attempt_ids) == 1 and isinstance(result.attempt_ids[0], int)
    row = Ledger(db).fetch(f"{result.request_id}")
    assert row["status"] == "success"


# ---------------------------------------------------------------- 2 / 4

def test_same_key_same_request_replays(db):
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    first = gateway.call(MESSAGES, idempotency_key="job-0002-run", idempotency_scope="ED-A")
    second = gateway.call(MESSAGES, idempotency_key="job-0002-run", idempotency_scope="ED-A")

    assert transport.calls == 1, "命中不得再发请求"
    assert second.replayed is True
    assert second.request_id == first.request_id
    assert second.status == "success"
    assert second.completion is None, "原始响应未持久化，重放拿不回正文"
    assert second.attempts == 0


# ---------------------------------------------------------------- 3

def test_same_key_different_request_is_rejected(db):
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    first = gateway.call(MESSAGES, idempotency_key="job-0003-run", idempotency_scope="ED-A")

    other = [{"role": "user", "content": "换了一个问题"}]
    with pytest.raises(IdempotencyConflict) as exc:
        gateway.call(other, idempotency_key="job-0003-run", idempotency_scope="ED-A")

    assert transport.calls == 1, "冲突时不得发请求"
    assert exc.value.existing_request_id == first.request_id
    # 原记录未被覆盖：指纹仍是第一次的
    stored = db.execute(
        "SELECT request_fingerprint FROM model_calls WHERE idempotency_key = %s",
        ("job-0003-run",)).fetchone()[0]
    first_fp = request_fingerprint("deepseek", "deepseek-flash", MESSAGES, None)
    assert stored == first_fp
    assert calls_of(db, "job-0003-run") == 1


def test_param_change_also_counts_as_conflict(db):
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    gateway.call(MESSAGES, params={"max_tokens": 32},
                 idempotency_key="job-0004-run", idempotency_scope="ED-A")
    with pytest.raises(IdempotencyConflict):
        gateway.call(MESSAGES, params={"max_tokens": 64},
                     idempotency_key="job-0004-run", idempotency_scope="ED-A")
    assert transport.calls == 1


# ---------------------------------------------------------------- 5

def test_failed_call_replays_without_rerun(db):
    transport = CountingTransport([FakeTransport.json(402, {"error": {"message": "no balance"}})])
    gateway = build(db, transport)
    first = gateway.call(MESSAGES, idempotency_key="job-0005-run", idempotency_scope="ED-A")
    assert first.status == "failed"

    second = gateway.call(MESSAGES, idempotency_key="job-0005-run", idempotency_scope="ED-A")
    assert transport.calls == 1, "失败结果也不得自动重跑"
    assert second.replayed is True
    assert second.status == "failed"
    assert second.request_id == first.request_id


# ---------------------------------------------------------------- 6

def test_outcome_unknown_replays_without_resend(db):
    transport = CountingTransport([FakeTransport.raise_error("timeout", sent=True)])
    gateway = build(db, transport)
    first = gateway.call(MESSAGES, idempotency_key="job-0006-run", idempotency_scope="ED-A")
    assert first.status == "outcome_unknown"

    second = gateway.call(MESSAGES, idempotency_key="job-0006-run", idempotency_scope="ED-A")
    assert transport.calls == 1, "可能已计费的调用，绝不能再发一次"
    assert second.replayed is True
    assert second.status == "outcome_unknown"


# ---------------------------------------------------------------- 8

def test_same_key_in_different_scope_is_independent(db):
    transport = CountingTransport([FakeTransport.json(200, payload()),
                                   FakeTransport.json(200, payload("第二个答案"))])
    gateway = build(db, transport)
    a = gateway.call(MESSAGES, idempotency_key="job-0008-run", idempotency_scope="ED-A")
    b = gateway.call(MESSAGES, idempotency_key="job-0008-run", idempotency_scope="ED-B")

    assert transport.calls == 2, "不同业务边界应各自执行"
    assert a.request_id != b.request_id
    assert calls_of(db, "job-0008-run") == 2


def test_different_actor_with_same_key_is_isolated(db):
    transport = CountingTransport([FakeTransport.json(200, payload()),
                                   FakeTransport.json(200, payload())])
    g1 = build(db, transport, actor="agent-one")
    g2 = build(db, transport, actor="agent-two")
    r1 = g1.call(MESSAGES, idempotency_key="job-0008b-run", idempotency_scope="ED-A")
    r2 = g2.call(MESSAGES, idempotency_key="job-0008b-run", idempotency_scope="ED-A")
    assert transport.calls == 2
    assert r1.request_id != r2.request_id


# ---------------------------------------------------------------- 9

def test_without_key_every_call_is_new(db):
    transport = CountingTransport([FakeTransport.json(200, payload()),
                                   FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    r1 = gateway.call(MESSAGES)
    r2 = gateway.call(MESSAGES)
    assert transport.calls == 2
    assert r1.request_id != r2.request_id
    assert r1.replayed is False and r2.replayed is False


# ---------------------------------------------------------------- 10

def test_database_failure_prevents_sending(pg_env):
    """数据库提交失败时，绝不能出现"请求已发但没有记录"的状态。"""
    from dbtest import open_guarded

    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(conn, transport)
    conn.close()                                   # 让写入必然失败

    with pytest.raises(LedgerError):
        gateway.call(MESSAGES, idempotency_key="job-0010-run", idempotency_scope="ED-A")
    assert transport.calls == 0, "写入失败时请求必须没有发出"


# ---------------------------------------------------------------- 7. 并发

def test_concurrent_same_key_sends_only_one_request(pg_env):
    """两个独立连接同时提交同键：供应商只应收到一次请求。"""
    from dbtest import open_guarded

    settings = pg_env["settings"]
    conn_a = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    conn_b = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    transport = CountingTransport([FakeTransport.json(200, payload())])
    barrier = threading.Barrier(2)
    outcomes = []

    def worker(conn, tag):
        gateway = build(conn, transport)
        barrier.wait(timeout=10)
        try:
            result = gateway.call(MESSAGES, idempotency_key="job-0007-concurrent",
                                  idempotency_scope="ED-CONCURRENT")
            outcomes.append((tag, "success" if result.ok else result.status,
                             result.replayed))
        except IdempotentInProgress:
            outcomes.append((tag, "in_progress", False))
        except IdempotencyConflict:
            outcomes.append((tag, "conflict", False))

    threads = [threading.Thread(target=worker, args=(conn_a, "a")),
               threading.Thread(target=worker, args=(conn_b, "b"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert transport.calls == 1, "供应商请求次数必须是 1，实际 %d（outcomes=%r）" % (
        transport.calls, outcomes)
    kinds = sorted(o[1] for o in outcomes)
    assert kinds.count("success") == 1, "只能有一个获得执行权：%r" % (outcomes,)
    assert kinds[1] in ("in_progress", "success"), "另一个应拿到已有状态或处理中：%r" % (outcomes,)
    assert calls_of(conn_a, "job-0007-concurrent") == 1

    conn_a.close()
    conn_b.close()


# ---------------------------------------------------------------- in_flight 命中

def test_in_flight_key_returns_progress_without_resend(db):
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    key = "job-0009-run"
    scope = build_scope(ACTOR, "ED-A")
    fp = request_fingerprint("deepseek", "deepseek-flash", MESSAGES, None)
    Ledger(db).start_call(request_id=str(uuid.uuid4()), provider="deepseek",
                          model="deepseek-flash", actor=ACTOR,
                          idempotency_key=key, idempotency_scope=scope,
                          request_fingerprint=fp)

    with pytest.raises(IdempotentInProgress):
        gateway.call(MESSAGES, idempotency_key=key, idempotency_scope="ED-A")
    assert transport.calls == 0


# ---------------------------------------------------------------- 校验

@pytest.mark.parametrize("bad", [
    "short",                              # 太短
    "x" * 129,                            # 太长
    "has space",                          # 空格
    "-starts-with-dash",                  # 非法开头
    "有中文的键",                          # 非 ASCII
    "",
])
def test_invalid_keys_are_rejected(bad):
    with pytest.raises(InvalidIdempotencyKey):
        validate_key(bad)


def test_valid_key_shapes():
    for good in ("job-0001-run", "ED_SEL_0001:extract:v3", "a1b2c3d4"):
        assert validate_key(good) == good


def test_invalid_scopes_are_rejected():
    with pytest.raises(InvalidIdempotencyScope):
        build_scope("actor", "bad scope with spaces")
    with pytest.raises(InvalidIdempotencyScope):
        build_scope("", "ED-A")
    with pytest.raises(InvalidIdempotencyScope):
        build_scope("actor", "x" * 101)


def test_scope_combines_actor_and_business_boundary():
    assert build_scope("researcher-agent", "ED-SEL-0007") == "researcher-agent#ED-SEL-0007"
    assert build_scope("researcher-agent", None) == "researcher-agent#default"


def test_bad_key_rejected_before_any_request(db):
    transport = CountingTransport([FakeTransport.json(200, payload())])
    gateway = build(db, transport)
    with pytest.raises(InvalidIdempotencyKey):
        gateway.call(MESSAGES, idempotency_key="no")
    assert transport.calls == 0
    # 临时库是共享的，只断言本次的键没有落库
    assert calls_of(db, "no") == 0


# ---------------------------------------------------------------- 指纹

def test_fingerprint_is_stable_and_sensitive():
    a = request_fingerprint("deepseek", "m", MESSAGES, {"a": 1, "b": 2})
    b = request_fingerprint("deepseek", "m", MESSAGES, {"b": 2, "a": 1})
    assert a == b, "参数顺序不应影响指纹"
    c = request_fingerprint("deepseek", "m", MESSAGES, {"a": 1, "b": 3})
    assert a != c
    d = request_fingerprint("deepseek", "m", [{"role": "user", "content": "别的"}], None)
    assert a != d
    e = request_fingerprint("deepseek", "m2", MESSAGES, {"a": 1, "b": 2})
    assert a != e, "换模型也算不同请求"
    assert len(a) == 64
