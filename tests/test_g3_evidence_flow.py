"""G3：候选 → 正式 Evidence → DB 审核 → 任务 Brief 端到端测试（临时库）。"""
from __future__ import annotations

import json
import os

from unsheltered.services.evidence_store import persist_candidates, promote_candidate
from unsheltered.services.research_task import run_research_task
from test_b2_knowledge_brief import _seed


def test_candidate_to_db_review_and_brief_version(conn, tmp_path):
    seed = _seed(conn)
    chunk = conn.execute("SELECT id,body FROM chunks WHERE document_id=%s ORDER BY ordinal LIMIT 1",
                         (seed["did"],)).fetchone()
    run = conn.execute("INSERT INTO extraction_runs(document_id,status,created_by) VALUES (%s,'running','test') RETURNING id",
                       (seed["did"],)).fetchone()[0]
    persist_candidates(conn, {"candidates": [{
        "candidate_id": "G3-FLOW-CAND", "extraction_run_id": str(run),
        "document_id": str(seed["did"]), "chunk_id": str(chunk[0]),
        "source_id": str(seed["sid"]), "quote": chunk[1],
        "statement": "G3 测试候选事实", "evidence_type": "direct",
        "temporal": {}, "subjects": [], "uncertainty": "low",
    }]})
    promoted = promote_candidate(conn, "G3-FLOW-CAND", unit_code="G3-FLOW-UNIT",
                                 reviewer="g3-test-reviewer", reason="测试接受")
    assert promoted["status"] == "promoted"
    result = run_research_task(
        conn, out_root=str(tmp_path), research_id="RES-G3-FLOW",
        title="G3 flow", research_question="测试候选能否进入 Brief？",
        scope={"geography": "测试"}, time_range={"start_year": 2024, "end_year": 2024},
        dimensions=["证据"], keywords=None, unit_codes=["G3-FLOW-UNIT"],
    )
    assert result["status"] == "ok"
    assert result["brief_version_id"]
    brief = json.load(open(os.path.join(str(tmp_path), "RES-G3-FLOW", "research_brief.json"),
                           encoding="utf-8"))
    assert brief["evidence_reviews"][promoted["evidence_id"]]["human_status"] == "accepted"
    assert conn.execute("SELECT count(*) FROM research_brief_versions WHERE research_id=%s",
                        ("RES-G3-FLOW",)).fetchone()[0] == 1
