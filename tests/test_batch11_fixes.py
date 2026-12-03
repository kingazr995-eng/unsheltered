"""Batch 1.1 回归测试：五处修复 + 账本独立性。

对应审批要求的十条：
1. HTTP 200 + 空 content + usage 有效；
2. HTTP 200 + RESPONSE_INVALID + 供应商费用有记录；
3. HTTP 200 + finish_reason=length；
4. HTTP 状态保留；
5. 响应模型 ID 不一致；
6. 响应模型 ID 缺失；
7. usage 缺失时不伪造费用；
8. 业务失败与供应商成本独立记录；
9. 原有 Phase 1 约束继续生效；
10. 历史迁移文件未被修改。
"""
from __future__ import annotations

import hashlib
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
MIGRATIONS = os.path.join(ROOT, "migrations")
KEY = "test-key"
MESSAGES = [{"role": "user", "content": "测试问题"}]
PEAK_CLOCK = lambda: datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc)   # noqa: E731


@pytest.fixture
def db(pg_env):
    from dbtest import open_guarded

    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    yield conn
    conn.close()


def payload(*, content="答案", finish_reason="stop", usage=True,
            echo_model="deepseek-flash", hit=0, miss=12, out=16):
    body = {
        "choices": [{"index": 0,
                     "message": {"role": "assistant", "content": content},
                     "finish_reason": finish_reason}],
    }
    if echo_model is not None:
        body["model"] = echo_model
    if usage:
        body["usage"] = {"prompt_tokens": hit + miss, "completion_tokens": out,
                         "total_tokens": hit + miss + out,
                         "prompt_cache_hit_tokens": hit,
                         "prompt_cache_miss_tokens": miss}
    return body


def build(db, response, params=None):
    cfg = modelconfig.load_models_config(MODELS_YAML)
    transport = FakeTransport([response])
    provider = build_provider(cfg, transport, env={"DEEPSEEK_API_KEY": KEY})
    gateway = Gateway(
        provider=provider, ledger=Ledger(db),
        prices=PriceTable.load(db, "deepseek", "deepseek-flash"),
        pricing=cfg.pricing, holidays=load_holidays(cfg.pricing.holidays_file),
        actor="batch11-test", conn=db, clock=PEAK_CLOCK,
    )
    return gateway, transport


def usage_rows(db, request_id):
    return Ledger(db).fetch_provider_usage(request_id)


# ---------------------------------------------------------------- 1 + 2 + 4

def test_empty_content_with_valid_usage_records_provider_spend(db):
    """200 + 空内容 + usage 有效：业务失败，但供应商花费必须留下。"""
    gateway, _ = build(db, FakeTransport.json(200, payload(content="")))
    result = gateway.call(MESSAGES)

    assert result.status == "failed"
    assert result.error.code.value == "RESPONSE_INVALID"
    assert result.error.http_status == 200, "解析失败也必须保留 HTTP 状态"

    call = Ledger(db).fetch(f"{result.request_id}")
    assert call["status"] == "failed"
    assert call["http_status"] == 200, "账本里不能是 None"
    assert call["cost_estimated"] is None, "Phase 1 约束：失败行不得有费用"

    rows = usage_rows(db, result.request_id)
    assert len(rows) == 1
    row = rows[0]
    assert row["usage_source"] == "provider_response"
    assert (row["cache_hit_input"], row["cache_miss_input"], row["output_tokens"],
            row["total_tokens"]) == (0, 12, 16, 28)
    # 12 × 0.300 + 16 × 1.200（峰时，单位每百万）
    assert row["cost_estimated"] == Decimal("0.00002280")
    assert row["price_version"] == "2026-12-official-docs"
    assert row["time_band"] == "peak"


def test_business_failure_and_provider_cost_are_independent(db):
    gateway, _ = build(db, FakeTransport.json(200, payload(content="")))
    result = gateway.call(MESSAGES)
    call = Ledger(db).fetch(f"{result.request_id}")
    usage = usage_rows(db, result.request_id)[0]

    assert call["status"] == "failed" and call["cost_estimated"] is None
    assert usage["usage_source"] == "provider_response" and usage["cost_estimated"] > 0


