"""B1-1：Research Pack 只读研究证据包测试。"""
from __future__ import annotations

import csv
import json
import os

import pytest

from unsheltered.services.research import ResearchPackError, build_research_pack
from test_b2_knowledge_brief import _seed


def _snapshot(conn):
    return {
        "units": conn.execute("SELECT count(*) FROM knowledge_units").fetchone()[0],
        "evidence": conn.execute("SELECT count(*) FROM knowledge_evidence").fetchone()[0],
        "audit": conn.execute("SELECT count(*) FROM audit_log").fetchone()[0],
        "states": conn.execute("SELECT code,review_state FROM knowledge_units ORDER BY code").fetchall(),
        "quotes": conn.execute("SELECT id,quote FROM knowledge_evidence ORDER BY id").fetchall(),
    }


def _pack(conn, tmp_path, **overrides):
    args = dict(
        out_root=str(tmp_path), research_id="RES-TEST-001",
        title="测试研究", research_question="甘南州经济结构如何变化？",
        geography="甘南藏族自治州", time_range="2022-2025",
        keywords=["347"], unit_codes=None,
    )
    args.update(overrides)
    return build_research_pack(conn, **args)


def _bad_quote_unit(conn, sid, did):
    chunk = conn.execute("SELECT id FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1",
                         (did,)).fetchone()[0]
    unit = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,
         evidence_status,provenance,review_state)
        VALUES ('BAD-QUOTE','fact','坏引用单元',%s,'p.1','not in chunk','primary','period',
                'single_source','imported','ai_extracted') RETURNING id""", (sid,)).fetchone()[0]
    conn.execute("""INSERT INTO knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote)
        VALUES (%s,%s,'supports','p.1','not in chunk')""", (unit, chunk))
    return unit


def test_normal_pack_with_multiple_evidence_and_chain(conn, tmp_path):
    seed = _seed(conn)
    _bad_quote_unit(conn, seed["sid"], seed["did"])
    r = _pack(conn, tmp_path, unit_codes=["SRC-FACT-B2S11-01", "EDGE-NOEV", "BAD-QUOTE"])
    assert r["status"] == "ok"
    pack = json.load(open(os.path.join(r["out_dir"], "research_pack.json"), encoding="utf-8"))
    assert pack["summary"]["unit_count"] >= 3
    assert pack["summary"]["evidence_count"] >= 4
    assert pack["summary"]["source_count"] == 1
    assert pack["summary"]["single_source"] is True
    assert pack["summary"]["ai_extracted_count"] >= 2
    assert pack["summary"]["unavailable_count"] >= 2
    assert {u["code"] for u in pack["units"]} >= {"SRC-FACT-B2S11-01", "EDGE-NOEV", "BAD-QUOTE"}
    # 多 Evidence 的 unit 保留全部 evidence，不只 statement
    s11 = [u for u in pack["units"] if u["code"] == "SRC-FACT-B2S11-01"][0]
    assert len(s11["evidence_ids"]) >= 4
    # 完整来源链
    for ev in pack["evidence"]:
        for key in ("evidence_id", "unit_code", "statement", "stance", "quote",
                    "locator", "chunk_id", "document_id", "source_id",
                    "source_title", "statistical_year", "review_state", "provenance"):
            assert key in ev, key
        assert ev["chunk_id"] and ev["document_id"] and ev["source_id"]
        assert ev["quote"] and ev["locator"]
        assert "metadata_sources" in ev
    assert any("unavailable_evidence" in u["warnings"] for u in pack["units"])
    assert any("ai_extracted" in u["warnings"] for u in pack["units"])


def test_missing_year_single_source_and_reprint(conn, tmp_path):
    _seed(conn)
    r = _pack(conn, tmp_path, keywords=["347"],
              reprint_unit_codes=["SRC-FACT-B2S11-01"],
              comparison_groups=[{"label": "S11 vs S9", "unit_codes": [
                  "SRC-FACT-B2S11-01", "SRC-FACT-B2S9-01"]}])
    pack = json.load(open(os.path.join(r["out_dir"], "research_pack.json"), encoding="utf-8"))
    assert pack["summary"]["missing_years"] == [2022, 2023, 2025]
    assert pack["summary"]["single_source"] is True
    assert pack["summary"]["independent_source_count"] == 1
    assert pack["summary"]["reprint_source_count"] == 0
    assert pack["summary"]["reprint_unit_count"] == 1
    assert any(w["warning"] == "missing_year" for w in pack["warnings"])
    assert any(w["warning"] == "possible_conflict" for w in pack["warnings"])
    s11 = [u for u in pack["units"] if u["code"] == "SRC-FACT-B2S11-01"][0]
    assert "source_reprint" in s11["warnings"]
    assert any(ev["source_reprint"] is True for ev in pack["evidence"]
               if ev["unit_code"] == "SRC-FACT-B2S11-01")


def test_no_match_and_invalid_input(conn, tmp_path):
    _seed(conn)
    r = _pack(conn, tmp_path, research_id="RES-NO-MATCH", keywords=["ZZZ-NOT-FOUND"])
    assert r["status"] == "no_match"
    with pytest.raises(ResearchPackError):
        build_research_pack(conn, out_root=str(tmp_path), research_id="../bad",
                            title="t", research_question="q?", keywords=["347"])
    with pytest.raises(ResearchPackError):
        _pack(conn, tmp_path, research_id="RES-BAD-TIME", time_range="2025-2022")
    with pytest.raises(ResearchPackError):
        _pack(conn, tmp_path, research_id="RES-NO-CRITERIA", keywords=None, unit_codes=None)
    with pytest.raises(ResearchPackError):
        build_research_pack(conn, out_root=str(tmp_path), research_id="RES-NO-TITLE",
                            title=None, research_question="q?", keywords=["347"])


def test_comparison_template_and_human_note_preserved(conn, tmp_path):
    _seed(conn)
    r1 = _pack(conn, tmp_path, keywords=["347"])
    workspace_path = os.path.join(r1["out_dir"], "workspace.json")
    template_path = os.path.join(r1["out_dir"], "comparison_template.csv")
    workspace = json.load(open(workspace_path, encoding="utf-8"))
    workspace["human_notes"] = "研究者已经填写的备注"
    with open(workspace_path, "w", encoding="utf-8") as fh:
        json.dump(workspace, fh, ensure_ascii=False)
    with open(template_path, "a", encoding="utf-8") as fh:
        fh.write("HUMAN-ROW,已人工填写\n")
    before_template = open(template_path, encoding="utf-8").read()
    r2 = _pack(conn, tmp_path, keywords=["347"])
    assert r2["status"] == "ok"
    workspace2 = json.load(open(workspace_path, encoding="utf-8"))
    assert workspace2["human_notes"] == "研究者已经填写的备注"
    assert open(template_path, encoding="utf-8").read() == before_template
    # 自动文件仍可重新生成
    assert os.path.exists(os.path.join(r2["out_dir"], "research_pack.json"))
    assert os.path.exists(os.path.join(r2["out_dir"], "warnings.json"))
    assert os.path.exists(os.path.join(r2["out_dir"], "evidence_index.json"))


def test_read_only_does_not_change_database(conn, tmp_path):
    _seed(conn)
    before = _snapshot(conn)
    r = _pack(conn, tmp_path, keywords=["347"])
    assert r["status"] == "ok"
    after = _snapshot(conn)
    assert before == after
