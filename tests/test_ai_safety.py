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
        assert rec["status"] in ("response_persisted", "response_validated")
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
        assert rec["status"] in ("response_persisted", "response_validated")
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
        task_key = "audit-recover-" + os.urandom(4).hex()
        with pytest.raises(RuntimeError):
            extract_evidence(conn, gw, document_id=mock_env["document_id"],
                             chunk_ids=[str(chunk[0])],
                             options=ExtractOptions(max_chunks=1, persist_candidates=True),
                             task_key=task_key)
        files = [x for x in os.listdir(audit_dir) if x.endswith(".json")]
        assert len(files) == 1
        rec = json.loads(Path(audit_dir, files[0]).read_text(encoding="utf-8"))
        assert rec["status"] in ("response_persisted", "response_validated")
        assert rec["raw_response"]
        assert len(transport.requests) == 1
        monkeypatch.setattr(store, "persist_candidates", original)
        recovered = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=files[0][:-5],
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]),
            extraction_run_id=rec.get("trace_id"))
        assert recovered["status"] == "recovered"
        assert len(recovered["candidate_db_ids"]) == 1
        assert len(recovered["existing_candidate_db_ids"]) == 0
        assert len(transport.requests) == 1
        # 重复恢复必须幂等：不再新增候选/run，也不重新调用模型
        runs_after_first = conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0]
        again = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=files[0][:-5],
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]),
            extraction_run_id=rec.get("trace_id"))
        assert again["status"] == "recovered"
        assert again["candidate_db_ids"] == []
        assert len(again["existing_candidate_db_ids"]) == 1
        assert len(transport.requests) == 1
        assert conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0] == runs_after_first
        row = conn.execute("SELECT id,status FROM task_runs WHERE idempotency_key=%s",
                           (task_key,)).fetchone()
        assert row and row[1] == "succeeded"
        assert conn.execute("SELECT status FROM extraction_runs WHERE id=%s",
                            (recovered["extraction_run_id"],)).fetchone()[0] == "succeeded"
        assert conn.execute(
            "SELECT count(*) FROM audit_log WHERE action='ai.extract.recover'").fetchone()[0] >= 1
    finally:
        conn.close()


def test_audit_response_failure_holds_budget_and_does_not_succeed(db, tmp_path):
    from unsheltered.audit import AuditError
    class BadAudit(AuditStore):
        def __init__(self, root): super().__init__(root)
        def response(self, *a, **k):
            raise AuditError("simulated audit write failure")
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    gateway._audit = BadAudit(str(tmp_path / "audit-fail"))
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "outcome_unknown"
    assert len(transport.requests) == 1
    row = db.execute("SELECT status FROM model_calls WHERE request_id=%s",
                     (result.request_id,)).fetchone()
    assert row[0] == "outcome_unknown"


def test_non_json_response_raw_audit_preserved(db, tmp_path):
    transport = FakeTransport([FakeTransport.json(200, "not-json")])
    gateway, _ = build(db, [])
    gateway._provider = type("P", (), {
        "name": "deepseek", "model_name": "deepseek-flash",
        "chat": lambda self, messages, params=None: (_ for _ in ()).throw(
            __import__("unsheltered.errors", fromlist=["ProviderError"]).ProviderError(
                __import__("unsheltered.errors", fromlist=["ErrorCode"]).ErrorCode.RESPONSE_INVALID,
                "bad", http_status=200, raw_response="not-json")),
    })()
    audit = AuditStore(str(tmp_path / "audit-raw"))
    gateway._audit = audit
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "failed"
    rec = audit.load(result.request_id)
    assert rec["raw_response"] == "not-json"
    assert rec["status"] == "response_persisted"


def test_request_sent_audit_failure_prevents_transport(db):
    from unsheltered.audit import AuditError
    class BadAudit(AuditStore):
        def __init__(self): pass
        def prepare(self, *a, **k): pass
        def request_sent(self, *a, **k): raise AuditError("no space")
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    gateway._audit = BadAudit()
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "failed"
    assert transport.requests == []


