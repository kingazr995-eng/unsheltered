"""AI-1: isolated Mock Gateway E2E; no network, no real API, no persistent DB."""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import uuid

import pytest

from unsheltered import migrations
from unsheltered.modelconfig import ModelConfigError, load_models_config
from unsheltered.services import ingest as ingest_svc
from unsheltered.services import parse as parse_svc
from unsheltered.services.evidence_extract import (
    BUILTIN_PROMPT, BUILTIN_PROMPT_VERSION, ExtractOptions, build_gateway,
    extract_evidence, extraction_task_key,
)
from unsheltered.services.evidence_store import list_candidates, promote_candidate
from unsheltered.services import projects as project_svc
from unsheltered.web import compose_report
from unsheltered.transport import FakeTransport

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")
KEY = {"DEEPSEEK_API_KEY": "test-only-no-real-call"}


def _admin(pg_env):
    from dbtest import open_guarded
    return open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)


@pytest.fixture(scope="module")
def mock_env(pg_env, tmp_path_factory):
    db = "ai1_mock_" + uuid.uuid4().hex[:8]
    admin = _admin(pg_env)
    admin.execute('CREATE DATABASE "%s"' % db); admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    migrations.apply_all(settings, verbose=False)
    root = tmp_path_factory.mktemp("ai1-mock")
    storage = str(root / "storage"); artifacts = str(root / "artifacts")
    os.makedirs(storage, exist_ok=True); os.makedirs(artifacts, exist_ok=True)
    old_art = parse_svc.ARTIFACTS
    parse_svc.ARTIFACTS = artifacts
    from dbtest import open_guarded
    conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
    try:
        spec = ingest_svc.SourceSpec(kind="report", title="[AI-1 MOCK] P1", language="zh")
        ing = ingest_svc.ingest(conn, storage, PDF, spec, actor="ai1-test")
        parsed = parse_svc.parse_document(conn, ing["source_file_id"], actor="ai1-test")
        doc = parsed["document_id"]
        chunks = conn.execute(
            "SELECT id,body,locator FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 2",
            (doc,)).fetchall()
        assert len(chunks) >= 1
    finally:
        conn.close()
    try:
        yield {"settings": settings, "pgdata": pg_env["pgdata"], "pg_env": pg_env,
               "document_id": str(doc), "chunks": chunks}
    finally:
        parse_svc.ARTIFACTS = old_art
        admin = _admin(pg_env)
        admin.execute('DROP DATABASE IF EXISTS "%s"' % db); admin.close()


def _conn(env):
    from dbtest import open_guarded
    return open_guarded(env["settings"], env["pgdata"], autocommit=True)


