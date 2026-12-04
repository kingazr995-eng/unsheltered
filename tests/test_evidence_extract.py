"""G2-C-02A：AI Evidence 提取/校验测试（临时数据库，不写持久库）。"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os

import pytest

from unsheltered import migrations
from unsheltered.errors import ErrorCode, ProviderError
from unsheltered.gateway import Gateway
from unsheltered.ledger import Ledger
from unsheltered.modelconfig import load_holidays, load_models_config
from unsheltered.pricing import PriceTable
from unsheltered.providers.base import ChatCompletion, Usage
from unsheltered.services.evidence_extract import (
    ExtractOptions, build_gateway, extract_evidence,
)
from unsheltered.services.evidence_validate import validate_output

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")
BODY = "2024年甘南州地区生产总值256.33亿元，按不变价格计算比上年增长3.8%。"
BODY2 = "2025年甘南州地区生产总值275.62亿元，按不变价格计算比上年增长5.4%。"


def _admin(pg_env):
    from dbtest import open_guarded
    return open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)


@pytest.fixture(scope="module")
def env(pg_env):
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "g2c_extract_test"')
    admin.execute('CREATE DATABASE "g2c_extract_test"')
    admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db="g2c_extract_test")
    migrations.apply_all(settings, verbose=False)
    from dbtest import open_guarded
    conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    try:
        sid = conn.execute("""INSERT INTO sources (kind,title,year,language)
                             VALUES ('report','[TEST DATA] extraction fixture',2024,'zh')
                             RETURNING id""").fetchone()[0]
        sha = "c" * 64
        sfid = conn.execute("""INSERT INTO source_files
            (source_id,sha256,size_bytes,mime,storage_path)
            VALUES (%s,%s,10,'text/plain','/tmp/g2c-extract') RETURNING id""",
            (sid, sha)).fetchone()[0]
        did = conn.execute("""INSERT INTO documents
            (source_id,source_file_id,file_sha256,version,is_current,kind,parser,
             page_count,status,language)
            VALUES (%s,%s,%s,1,true,'manual','manual',1,'parsed','zh') RETURNING id""",
            (sid, sfid, sha)).fetchone()[0]
        def chunk(ordinal, page, body):
            sql = """INSERT INTO chunks
                (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
                VALUES (%s,%s,'paragraph',%s,0,%s,%s,%s,%s,%s::jsonb) RETURNING id"""
            return conn.execute(sql, (did, ordinal, body, len(body), page, page,
                                      "p.%d" % page,
                                      json.dumps([[0, len(body)]]))).fetchone()[0]
        c1, c2 = chunk(0, 1, BODY), chunk(1, 2, BODY2)
        conn.execute("""INSERT INTO prompt_keys (key,owner_role,description)
                        VALUES ('test.evidence','researcher','test')""")
        prompt_sql = """INSERT INTO prompt_versions
            (prompt_key,version,body,body_sha256,variables,params,status,changelog,created_by,activated_at)
            VALUES ('test.evidence','1',%s,%s,'[]'::jsonb,'{}'::jsonb,'active','test','test',now())
            RETURNING id"""
        prompt = conn.execute(prompt_sql,
                              ("test prompt", hashlib.sha256(b"test prompt").hexdigest())).fetchone()[0]
    finally:
        conn.close()
    yield {"settings": settings, "pgdata": pg_env["pgdata"], "pg_env": pg_env,
           "source_id": str(sid), "document_id": str(did), "chunk1": str(c1),
           "chunk2": str(c2), "prompt_version_id": str(prompt)}
    admin = _admin(pg_env)
    admin.execute('DROP DATABASE IF EXISTS "g2c_extract_test"')
    admin.close()


def _conn(env):
    from dbtest import open_guarded
    return open_guarded(env["settings"], env["pgdata"], autocommit=True)


class FakeProvider:
    """测试用 ChatProvider：不联网；provider 名复用已登记供应商，结果标记 fake。"""
    name = "deepseek"
    model_name = "deepseek-flash"

    def __init__(self, outputs):
        self.outputs = list(outputs)

    def chat(self, messages, params=None, timeout_s=None):
        item = self.outputs.pop(0)
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return ChatCompletion(text=text, finish_reason="stop",
                              usage=Usage(cache_hit_input=0, cache_miss_input=10,
                                          output=10, total=20),
                              http_status=200, model=self.model_name,
                              response_model=self.model_name)


def _gateway(conn, provider):
    cfg = load_models_config(MODELS_YAML)
    return Gateway(provider=provider, ledger=Ledger(conn),
                   prices=PriceTable.load(conn, "deepseek", "deepseek-flash"),
                   pricing=cfg.pricing, holidays=load_holidays(cfg.pricing.holidays_file),
                   actor="g2c-test", conn=conn)


def _valid(quote=BODY, statement="2024年甘南州地区生产总值为256.33亿元。",
           etype="direct", uncertainty="low"):
    return {"status": "ok", "items": [{
        "quote": quote, "statement": statement, "evidence_type": etype,
        "temporal": {"text": "2024年", "start_year": 2024, "end_year": 2024},
        "subjects": ["甘南州"], "uncertainty": uncertainty,
        "insufficient_reason": None}]}


def _run(conn, env, outputs, **options):
    gateway = _gateway(conn, FakeProvider(outputs))
    opts = ExtractOptions(actor="g2c-test", provider_kind="fake", retry_failed=False)
    for key, value in options.items():
        setattr(opts, key, value)
    return extract_evidence(conn, gateway, document_id=env["document_id"],
                            prompt_version_id=env["prompt_version_id"],
                            chunk_ids=[env["chunk1"]], options=opts,
                            provider_kind="fake")


def test_normal_extraction_binds_source_and_persists_run(env):
    conn = _conn(env)
    try:
        result = _run(conn, env, [_valid()])
        assert result["status"] == "succeeded"
        assert result["provider_kind"] == "fake"
        assert result["candidates"]
        cand = result["candidates"][0]
        assert cand["source_id"] == env["source_id"]
        assert cand["document_id"] == env["document_id"]
        assert cand["chunk_id"] == env["chunk1"]
        assert cand["locator"] == "p.1"
        assert cand["page_start"] == 1
        assert cand["quote"] == BODY
        assert cand["requires_human_review"] is True
        assert result["candidates"][0]["validation_status"] == "valid"
        assert result["extraction_run"]["status"] == "succeeded"
        row = conn.execute("SELECT status,candidates_kept FROM extraction_runs WHERE id=%s",
                           (result["extraction_run_id"],)).fetchone()
        assert row == ("succeeded", 1)
        assert conn.execute("SELECT count(*) FROM extraction_run_calls WHERE extraction_run_id=%s",
                            (result["extraction_run_id"],)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0] == 0
    finally:
        conn.close()


def test_insufficient_and_invalid_json(env):
    conn = _conn(env)
    try:
        ins = _run(conn, env, [{"status": "insufficient", "items": [],
                                "insufficient_reason": "没有足够证据"}])
        assert ins["status"] == "partial"
        assert ins["candidates"] == []
        inv = _run(conn, env, ["not-json"])
        assert inv["status"] == "failed"
        assert inv["failures"][0]["reason"] == "validation"
        assert inv["extraction_run"]["error_class"] == "AllCallsFailed"
    finally:
        conn.close()


def test_invalid_fields_and_self_reported_identity(env):
    conn = _conn(env)
    try:
        bad_quote = _valid(quote="原文中不存在的句子")
        r = _run(conn, env, [bad_quote])
        assert r["candidates"] == []
        assert r["status"] == "failed"
        bad_id = _valid()
        bad_id["items"][0]["source_id"] = env["source_id"]
        r2 = _run(conn, env, [bad_id])
        assert r2["candidates"] == []
        bad_page = _valid()
        bad_page["items"][0]["page"] = 1
        assert _run(conn, env, [bad_page])["candidates"] == []
        bad_num = _valid(statement="2024年甘南州地区生产总值为999.99亿元。")
        r3 = _run(conn, env, [bad_num])
        assert r3["candidates"] == []
    finally:
        conn.close()


def test_partial_failure_and_retry(env):
    conn = _conn(env)
    try:
        gateway = _gateway(conn, FakeProvider([_valid(), "not-json"]))
        opts = ExtractOptions(actor="g2c-test", provider_kind="fake", retry_failed=False)
        r = extract_evidence(conn, gateway, document_id=env["document_id"],
                             prompt_version_id=env["prompt_version_id"],
                             chunk_ids=[env["chunk1"], env["chunk2"]],
                             options=opts, provider_kind="fake")
        assert r["status"] == "partial"
        assert len(r["candidates"]) == 1
        assert len(r["failures"]) == 1
        assert r["extraction_run"]["calls_total"] == 2
    finally:
        conn.close()


def test_provider_429_and_timeout_are_recorded(env):
    conn = _conn(env)
    try:
        err = ProviderError(ErrorCode.RATE_LIMITED, "429", http_status=429)
        r = _run(conn, env, [err])
        assert r["status"] == "failed"
        assert r["calls"][0]["status"] == "failed"
        unknown = ProviderError(ErrorCode.OUTCOME_UNKNOWN, "timeout")
        r2 = _run(conn, env, [unknown])
        assert r2["calls"][0]["status"] == "unknown"
    finally:
        conn.close()


def test_api_key_missing_refuses_real_gateway(env):
    from unsheltered.modelconfig import ModelConfigError
    conn = _conn(env)
    try:
        with pytest.raises(ModelConfigError):
            build_gateway(conn, actor="g2c-test", env={})
    finally:
        conn.close()


def test_validator_rejects_unknown_fields_and_limits():
    out = validate_output(json.dumps({
        "status": "ok", "items": [{"quote": BODY, "statement": "x",
                                   "evidence_type": "direct", "subjects": [],
                                   "uncertainty": "low", "source_id": "x"}],
        "extra": 1}), BODY)
    assert out["status"] == "invalid"
    codes = {e["code"] for e in out["errors"]}
    assert "unknown_field" in codes or "model_supplied_identity" in codes


def test_validator_no_model_page_is_bound():
    out = validate_output(json.dumps({
        "status": "ok", "items": [{"quote": BODY, "statement": "规模以上工业增加值增长",
                                   "evidence_type": "direct", "subjects": [],
                                   "uncertainty": "low", "page_start": 1}],
    }), BODY)
    assert out["status"] == "invalid"
    assert any(e["code"] == "model_supplied_identity" for e in out["errors"])


def test_validator_insufficient_requires_reason():
    out = validate_output(json.dumps({"status": "insufficient", "items": []}), BODY)
    assert out["status"] == "invalid"


def test_validator_non_continuous_quote():
    out = validate_output(json.dumps({
        "status": "ok", "items": [{"quote": "2024年甘南州地区生产总值2025年",
                                   "statement": "x", "evidence_type": "direct",
                                   "subjects": [], "uncertainty": "low"}],
    }), BODY)
    assert out["status"] == "invalid"
    assert any(e["code"] == "quote_not_in_chunk" for e in out["errors"])


def test_local_retry_after_provider_error(env):
    conn = _conn(env)
    try:
        err = ProviderError(ErrorCode.RATE_LIMITED, "429", http_status=429)
        gateway = _gateway(conn, FakeProvider([err, _valid()]))
        opts = ExtractOptions(actor="g2c-test", provider_kind="fake", retry_failed=True)
        r = extract_evidence(conn, gateway, document_id=env["document_id"],
                             prompt_version_id=env["prompt_version_id"],
                             chunk_ids=[env["chunk1"]], options=opts,
                             provider_kind="fake")
        assert r["status"] == "succeeded"
        assert len(r["candidates"]) == 1
        assert conn.execute("SELECT count(*) FROM model_calls WHERE provider='deepseek'").fetchone()[0] >= 2
    finally:
        conn.close()


def test_model_call_idempotency_at_gateway(env):
    conn = _conn(env)
    try:
        gateway = _gateway(conn, FakeProvider([_valid()]))
        messages = [{"role": "user", "content": "same"}]
        first = gateway.call(messages, idempotency_key="evidence_extract:test:1",
                             idempotency_scope="evidence_extraction")
        second = gateway.call(messages, idempotency_key="evidence_extract:test:1",
                              idempotency_scope="evidence_extraction")
        assert first.ok and second.replayed is True
        assert second.request_id == first.request_id
    finally:
        conn.close()