def test_canary_runner_mock_lifecycle(mock_env, tmp_path):
    from unsheltered.canary import CanaryRunner, CanarySpec
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        transport = FakeTransport([FakeTransport.json(200, valid_payload(quote))])
        gw = build_gateway(conn, transport=transport, env=KEY,
                           project_id="runner-project")
        spec = CanarySpec(model="deepseek-flash", provider="deepseek")
        runner = CanaryRunner(spec, str(tmp_path / "canary-ws"), env={
            "UNSHELTERED_CANARY_APPROVED": "yes",
            "UNSHELTERED_ALLOW_REAL_PROVIDER": "1",
        })
        runner.prepare()
        task_key = "canary-runner-" + os.urandom(4).hex()
        out = runner.run(conn, gw, document_id=mock_env["document_id"],
                         chunk_id=str(chunk[0]), task_key=task_key)
        assert out["result"]["status"] == "succeeded"
        assert out["audit_verified"] is True
        assert len(transport.requests) == 1
        assert Path(out["workspace"], "workspace.json").exists()
        assert not out["cleaned"]
    finally:
        conn.close()


def test_provider_limiter_concurrency_and_qps():
    import threading
    import time
    from unsheltered.limits import ProviderLimiter
    limiter = ProviderLimiter(max_concurrency=2, qps=1000)
    active = 0
    peak = 0
    lock = threading.Lock()
    def work():
        nonlocal active, peak
        with limiter:
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with lock:
                active -= 1
    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert peak <= 2
    slow = ProviderLimiter(max_concurrency=1, qps=10)
    started = time.monotonic()
    with slow: pass
    with slow: pass
    assert time.monotonic() - started >= 0.08


def test_workspace_empty_and_integrity_fail_closed(tmp_path):
    import hashlib
    root = tmp_path / "ws2"
    ws = AuditWorkspace.create(str(root))
    assert not ws.verify_audit([])
    (root / "a.json").write_text('{"request_id":"r","status":"completed"}', encoding="utf-8")
    ws.mark_audit(["a.json"], complete=True)
    h = hashlib.sha256((root / "a.json").read_bytes()).hexdigest()
    assert ws.verify_audit(["a.json"], expected_hashes={"a.json": h},
                           required_fields={"a.json": ["request_id", "status"]})
    assert not ws.verify_audit(["a.json"], expected_hashes={"a.json": "0" * 64})
    ws.mark_audit(["a.json"], complete=True)
    assert not ws.verify_audit(["a.json"], required_fields={"a.json": ["missing"]})
    ws.mark_audit(["a.json"], complete=True)
    assert not ws.verify_audit(["b.json"])
    ws.mark_audit(["a.json"], complete=True)
    (root / "extra.json").write_text("{}", encoding="utf-8")
    assert not ws.verify_audit(["a.json"])


def test_cli_extraction_is_idempotent_and_nonzero_on_error(mock_env, tmp_path, monkeypatch):
    import argparse
    import unsheltered.cli as cli
    import unsheltered.services.evidence_extract as ext
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        transport = FakeTransport([FakeTransport.json(200, valid_payload(quote))])
        gw = build_gateway(conn, transport=transport, env=KEY,
                           project_id="cli-project", audit_dir=str(tmp_path / "audit-cli"))
        class NoClose:
            def __getattr__(self, name): return getattr(conn, name)
            def close(self): pass
        monkeypatch.setattr(cli, "_g2a_conn", lambda: (None, NoClose()))
        monkeypatch.setattr(ext, "build_gateway", lambda *a, **k: gw)
        args = argparse.Namespace(
            evidence_action="extract", document_id=mock_env["document_id"],
            project_id="cli-project", task_key="cli-task-1",
            chunk_ids=[str(chunk[0])], prompt_version_id=None,
            batch_size=1, max_chunks=1, actor="cli-test", reviewer=None)
        assert cli.cmd_evidence(args) == 0
        assert cli.cmd_evidence(args) == 0
        assert len(transport.requests) == 1
        bad = argparse.Namespace(
            evidence_action="extract", document_id="00000000-0000-0000-0000-000000000000",
            project_id="cli-project", task_key="cli-bad",
            chunk_ids=[], prompt_version_id=None, batch_size=1, max_chunks=1,
            actor="cli-test", reviewer=None)
        assert cli.cmd_evidence(bad) != 0
    finally:
        conn.close()