# ---------------------------------------------------------------- 3

def test_truncated_response_is_flagged(db, caplog):
    gateway, _ = build(db, FakeTransport.json(200, payload(finish_reason="length")))
    with caplog.at_level("WARNING", logger="unsheltered.gateway"):
        result = gateway.call(MESSAGES)

    assert result.ok, "有内容就算成功，但必须标记不完整"
    assert result.completion.truncated is True
    assert any("response_truncated" in w for w in result.warnings)

    row = usage_rows(db, result.request_id)[0]
    assert row["finish_reason"] == "length"
    assert row["truncated"] is True
    assert any("response_truncated" in r.message for r in caplog.records)


def test_untruncated_response_is_not_flagged(db):
    gateway, _ = build(db, FakeTransport.json(200, payload(finish_reason="stop")))
    result = gateway.call(MESSAGES)
    assert result.completion.truncated is False
    assert not any("response_truncated" in w for w in result.warnings)
    assert usage_rows(db, result.request_id)[0]["truncated"] is False


# ---------------------------------------------------------------- 5 + 6

def test_response_model_mismatch_fails_closed(db):
    """A4：响应模型与请求不一致 → 业务失败，内容不交付，但供应商用量与费用保留。"""
    gateway, _ = build(db, FakeTransport.json(
        200, payload(echo_model="deepseek-other")))
    result = gateway.call(MESSAGES)

    assert result.status == "failed", "mismatch 必须失败关闭"
    assert result.ok is False
    assert result.completion is None, "内容不得交付给上层业务处理"
    assert result.error.code.value == "MODEL_IDENTITY_MISMATCH"
    assert result.error.http_status == 200, "HTTP 状态仍要保留"

    call = Ledger(db).fetch(result.request_id)
    assert call["status"] == "failed"
    assert call["cost_estimated"] is None, "Phase 1 约束：失败行不得有费用"

    row = usage_rows(db, result.request_id)[0]
    assert row["request_model"] == "deepseek-flash"
    assert row["response_model"] == "deepseek-other"
    assert row["response_model_state"] == "mismatch"
    assert row["cost_estimated"] > 0, "供应商侧费用必须保留（钱确实花了）"
    assert row["usage_source"] == "provider_response"


def test_mismatch_usage_is_still_recorded_with_tokens(db):
    gateway, _ = build(db, FakeTransport.json(200, payload(echo_model="other-model")))
    result = gateway.call(MESSAGES)
    row = usage_rows(db, result.request_id)[0]
    assert (row["cache_hit_input"], row["cache_miss_input"],
            row["output_tokens"]) == (0, 12, 16)
    assert row["cost_estimated"] == Decimal("0.00002280")


def test_missing_response_model_is_marked_unverified(db):
    gateway, _ = build(db, FakeTransport.json(200, payload(echo_model=None)))
    result = gateway.call(MESSAGES)

    assert result.ok is True, "missing 按批准策略允许交付"
    assert result.completion is not None
    row = usage_rows(db, result.request_id)[0]
    assert row["response_model"] is None, "缺失就不填，不得自行补上"
    assert row["response_model_state"] == "missing"
    assert any("response_model_missing" in w for w in result.warnings)


def test_matched_response_model_has_no_warning(db):
    gateway, _ = build(db, FakeTransport.json(200, payload()))
    result = gateway.call(MESSAGES)
    assert usage_rows(db, result.request_id)[0]["response_model_state"] == "matched"
    assert result.warnings == ()


# ---------------------------------------------------------------- 7

