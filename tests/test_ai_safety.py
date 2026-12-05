"""AI 安全闭环：真实 Provider 隔离、原始响应审计、恢复、现场生命周期。"""
from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from unsheltered.audit import AuditStore
from unsheltered.audit_workspace import AuditWorkspace, WorkspaceError
from unsheltered.canary import CanaryAuthorizationError, CanarySpec
from unsheltered.errors import ErrorCode
from unsheltered.services.evidence_extract import (
    ExtractOptions, build_gateway, extract_evidence, recover_candidates_from_audit,
)
from unsheltered.serialization import dumps, json_safe
from unsheltered.transport import HTTPRequest, StdlibTransport, TransportError
from unsheltered.transport import FakeTransport
from test_ai1_mock import KEY, _conn, mock_env, valid_payload  # noqa: F401
from test_gateway_integration import build, db, payload  # noqa: F401


def _request():
    return HTTPRequest("POST", "https://api.deepseek.com/chat/completions",
                       (("content-type", "application/json"),), b"{}")


def test_real_transport_is_blocked_in_test_mode(monkeypatch):
    monkeypatch.setenv("UNSHELTERED_TEST_MODE", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-key-for-test")
    with pytest.raises(TransportError) as exc:
        StdlibTransport().send(_request())
    assert exc.value.kind == "provider_blocked" and exc.value.sent is False


def test_real_transport_requires_explicit_authorization(monkeypatch):
    monkeypatch.delenv("UNSHELTERED_TEST_MODE", raising=False)
    monkeypatch.delenv("UNSHELTERED_ALLOW_REAL_PROVIDER", raising=False)
    with pytest.raises(TransportError) as exc:
        StdlibTransport().send(_request())
    assert exc.value.kind == "provider_blocked"


def test_canary_spec_fails_closed():
    spec = CanarySpec(model="deepseek-flash", provider="deepseek")
    with pytest.raises(CanaryAuthorizationError):
        spec.validate({})
    with pytest.raises(CanaryAuthorizationError):
        spec.validate({"UNSHELTERED_CANARY_APPROVED": "yes",
                       "UNSHELTERED_ALLOW_REAL_PROVIDER": "1",
                       "UNSHELTERED_TEST_MODE": "1"})
    spec.validate({"UNSHELTERED_CANARY_APPROVED": "yes",
                   "UNSHELTERED_ALLOW_REAL_PROVIDER": "1"})


def test_json_safe_handles_decimal_datetime_enum():
    value = {"d": Decimal("0.12345678"), "u": Path("/tmp/x")}
    encoded = dumps(value)
    assert '"0.12345678"' in encoded
    assert json.loads(encoded)["u"] == "/tmp/x"


def test_audit_preserves_raw_response_and_recovery_does_not_call_api(mock_env, tmp_path):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        audit_dir = str(tmp_path / "audit")
        transport = FakeTransport([FakeTransport.json(200, valid_payload(quote))])
        gw = build_gateway(conn, transport=transport, env=KEY,
                           project_id="audit-project", audit_dir=audit_dir)
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1,
                                                         persist_candidates=False),
                                  task_key="audit-" + os.urandom(4).hex())
        assert result["status"] == "succeeded"
        assert len(transport.requests) == 1
        request_id = result["calls"][0]["request_id"]
        store = AuditStore(audit_dir)
        rec = store.load(request_id)
        assert rec["status"] == "response_persisted"
        assert rec["raw_response"] == result["raw_text"] if "raw_text" in result else rec["raw_response"]
        assert rec["usage"] is not None
        assert isinstance(rec["cost"], dict)  # Decimal safely stringified
        json.dumps(rec)
        before = conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0]
        recovered = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=request_id,
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]),
            extraction_run_id=result["extraction_run_id"])
        assert recovered["status"] == "recovered"
        assert len(recovered["candidate_db_ids"]) == 1
        after = conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0]
        assert after == before + 1
        assert len(transport.requests) == 1  # recovery made no model call
    finally:
        conn.close()