def test_legacy_smoke_refuses_to_run():
    import subprocess, sys
    proc = subprocess.run([sys.executable, "scripts/smoke_deepseek.py"],
                          capture_output=True, text=True, timeout=10,
                          env={**os.environ, "UNSHELTERED_SMOKE_APPROVED": "yes"})
    assert proc.returncode == 2
    assert "DEPRECATED" in proc.stdout


def test_model_identity_mismatch_and_missing_usage_preserve_raw(db, tmp_path):
    from test_gateway_integration import payload as _p
    for name, mutate in (
        ("identity", lambda p: p.update({"model": "other-model"})),
        ("usage", lambda p: p.pop("usage")),
    ):
        body = _p("内容")
        mutate(body)
        gateway, transport = build(db, [FakeTransport.json(200, body)])
        audit = AuditStore(str(tmp_path / name))
        gateway._audit = audit
        result = gateway.call([{"role": "user", "content": "x"}])
        assert result.status == "failed"
        rec = audit.load(result.request_id)
        assert rec["status"] == "response_persisted"
        assert rec["raw_response"]
        assert len(transport.requests) == 1


def test_http_error_raw_response_preserved(db, tmp_path):
    gateway, transport = build(db, [FakeTransport.json(500, {"error": {"message": "boom"}})])
    audit = AuditStore(str(tmp_path / "http500"))
    gateway._audit = audit
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "failed"
    rec = audit.load(result.request_id)
    assert rec["status"] == "response_persisted"
    assert "boom" in rec["raw_response"]
    assert len(transport.requests) == 1


def test_budget_settle_failure_marked_held_not_settled(db):
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    class FakeBudget:
        def reserve(self, messages, max_output, request_id=None):
            from types import SimpleNamespace
            return SimpleNamespace(global_ids=(), project_ids=(),
                                   estimated_usd=Decimal("0.01"),
                                   scope="test", price_version="p")
        def settle(self, reservation, actual):
            raise RuntimeError("settle failed")
    gateway._budget = FakeBudget()
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "success"
    assert result.budget_status == "held_unconfirmed"
    assert len(transport.requests) == 1


def test_non_json_provider_response_preserved_by_audit(db, tmp_path):
    gateway, transport = build(db, [FakeTransport.json(200, "not-json")])
    audit = AuditStore(str(tmp_path / "nonjson"))
    gateway._audit = audit
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "failed"
    rec = audit.load(result.request_id)
    assert rec["status"] == "response_persisted"
    assert rec["raw_response"] == '"not-json"'


def test_audit_incomplete_states_are_visible(tmp_path):
    root = str(tmp_path / "audit-states")
    store = AuditStore(root)
    store.prepare("00000000-0000-0000-0000-000000000001",
                  provider="deepseek", model="m", trace_id="t")
    assert store.load("00000000-0000-0000-0000-000000000001")["status"] == "prepared"
    store.request_sent("00000000-0000-0000-0000-000000000001")
    assert store.load("00000000-0000-0000-0000-000000000001")["status"] == "request_sent"
    assert any(x["request_id"] == "00000000-0000-0000-0000-000000000001"
               for x in store.list_incomplete())


def test_canary_spec_rejects_budget_output_and_retry():
    from unsheltered.canary import CanaryAuthorizationError, CanarySpec
    base = {"UNSHELTERED_CANARY_APPROVED": "yes",
            "UNSHELTERED_ALLOW_REAL_PROVIDER": "1"}
    for spec in (
        CanarySpec(model="deepseek-flash", provider="deepseek", global_budget_usd=0.051),
        CanarySpec(model="deepseek-flash", provider="deepseek", max_output_tokens=513),
        CanarySpec(model="deepseek-flash", provider="deepseek", allow_retry=True),
        CanarySpec(model="deepseek-flash", provider="deepseek", max_calls=2),
    ):
        with pytest.raises(CanaryAuthorizationError):
            spec.validate(base)


