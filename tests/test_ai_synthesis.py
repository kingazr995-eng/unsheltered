"""AI synthesis service: evidence-linked persistence with an injected fake gateway."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from unsheltered.services import ai_synthesis, projects as proj
from unsheltered.services.ai_synthesis import synthesize, validate_output
from unsheltered.services.business_chain import run_business_chain
from unsheltered.services.evidence_store import record_review
from unsheltered.services.findings import create_finding, confirm_finding
from unsheltered.services.project_sources import bind_source
from unsheltered.services.reports import get_version
from test_gateway_integration import build, payload
from unsheltered.transport import FakeTransport
from dbtest import open_guarded


@pytest.fixture
def db(pg_env):
    conn = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    yield conn
    conn.close()


class FakeGateway:
    model_name = "deepseek-flash"
    def __init__(self, text):
        self.text = text
        self.calls = []
    def call(self, messages, params=None, **kwargs):
        self.calls.append((messages, params, kwargs))
        return SimpleNamespace(status="success", request_id="fake-request",
                               completion=SimpleNamespace(text=self.text, usage=None),
                               error=None)


def _setup(conn, tmp_path):
    chain = run_business_chain(conn, fixture_path="tests/fixtures/p1/P1.pdf",
                               storage_root=str(tmp_path / "blobs"),
                               work_root=str(tmp_path / "work"),
                               reviewer="synthesis-test", actor="synthesis-test")
    sid = chain["ingest"]["source_id"]
    p = proj.create_project(name="synthesis-test", research_question="q", root=str(tmp_path))
    bind_source(conn, p["project_id"], sid, actor="synthesis-test")
    row = conn.execute("""SELECT e.id FROM knowledge_evidence e JOIN knowledge_units u
                          ON u.id=e.knowledge_unit_id WHERE u.source_id=%s LIMIT 1""",
                       (sid,)).fetchone()
    eid = str(row[0])
    record_review(conn, eid, "accepted", "synthesis-test", "fixture review")
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement="测试文档中的事实陈述", finding_type="evidence_lead",
                       evidence_ids=[eid], actor="synthesis-test")
    confirm_finding(conn, f["id"], reviewer="synthesis-test", human_note="fixture confirmed")
    return p["project_id"], eid, f["id"]


def test_ai_synthesis_persists_evidence_linked_report(conn, tmp_path):
    pid, eid, fid = _setup(conn, tmp_path)
    text = json.dumps({
        "summary": "基于已审核证据的测试摘要。",
        "sections": [{"title": "证据分析", "paragraphs": [{
            "body": "该证据支持测试陈述。", "finding_ids": [fid],
            "evidence_ids": [eid], "relation": "supports"}]}],
        "limitations": ["仅用于离线测试。"],
        "further_questions": ["需要更多真实资料。"],
    }, ensure_ascii=False)
    gateway = FakeGateway(text)
    result = synthesize(conn, project_id=pid, title="AI synthesis test",
                        finding_ids=[fid], gateway=gateway, actor="synthesis-test")
    assert result["status"] == "ok"
    assert result["request_id"] == "fake-request"
    v = get_version(conn, result["version_id"])
    assert v["version"] == 1
    assert any(p.get("evidence_id") == eid for s in v["sections"] for p in s["paragraphs"])
    assert "AI 执行摘要" in [s["title"] for s in v["sections"]]
    assert gateway.calls and gateway.calls[0][1]["max_tokens"] == 4096
    assert gateway.calls[0][2]["prompt_version_id"] is None
    assert len(gateway.calls[0][2]["prompt_sha256"]) == 64


def test_synthesis_validation_rejects_unknown_ids():
    data = {"findings": [{"finding_id": "f1", "evidences": [{"evidence_id": "e1", "relation": "supports"}]}]}
    with pytest.raises(Exception):
        validate_output({"summary": "x", "sections": [{"title": "s", "paragraphs": [
            {"body": "x", "finding_ids": ["bad"], "evidence_ids": ["e1"]}]}]}, data)
    with pytest.raises(Exception):
        validate_output({"summary": "x", "sections": [{"title": "s", "paragraphs": [
            {"body": "x", "finding_ids": [], "evidence_ids": ["e1", "e2"]}]}]}, data)
    with pytest.raises(Exception):
        validate_output({"summary": "x", "sections": [{"title": "s", "paragraphs": [
            {"body": "x", "finding_ids": [], "evidence_ids": ["e1"], "relation": "refutes"}]}]}, data)
    # context is a presentation relation and may use an accepted supports evidence
    validate_output({"summary": "x", "sections": [{"title": "s", "paragraphs": [
        {"body": "x", "finding_ids": [], "evidence_ids": ["e1"], "relation": "context"}]}]}, data)


def test_build_input_excludes_non_accepted_evidence(conn, tmp_path):
    from unsheltered.services.ai_synthesis import SynthesisError, build_input
    from unsheltered.services.evidence_store import record_review
    pid, eid, fid = _setup(conn, tmp_path)
    record_review(conn, eid, "needs_revision", "synthesis-test", "changed mind")
    with pytest.raises(SynthesisError):
        build_input(conn, pid, [fid])


def test_real_gateway_accepts_prompt_sha_without_prompt_uuid(db):
    gateway, transport = build(db, [FakeTransport.json(200, payload("ok"))])
    result = gateway.call([{"role": "user", "content": "x"}],
                          prompt_version_id=None,
                          prompt_sha256="a" * 64)
    assert result.ok


def test_validate_allows_multi_source_citations():
    data = {"findings": [
        {"finding_id": "f1", "evidences": [{"evidence_id": "e1", "relation": "supports"}]},
        {"finding_id": "f2", "evidences": [{"evidence_id": "e2", "relation": "supports"}]},
    ]}
    out = validate_output({"summary": "x", "sections": [{"title": "s", "paragraphs": [
        {"body": "two sources", "finding_ids": ["f1", "f2"],
         "evidence_ids": ["e1", "e2"], "relation": "context"}]}]}, data)
    assert out["sections"][0]["paragraphs"][0]["evidence_ids"] == ["e1", "e2"]