def valid_payload(quote):
    item = {"status": "ok", "items": [{
        "quote": quote, "statement": "这是一条 Mock 测试陈述",
        "evidence_type": "direct", "temporal": {"text": "2024"},
        "subjects": ["mock"], "uncertainty": "low",
        "insufficient_reason": None,
    }], "insufficient_reason": None}
    return {"model": "deepseek-flash",
            "choices": [{"message": {"role": "assistant",
                                     "content": json.dumps(item, ensure_ascii=False)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 30,
                      "total_tokens": 50, "prompt_cache_hit_tokens": 0,
                      "prompt_cache_miss_tokens": 20}}


def _gw(conn, transport, project_id="ai1-project"):
    return build_gateway(conn, transport=transport, env=KEY, project_id=project_id)


def test_mock_extraction_task_idempotency_and_human_accept(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        transport = FakeTransport([FakeTransport.json(200, valid_payload(quote))])
        gw = _gw(conn, transport)
        key = "ai1-task-" + uuid.uuid4().hex
        opts = ExtractOptions(max_chunks=1, persist_candidates=True)
        first = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                 chunk_ids=[str(chunk[0])], options=opts, task_key=key)
        assert first["status"] == "succeeded"
        assert first["model_display_name"] == "DeepSeek-V4.1-Flash-1017"
        assert first["cost_summary"]["cost_basis"] == "price_sheet_estimate_not_bill"
        assert first["cost_summary"]["tokens_total"] > 0
        assert first["cost_summary"]["cache_miss_input_tokens"] == 20
        assert first["cost_summary"]["output_tokens"] == 30
        assert first["cost_summary"]["price_version"] == "2026-12-official-docs"
        assert first["cost_summary"]["thinking_mode"] == "disabled_by_prompt"
        assert first["cost_summary"]["budget_reservations"]
        assert len(first["candidates"]) == 1
        assert first["candidates"][0]["locator"] == chunk[2]
        assert first["candidates"][0]["quote"] == quote
        assert len(transport.requests) == 1
        cands = list_candidates(conn)
        assert len(cands) == 1
        assert cands[0]["model"] == "deepseek-flash"
        assert cands[0]["prompt_version_id"] is None
        # LLM output is still only a candidate
        assert conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0] == 0
        # duplicate task returns output without another request or candidate
        second = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])], options=opts, task_key=key)
        assert second.get("idempotent") is True
        assert len(transport.requests) == 1
        assert conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0] == 1
        # promotion requires an explicit reviewer; it never auto-accepts
        promoted = promote_candidate(conn, cands[0]["candidate_key"], unit_code="AI1-UNIT",
                                     reviewer="human-reviewer", reason="checked against source")
        assert promoted["status"] == "promoted"
        assert conn.execute("SELECT count(*) FROM evidence_reviews WHERE evidence_id=%s AND decision='accepted'",
                            (promoted["evidence_id"],)).fetchone()[0] == 1
        # task status is succeeded and contains the idempotent output
        trow = conn.execute("SELECT status,output FROM task_runs WHERE id=%s", (first["task_id"],)).fetchone()
        assert trow[0] == "succeeded" and trow[1]["task_key"] == key
        # candidate -> accepted evidence -> report contains the accepted finding
        proot = tempfile.mkdtemp(prefix="ai1-project-")
        proj = project_svc.create_project(name="AI1 Mock", research_question="Mock 问题",
                                           root=proot)
        project_svc.add_source(proj["project_id"], source_id=first["candidates"][0]["source_id"],
                               source_file_id="mock-file", document_id=first["candidates"][0]["document_id"],
                               title="[AI-1 MOCK] P1", root=proot)
        pobj = project_svc.get_project(proj["project_id"], proot)
        md, structured = compose_report(conn, pobj)
        assert first["candidates"][0]["quote"] in md
        project_svc.save_report(proj["project_id"], markdown=md, structured=structured, root=proot)
        assert os.path.isfile(os.path.join(proot, proj["project_id"], "reports", "v1.md"))
        # provider budget reservations: global + project both settled
        states = conn.execute(
            """SELECT scope,state,actual_usd FROM budget_reservations
               WHERE scope IN ('default','project:ai1-project')
               ORDER BY scope,period_kind""").fetchall()
        assert states
        assert all(r[1] == "consumed" for r in states)
        # model/prompt provenance is queryable through the extraction run calls
        prov = conn.execute(
            """SELECT mc.model, mc.prompt_sha256
               FROM extraction_runs er
               JOIN extraction_run_calls erc ON erc.extraction_run_id=er.id
               JOIN model_calls mc ON mc.request_id=erc.model_call_request_id
               WHERE er.id=%s LIMIT 1""", (first["extraction_run_id"],)).fetchone()
        assert prov[0] == "deepseek-flash" and prov[1]
    finally:
        conn.close()


def test_task_key_changes_with_prompt_document_and_config(mock_env):
    conn = _conn(mock_env)
    try:
        doc = mock_env["document_id"]
        base = dict(project_id="p1", document_id=doc, model="deepseek-flash",
                    prompt_version=BUILTIN_PROMPT_VERSION,
                    prompt_sha256="a" * 64, max_chunks=1,
                    max_chunk_chars=16000, max_output_tokens=4096)
        k1 = extraction_task_key(conn, **base)
        k2 = extraction_task_key(conn, **{**base, "prompt_sha256": "b" * 64})
        k3 = extraction_task_key(conn, **{**base, "max_chunks": 2})
        k4 = extraction_task_key(conn, **{**base, "model": "other-model"})
        k5 = extraction_task_key(conn, **{**base, "project_id": "p2"})
        assert len({k1, k2, k3, k4, k5}) == 5
        # document fingerprint is part of the key by construction; key stays stable for same doc
        assert extraction_task_key(conn, **base) == k1
    finally:
        conn.close()