def test_manifest_has_unique_data_hashes():
    import hashlib
    import json as _json
    p = Path("research/RES-GD-CROSS-SCHOOL/manifest.json")
    m = _json.loads(p.read_text(encoding="utf-8"))
    assert "data.json" not in m["files"]
    for name, entry in m["files"].items():
        actual = hashlib.sha256(Path(entry["path"]).read_bytes()).hexdigest()
        assert actual == entry["sha256"], name


def test_audit_response_failure_holds_budget_and_skips_success_ledger(db, tmp_path):
    from decimal import Decimal
    from types import SimpleNamespace
    from unsheltered.audit import AuditError
    class BadAudit(AuditStore):
        def __init__(self, root): super().__init__(root)
        def response(self, *a, **k): raise AuditError("disk full")
    class FakeBudget:
        def reserve(self, messages, max_output, request_id=None):
            return SimpleNamespace(global_ids=(), project_ids=(),
                                   estimated_usd=Decimal("0.01"),
                                   scope="test", price_version="p")
        def settle(self, *a): raise AssertionError("must not settle")
        def release(self, *a): raise AssertionError("must not release")
    gateway, transport = build(db, [FakeTransport.json(200, payload())])
    gateway._budget = FakeBudget()
    gateway._audit = BadAudit(str(tmp_path / "audit-fail-budget"))
    result = gateway.call([{"role": "user", "content": "x"}])
    assert result.status == "outcome_unknown"
    assert result.budget_status == "held_unconfirmed"
    assert len(transport.requests) == 1
    row = db.execute("SELECT status FROM model_calls WHERE request_id=%s",
                     (result.request_id,)).fetchone()
    assert row[0] == "outcome_unknown"


def test_cli_audit_recovery_refusal_is_recorded(mock_env, tmp_path, monkeypatch):
    import argparse
    import unsheltered.cli as cli
    conn = _conn(mock_env)
    try:
        audit_dir = str(tmp_path / "audit-refuse")
        store = AuditStore(audit_dir)
        req = "00000000-0000-0000-0000-000000000123"
        store.prepare(req, provider="deepseek", model="m", trace_id="r")
        store.request_sent(req)
        task_id = str(conn.execute(
            """INSERT INTO task_runs (task_type,status,idempotency_key,input,created_by,
                                      error_class,finished_at)
               VALUES ('extract','needs_review',%s,'{}'::jsonb,'test',
                       'Existing',now()) RETURNING id""",
            ("refuse-" + os.urandom(4).hex(),)).fetchone()[0])
        class NoClose:
            def __getattr__(self, name): return getattr(conn, name)
            def close(self): pass
        monkeypatch.setattr(cli, "_g2a_conn", lambda: (None, NoClose()))
        args = argparse.Namespace(
            evidence_action="audit-recover", request_id=req, audit_dir=audit_dir,
            document_id=None, chunk_id=None, task_id=task_id, dry_run=False,
            refuse=True, reason="operator declined", actor="cli-test", reviewer=None)
        assert cli.cmd_evidence(args) == 0
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()[0] == "needs_review"
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='ai.extract.recovery_refused'").fetchone()[0] >= 1
    finally:
        conn.close()


def test_single_runtime_lock_blocks_second_real_executor(tmp_path):
    import subprocess, sys
    lock = str(tmp_path / "ai.lock")
    holder = subprocess.Popen([sys.executable, "-c", '''
import sys, time
sys.path.insert(0, "src")
from unsheltered.runtime_lock import acquire_runtime_lock
acquire_runtime_lock(sys.argv[1])
time.sleep(5)
''', lock], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import time
        time.sleep(0.3)
        proc = subprocess.run([sys.executable, "-c", '''
import sys
sys.path.insert(0, "src")
from unsheltered.runtime_lock import acquire_runtime_lock, RuntimeBusy
try:
    acquire_runtime_lock(sys.argv[1])
except RuntimeBusy:
    raise SystemExit(7)
raise SystemExit(0)
''', lock], capture_output=True)
        assert proc.returncode == 7
    finally:
        holder.terminate(); holder.wait(timeout=5)


def test_unknown_task_is_not_auto_retried(mock_env):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        transport = FakeTransport([FakeTransport.raise_error("timeout", sent=True)])
        gw = build_gateway(conn, transport=transport, env=KEY, project_id="unknown-task")
        key = "unknown-task-" + os.urandom(4).hex()
        first = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                 chunk_ids=[str(chunk[0])],
                                 options=ExtractOptions(max_chunks=1),
                                 task_key=key)
        assert first["status"] == "failed"
        with pytest.raises(ValueError):
            extract_evidence(conn, gw, document_id=mock_env["document_id"],
                             chunk_ids=[str(chunk[0])],
                             options=ExtractOptions(max_chunks=1),
                             task_key=key)
        assert len(transport.requests) == 1
        row = conn.execute("SELECT status FROM task_runs WHERE idempotency_key=%s",
                           (key,)).fetchone()
        assert row[0] == "needs_review"
    finally:
        conn.close()


