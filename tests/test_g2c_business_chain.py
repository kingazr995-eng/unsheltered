"""G2-C-01：首条端到端业务链路测试（临时数据库事务）。

测试数据显式标记 [TEST DATA]/metadata.test_data；不写持久库。
"""
from __future__ import annotations

import json
import os
import uuid

import pytest

from unsheltered.services import ingest as ingest_svc
from unsheltered.services import knowledge_review as review_svc
from unsheltered.services.business_chain import BusinessChainError, run_business_chain

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P1 = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")


def _counts(conn):
    return tuple(conn.execute("SELECT count(*) FROM " + table).fetchone()[0]
                 for table in ("sources", "source_files", "documents", "chunks",
                               "knowledge_units", "knowledge_evidence", "audit_log"))


def test_full_business_chain(conn, tmp_path):
    before = _counts(conn)
    result = run_business_chain(
        conn, fixture_path=P1, storage_root=str(tmp_path / "blobs"),
        work_root=str(tmp_path / "work"), reviewer="test-fixture-reviewer",
        actor="g2c-test")
    assert result["status"] == "ok"
    assert result["test_data"] is True
    assert result["import"]["inserted"] >= 2
    assert len(result["units"]) >= 2
    assert all(u["review_state"] == "reviewed" for u in result["units"])
    for unit in result["units"]:
        assert unit["evidence"]
        for ev in unit["evidence"]:
            assert ev["evidence_id"] and ev["chunk_id"] and ev["document_id"] and ev["source_id"]
            assert ev["locator"] and ev["quote"]
    # 来源 metadata 明确 test_data；不是真实研究资料
    source = conn.execute("""SELECT title, metadata FROM sources WHERE id=%s""",
                          (result["ingest"]["source_id"],)).fetchone()
    assert source[0].startswith("[TEST DATA]")
    assert source[1].get("test_data") is True
    # 产出文件
    files = result["research"]["brief"]["files"]
    assert os.path.exists(files[0]) and os.path.exists(files[1])
    brief = json.load(open(files[1], encoding="utf-8"))
    assert brief["research_id"] == "G2C-%s" % result["run_id"]
    assert brief["citations"]
    assert result["research"]["comparison"]["comparison"]["candidates"]
    assert result["research"]["inference_finding"]["finding"]["status"] == "pending_review"
    md = open(files[0], encoding="utf-8").read()
    assert "待复核事实线索" in md and "Evidence 引用索引" in md
    assert "已人工确认事实" in md and "当前没有人工确认事实" in md
    # 审核记录是测试身份，不冒充真实研究者
    assert all(r["reviewer"] == "test-fixture-reviewer" for r in result["reviews"])
    # 测试事务内不应改变既有数据以外的持久库；临时事务最终回滚由 conn fixture 处理
    after = _counts(conn)
    assert after[0] > before[0]  # 临时测试数据确实写入当前事务
    print("G2C_CHAIN_RESULT=" + json.dumps({
        "status": result["status"], "test_data": result["test_data"],
        "units": [u["code"] for u in result["units"]],
        "reviews": [{"code": r["code"], "after": r["after"]} for r in result["reviews"]],
        "comparison_candidates": len(result["research"]["comparison"]["comparison"]["candidates"]),
        "finding_status": result["research"]["inference_finding"]["finding"]["status"],
        "brief": files,
    }, ensure_ascii=False))


def test_missing_fixture_fails_before_writes(conn, tmp_path):
    before = _counts(conn)
    with pytest.raises(BusinessChainError):
        run_business_chain(
            conn, fixture_path=str(tmp_path / "missing.pdf"),
            storage_root=str(tmp_path / "blobs"), work_root=str(tmp_path / "work"),
            reviewer="test-fixture-reviewer", actor="g2c-test")
    assert _counts(conn) == before


def test_invalid_review_transition_is_rejected(conn, tmp_path):
    # 链路已创建 unit；审批前先确认非法 ai_extracted→approved 被拒绝
    result = run_business_chain(
        conn, fixture_path=P1, storage_root=str(tmp_path / "blobs"),
        work_root=str(tmp_path / "work"), reviewer="test-fixture-reviewer",
        actor="g2c-test")
    code = result["units"][0]["code"]
    # 链路已经 confirm 到 reviewed；再次 confirm 是非法转换，必须被状态机拒绝
    with pytest.raises(review_svc.ReviewError):
        review_svc.decide_review(conn, code, "confirm", "test-fixture-reviewer")


def test_duplicate_ingest_dedupes(conn, tmp_path):
    spec = ingest_svc.SourceSpec(
        kind="paper", title="[TEST DATA] duplicate fixture", authors=("test-fixture",),
        year=2024, doi="10.0000/g2c-dup",
        external_ids=(ingest_svc.ExternalId("doi", "10.0000/g2c-dup"),),
        metadata={"test_data": True})
    first = ingest_svc.ingest(conn, str(tmp_path / "blobs"), P1, spec, actor="g2c-test")
    second = ingest_svc.ingest(conn, str(tmp_path / "blobs"), P1, spec, actor="g2c-test")
    assert first["source_id"] == second["source_id"]
    assert first["source_file_id"] == second["source_file_id"]
    assert second["deduplicated"] is True


def test_parse_failure_is_recorded_without_creating_evidence(conn, tmp_path):
    from unsheltered.services.parse import ParseError
    from unsheltered.services.parse import parse_document

    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"this is not a pdf")
    spec = ingest_svc.SourceSpec(
        kind="paper", title="[TEST DATA] broken fixture", authors=("test-fixture",),
        year=2024, doi="10.0000/g2c-broken",
        external_ids=(ingest_svc.ExternalId("doi", "10.0000/g2c-broken"),),
        metadata={"test_data": True})
    ingest = ingest_svc.ingest(conn, str(tmp_path / "blobs"), str(broken), spec,
                               actor="g2c-test")
    before_units = conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0]
    with pytest.raises(ParseError):
        parse_document(conn, ingest["source_file_id"], parser="pymupdf", actor="g2c-test")
    after_units = conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0]
    assert after_units == before_units
    run = conn.execute("""SELECT status,error_class FROM parsing_runs
                          WHERE source_file_id=%s ORDER BY created_at DESC LIMIT 1""",
                       (ingest["source_file_id"],)).fetchone()
    assert run[0] == "failed" and run[1] == "ParseFailed"