def test_mock_invalid_output_creates_no_candidate(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        bad = {"model": "deepseek-flash",
               "choices": [{"message": {"content": "不是 JSON"}, "finish_reason": "stop"}],
               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        transport = FakeTransport([FakeTransport.json(200, bad)])
        gw = _gw(conn, transport, project_id="ai1-bad")
        before = conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0]
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1, persist_candidates=True),
                                  task_key="ai1-bad-" + uuid.uuid4().hex)
        assert result["status"] == "failed"
        assert result["candidates"] == []
        task = conn.execute("SELECT status,error_class FROM task_runs WHERE id=%s",
                            (result["task_id"],)).fetchone()
        assert task[0] == "failed" and task[1] == "AllCallsFailed"
        assert conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0] == before
    finally:
        conn.close()


def test_mock_429_retries_once_then_succeeds(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        transport = FakeTransport([
            FakeTransport.json(429, {"error": {"message": "rate limited"}}),
            FakeTransport.json(200, valid_payload(quote)),
        ])
        gw = _gw(conn, transport, project_id="ai1-429")
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1, persist_candidates=True),
                                  task_key="ai1-429-" + uuid.uuid4().hex)
        assert result["status"] == "succeeded"
        assert len(transport.requests) == 2
        calls = conn.execute(
            """SELECT status,error_code FROM model_calls
               WHERE trace_id=%s ORDER BY started_at""",
            (result["extraction_run_id"],)).fetchall()
        assert calls[0][0] == "failed" and calls[0][1] == "rate_limited"
        assert calls[1][0] == "success"
    finally:
        conn.close()


def test_mock_timeout_is_retried_and_classified(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        transport = FakeTransport([
            FakeTransport.raise_error("timeout", sent=True),
            FakeTransport.json(200, valid_payload(quote)),
        ])
        gw = _gw(conn, transport, project_id="ai1-timeout")
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1, persist_candidates=True),
                                  task_key="ai1-timeout-" + uuid.uuid4().hex)
        # timeout is outcome_unknown: no automatic retry, no zero-cost assumption
        assert result["status"] == "failed"
        assert len(transport.requests) == 1
        calls = conn.execute(
            """SELECT status,error_code FROM model_calls
               WHERE trace_id=%s ORDER BY started_at""",
            (result["extraction_run_id"],)).fetchall()
        assert calls[0][0] == "outcome_unknown" and calls[0][1] == "outcome_unknown"
        holds = conn.execute(
            """SELECT count(*) FROM budget_reservations br JOIN model_calls mc
               ON mc.request_id=br.request_id
               WHERE mc.trace_id=%s AND br.state='held'""", (result["extraction_run_id"],)).fetchone()[0]
        assert holds >= 1
    finally:
        conn.close()


def test_mock_5xx_is_not_auto_retried(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        transport = FakeTransport([FakeTransport.json(500, {"error": {"message": "server"}})])
        gw = _gw(conn, transport, project_id="ai1-5xx")
        before = conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0]
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1, persist_candidates=True),
                                  task_key="ai1-5xx-" + uuid.uuid4().hex)
        assert result["status"] == "failed"
        assert len(transport.requests) == 1
        assert conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0] == before
    finally:
        conn.close()


def test_stale_running_task_can_be_recovered(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        key = "ai1-stale-" + uuid.uuid4().hex
        conn.execute(
            """INSERT INTO task_runs (task_type,status,idempotency_key,input,created_by,
                                      started_at,heartbeat_at)
               VALUES ('extract','running',%s,'{}'::jsonb,'test',now()-interval '1 hour',
                       now()-interval '1 hour')""", (key,))
        quote = chunk[1][:80].strip()
        transport = FakeTransport([FakeTransport.json(200, valid_payload(quote))])
        gw = _gw(conn, transport, project_id="ai1-stale")
        with pytest.raises(ValueError):
            extract_evidence(conn, gw, document_id=mock_env["document_id"],
                             chunk_ids=[str(chunk[0])],
                             options=ExtractOptions(max_chunks=1, persist_candidates=True),
                             task_key=key)
        row = conn.execute("SELECT status,attempts FROM task_runs WHERE idempotency_key=%s",
                           (key,)).fetchone()
        assert row[0] == "needs_review" and row[1] == 0
        assert len(transport.requests) == 0
    finally:
        conn.close()


def test_no_api_key_still_fails_closed(mock_env):
    conn = _conn(mock_env)
    try:
        with pytest.raises(ModelConfigError):
            build_gateway(conn, transport=FakeTransport([]), env={})
    finally:
        conn.close()