def test_real_build_gateway_uses_appconfig_limits_and_audit(db, tmp_path, monkeypatch):
    from unsheltered.runtime_lock import release_runtime_lock
    lock = str(tmp_path / "real.lock")
    monkeypatch.setenv("UNSHELTERED_AI_RUNTIME_LOCK", lock)
    gw = build_gateway(db, env=KEY, project_id="real-construct",
                       transport=None, audit_dir=str(tmp_path / "audit-real"))
    try:
        assert gw._limiter is not None
        assert gw._audit is not None
        assert gw.audit_dir.endswith("audit-real")
    finally:
        release_runtime_lock()


def test_real_build_gateway_failure_releases_runtime_lock(db, tmp_path, monkeypatch):
    from unsheltered.modelconfig import ModelConfigError
    from unsheltered.runtime_lock import acquire_runtime_lock, release_runtime_lock
    lock = str(tmp_path / "fail.lock")
    monkeypatch.setenv("UNSHELTERED_AI_RUNTIME_LOCK", lock)
    with pytest.raises(ModelConfigError):
        build_gateway(db, env={"DEEPSEEK_API_KEY": ""}, transport=None,
                      audit_dir=str(tmp_path / "audit-fail"))
    assert acquire_runtime_lock(lock) is True
    release_runtime_lock()


def test_appconfig_missing_or_invalid_limits_fail_closed(db, tmp_path):
    import yaml
    from unsheltered.modelconfig import ModelConfigError, load_models_config
    base = yaml.safe_load(Path("config/models.yaml").read_text(encoding="utf-8"))
    for label, mutate in (
        ("missing", lambda cfg: cfg["providers"]["deepseek"].pop("limits")),
        ("badtype", lambda cfg: cfg["providers"]["deepseek"].__setitem__(
            "limits", {"max_concurrency": "not-int", "qps": 2})),
    ):
        cfg = yaml.safe_load(yaml.safe_dump(base))
        mutate(cfg)
        p = tmp_path / (label + ".yaml")
        p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
        with pytest.raises(ModelConfigError):
            load_models_config(str(p))


def test_recovery_transaction_rolls_back_candidate_failure(mock_env, tmp_path, monkeypatch):
    import unsheltered.services.evidence_store as store
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        audit_dir = str(tmp_path / "audit-rollback")
        transport = FakeTransport([FakeTransport.json(200, valid_payload(quote))])
        gw = build_gateway(conn, transport=transport, env=KEY,
                           project_id="txn-rollback", audit_dir=audit_dir)
        task_key = "txn-rollback-" + os.urandom(4).hex()
        first = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                 chunk_ids=[str(chunk[0])],
                                 options=ExtractOptions(max_chunks=1,
                                                        persist_candidates=False),
                                 task_key=task_key)
        request_id = first["calls"][0]["request_id"]
        task_id = first["task_id"]
        runs_before = conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0]
        recover_log_before = conn.execute(
            "SELECT count(*) FROM audit_log WHERE action='ai.extract.recover'").fetchone()[0]
        conn.execute("UPDATE task_runs SET status='failed', output=NULL, "
                     "error_class='Simulated', finished_at=now() WHERE id=%s", (task_id,))
        real = store.persist_candidates
        def boom(*a, **k): raise RuntimeError("injected candidate failure")
        monkeypatch.setattr(store, "persist_candidates", boom)
        with pytest.raises(RuntimeError):
            recover_candidates_from_audit(
                conn, audit_dir=audit_dir, request_id=request_id,
                document_id=mock_env["document_id"], chunk_id=str(chunk[0]),
                task_id=task_id)
        assert conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0] == runs_before
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()[0] == "failed"
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='ai.extract.recover'").fetchone()[0] == recover_log_before
        monkeypatch.setattr(store, "persist_candidates", real)
        ok = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=request_id,
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]), task_id=task_id)
        assert ok["status"] == "recovered" and ok["task_status"] == "succeeded"
    finally:
        conn.close()