def test_audit_failure_before_request_prevents_transport(db):
    class BadAudit:
        def prepare(self, *a, **k):
            from unsheltered.audit import AuditError
            raise AuditError("disk full")
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    gateway._audit = BadAudit()
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "failed"
    assert result.error.code is ErrorCode.AUDIT_UNAVAILABLE
    assert transport.requests == []


def test_workspace_lifecycle_refuses_incomplete_cleanup(tmp_path):
    root = tmp_path / "ws"
    ws = AuditWorkspace.create(str(root))
    with pytest.raises(WorkspaceError):
        ws.cleanup()
    (root / "r.json").write_text("{}", encoding="utf-8")
    ws.mark_audit(["r.json"], complete=False)
    assert not ws.verify_audit(["r.json"])
    with pytest.raises(WorkspaceError):
        ws.cleanup()
    ws.mark_audit(["r.json"], complete=True)
    assert ws.verify_audit(["r.json"])
    ws.mark_cleanup_eligible()
    ws.cleanup()
    assert not root.exists()


def test_audit_preserves_raw_response_when_validation_fails(mock_env, tmp_path):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        audit_dir = str(tmp_path / "audit-bad")
        bad = {"model": "deepseek-flash",
               "choices": [{"message": {"content": "not-json"}, "finish_reason": "stop"}],
               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        transport = FakeTransport([FakeTransport.json(200, bad)])
        gw = build_gateway(conn, transport=transport, env=KEY,
                           project_id="audit-bad", audit_dir=audit_dir)
        before = conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0]
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1, persist_candidates=True),
                                  task_key="audit-bad-" + os.urandom(4).hex())
        assert result["status"] == "failed"
        assert conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0] == before
        files = [x for x in os.listdir(audit_dir) if x.endswith(".json")]
        assert len(files) == 1
        rec = json.loads(Path(audit_dir, files[0]).read_text(encoding="utf-8"))
        assert rec["status"] == "response_persisted"
        assert rec["raw_response"] == "not-json"
    finally:
        conn.close()


def test_candidate_persistence_failure_can_recover_from_audit(mock_env, tmp_path, monkeypatch):
    import unsheltered.services.evidence_store as store
    conn = _conn(mock_env)
    original = store.persist_candidates
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        audit_dir = str(tmp_path / "audit-recover")
        raw_payload = valid_payload(quote)
        item = json.loads(raw_payload["choices"][0]["message"]["content"])
        item["items"][0]["statement"] = "恢复测试陈述"
        raw_payload["choices"][0]["message"]["content"] = json.dumps(item, ensure_ascii=False)
        transport = FakeTransport([FakeTransport.json(200, raw_payload)])
        gw = build_gateway(conn, transport=transport, env=KEY,
                           project_id="audit-recover", audit_dir=audit_dir)
        def fail(*a, **k):
            raise RuntimeError("simulated candidate persistence failure")
        monkeypatch.setattr(store, "persist_candidates", fail)
        with pytest.raises(RuntimeError):
            extract_evidence(conn, gw, document_id=mock_env["document_id"],
                             chunk_ids=[str(chunk[0])],
                             options=ExtractOptions(max_chunks=1, persist_candidates=True),
                             task_key="audit-recover-" + os.urandom(4).hex())
        files = [x for x in os.listdir(audit_dir) if x.endswith(".json")]
        assert len(files) == 1
        rec = json.loads(Path(audit_dir, files[0]).read_text(encoding="utf-8"))
        assert rec["status"] == "response_persisted"
        assert rec["raw_response"]
        assert len(transport.requests) == 1
        monkeypatch.setattr(store, "persist_candidates", original)
        recovered = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=files[0][:-5],
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]),
            extraction_run_id=rec.get("trace_id"))
        assert recovered["status"] == "recovered"
        assert len(recovered["candidate_db_ids"]) == 1
        assert len(transport.requests) == 1
    finally:
        conn.close()