def test_missing_usage_is_not_fabricated(db):
    gateway, _ = build(db, FakeTransport.json(200, payload(usage=False)))
    result = gateway.call(MESSAGES)

    assert result.status == "failed"
    assert "usage" in result.error.safe_message

    row = usage_rows(db, result.request_id)[0]
    assert row["usage_source"] == "provider_no_usage"
    for column in ("cache_hit_input", "cache_miss_input", "output_tokens",
                   "total_tokens", "cost_estimated"):
        assert row[column] is None, "缺少 usage 时 %s 必须为 NULL" % column
    assert Ledger(db).fetch(result.request_id)["cost_estimated"] is None


def test_no_response_marks_no_response_source(db):
    gateway, _ = build(db, FakeTransport.raise_error("timeout", sent=True))
    result = gateway.call(MESSAGES)
    assert result.status == "outcome_unknown"
    row = usage_rows(db, result.request_id)[0]
    assert row["usage_source"] == "no_response"
    assert row["cost_estimated"] is None


def test_http_error_marks_http_error_source(db):
    gateway, _ = build(db, FakeTransport.json(402, {"error": {"message": "no balance"}}))
    result = gateway.call(MESSAGES)
    row = usage_rows(db, result.request_id)[0]
    assert row["usage_source"] == "http_error"
    assert row["cost_estimated"] is None
    assert Ledger(db).fetch(result.request_id)["http_status"] == 402


# ---------------------------------------------------------------- 9

def test_phase1_constraints_still_hold(db):
    """新表不得让老约束失效：成功必须有费用、失败必须没有费用。"""
    import psycopg

    Ledger(db).start_call(request_id=str(uuid.uuid4()), provider="deepseek",
                          model="deepseek-flash", actor="t")
    with pytest.raises(psycopg.Error) as exc:
        with db.transaction():
            db.execute("""INSERT INTO model_calls (request_id, provider, model, status, actor,
                          finished_at, cost_estimated)
                          VALUES (%s,'deepseek','deepseek-flash','failed','t',now(),0.5)""",
                       (str(uuid.uuid4()),))
    assert "cost_null_when_not_success" in str(exc.value)


def test_provider_usage_is_append_only(db):
    import psycopg

    gateway, _ = build(db, FakeTransport.json(200, payload()))
    result = gateway.call(MESSAGES)
    with pytest.raises(psycopg.Error) as exc:
        with db.transaction():
            db.execute("UPDATE provider_usage SET output_tokens = 999 WHERE request_id = %s",
                       (result.request_id,))
    assert "追加型表" in str(exc.value)


def test_thinking_config_is_recorded(db):
    gateway, _ = build(db, FakeTransport.json(200, payload()))
    result = gateway.call(MESSAGES, params={"thinking": {"type": "disabled"}})
    row = usage_rows(db, result.request_id)[0]
    assert row["usage_source"] == "provider_response"
    stored = db.execute("SELECT thinking_effective FROM provider_usage WHERE request_id=%s",
                        (result.request_id,)).fetchone()[0]
    assert stored == {"type": "disabled"}


# ---------------------------------------------------------------- 10

def test_historical_migrations_are_unchanged(db):
    """001—012 的 checksum 必须与文件当前内容一致：历史迁移未被修改。"""
    rows = db.execute(
        "SELECT version, checksum FROM schema_migrations ORDER BY version").fetchall()
    historical = [(v, c) for v, c in rows if v < "013"]
    assert len(historical) == 12

    for version, recorded in historical:
        path = os.path.join(MIGRATIONS, version)
        assert os.path.exists(path), "迁移文件丢失：%s" % version
        with open(path, "rb") as fh:
            actual = hashlib.sha256(fh.read()).hexdigest()
        assert actual == recorded, "迁移 %s 的内容与执行时不一致（历史被修改）" % version


def test_migration_013_exists_and_is_applied(db):
    version, checksum = db.execute(
        "SELECT version, checksum FROM schema_migrations WHERE version LIKE '013%'").fetchone()
    assert version.startswith("013_provider_usage")
    with open(os.path.join(MIGRATIONS, version), "rb") as fh:
        assert hashlib.sha256(fh.read()).hexdigest() == checksum