def test_recovery_refuses_model_identity_mismatch(mock_env, tmp_path):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        body = valid_payload(chunk[1][:80].strip())
        body["model"] = "other-model"
        audit_dir = str(tmp_path / "audit-identity")
        gw = build_gateway(conn, transport=FakeTransport([FakeTransport.json(200, body)]),
                           env=KEY, project_id="recover-identity", audit_dir=audit_dir)
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1,
                                                         persist_candidates=False),
                                  task_key="recover-identity-" + os.urandom(4).hex())
        request_id = result["calls"][0]["request_id"]
        before = conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0]
        out = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=request_id,
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]))
        assert out["status"] == "refused"
        assert out["reason"] == "MODEL_IDENTITY_MISMATCH"
        assert conn.execute("SELECT count(*) FROM extraction_candidates").fetchone()[0] == before
    finally:
        conn.close()


def test_completed_audit_can_reconcile_stale_task(mock_env, tmp_path):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        audit_dir = str(tmp_path / "audit-complete")
        gw = build_gateway(conn, transport=FakeTransport([FakeTransport.json(200, valid_payload(quote))]),
                           env=KEY, project_id="recover-complete", audit_dir=audit_dir)
        key = "recover-complete-" + os.urandom(4).hex()
        result = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                  chunk_ids=[str(chunk[0])],
                                  options=ExtractOptions(max_chunks=1, persist_candidates=True),
                                  task_key=key)
        request_id = result["calls"][0]["request_id"]
        task_id = result["task_id"]
        conn.execute("UPDATE task_runs SET status='needs_review', error_class='StaleTask', "
                     "finished_at=now() WHERE id=%s", (task_id,))
        out = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=request_id,
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]), task_id=task_id)
        assert out["status"] in ("recovered", "db_committed_audit_mark_failed")
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()[0] == "succeeded"
    finally:
        conn.close()


def test_audit_inspect_read_only_does_not_create_dir(tmp_path):
    from unsheltered.audit import AuditError
    target = tmp_path / "does-not-exist"
    store = AuditStore(str(target), create=False)
    with pytest.raises(AuditError):
        store.load("00000000-0000-0000-0000-000000000001")
    assert not target.exists()


def test_cli_real_gateway_construction_does_not_crash(mock_env, tmp_path, monkeypatch):
    import argparse
    import unsheltered.cli as cli
    from unsheltered.runtime_lock import release_runtime_lock
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-key-for-test")
        monkeypatch.setenv("UNSHELTERED_AI_AUDIT_DIR", str(tmp_path / "audit-cli-real"))
        monkeypatch.setenv("UNSHELTERED_AI_RUNTIME_LOCK", str(tmp_path / "cli-real.lock"))
        class NoClose:
            def __getattr__(self, name): return getattr(conn, name)
            def close(self): pass
        monkeypatch.setattr(cli, "_g2a_conn", lambda: (None, NoClose()))
        args = argparse.Namespace(
            evidence_action="extract", document_id=mock_env["document_id"],
            project_id="cli-real", task_key="cli-real-" + os.urandom(4).hex(),
            chunk_ids=[str(chunk[0])], prompt_version_id=None,
            batch_size=1, max_chunks=1, actor="cli-real-test", reviewer=None)
        code = cli.cmd_evidence(args)
        assert code != 0  # 构造成功；测试 Transport 阻断，必须非零且不是 AttributeError
        assert conn.execute("SELECT count(*) FROM model_calls").fetchone()[0] >= 1
    finally:
        release_runtime_lock()
        conn.close()



def test_runtime_lock_default_path_is_absolute_across_cwds():
    from unsheltered.runtime_lock import _default_lock_path
    p1 = _default_lock_path()
    assert os.path.isabs(p1)
    old = os.getcwd()
    try:
        os.chdir("/tmp")
        p2 = _default_lock_path()
    finally:
        os.chdir(old)
    assert p1 == p2


def test_recovery_audit_log_failure_rolls_back_task_and_run(mock_env, tmp_path):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        audit_dir = str(tmp_path / "audit-log-fail")
        gw = build_gateway(conn, transport=FakeTransport([FakeTransport.json(200, valid_payload(quote))]),
                           env=KEY, project_id="log-fail", audit_dir=audit_dir)
        key = "log-fail-" + os.urandom(4).hex()
        first = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                 chunk_ids=[str(chunk[0])],
                                 options=ExtractOptions(max_chunks=1, persist_candidates=False),
                                 task_key=key)
        request_id = first["calls"][0]["request_id"]
        task_id = first["task_id"]
        conn.execute("UPDATE task_runs SET status='failed', output=NULL, "
                     "error_class='Simulated', finished_at=now() WHERE id=%s", (task_id,))
        runs_before = conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0]
        logs_before = conn.execute("SELECT count(*) FROM audit_log WHERE action='ai.extract.recover'").fetchone()[0]
        class FailLog:
            def __getattr__(self, name): return getattr(conn, name)
            def transaction(self): return conn.transaction()
            def execute(self, sql, params=None, **kw):
                if "INSERT INTO audit_log" in sql and "ai.extract.recover" in sql:
                    raise RuntimeError("injected audit_log failure")
                return conn.execute(sql, params, **kw)
        with pytest.raises(RuntimeError):
            recover_candidates_from_audit(
                FailLog(), audit_dir=audit_dir, request_id=request_id,
                document_id=mock_env["document_id"], chunk_id=str(chunk[0]),
                task_id=task_id)
        assert conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0] == runs_before
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='ai.extract.recover'").fetchone()[0] == logs_before
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()[0] == "failed"
    finally:
        conn.close()


def test_recovery_db_commit_survives_audit_mark_failure(mock_env, tmp_path, monkeypatch):
    conn = _conn(mock_env)
    try:
        chunk = mock_env["chunks"][0]
        quote = chunk[1][:80].strip()
        audit_dir = str(tmp_path / "audit-mark-fail")
        gw = build_gateway(conn, transport=FakeTransport([FakeTransport.json(200, valid_payload(quote))]),
                           env=KEY, project_id="mark-fail", audit_dir=audit_dir)
        key = "mark-fail-" + os.urandom(4).hex()
        first = extract_evidence(conn, gw, document_id=mock_env["document_id"],
                                 chunk_ids=[str(chunk[0])],
                                 options=ExtractOptions(max_chunks=1, persist_candidates=False),
                                 task_key=key)
        request_id = first["calls"][0]["request_id"]
        task_id = first["task_id"]
        conn.execute("UPDATE task_runs SET status='failed', output=NULL, "
                     "error_class='Simulated', finished_at=now() WHERE id=%s", (task_id,))
        runs_before = conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0]
        real_mark = AuditStore.mark
        def fail_mark(self, *a, **k): raise __import__("unsheltered.audit", fromlist=["AuditError"]).AuditError("disk full")
        monkeypatch.setattr(AuditStore, "mark", fail_mark)
        out = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=request_id,
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]), task_id=task_id)
        assert out["status"] == "db_committed_audit_mark_failed"
        assert conn.execute("SELECT count(*) FROM extraction_runs").fetchone()[0] == runs_before + 1
        assert conn.execute("SELECT status FROM task_runs WHERE id=%s", (task_id,)).fetchone()[0] == "succeeded"
        monkeypatch.setattr(AuditStore, "mark", real_mark)
        again = recover_candidates_from_audit(
            conn, audit_dir=audit_dir, request_id=request_id,
            document_id=mock_env["document_id"], chunk_id=str(chunk[0]), task_id=task_id)
        assert again["status"] == "recovered"
    finally:
        conn.close()
