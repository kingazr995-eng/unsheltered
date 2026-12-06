"""Q1–Q10 独立合成基准：断言规则已进入真实业务逻辑，而不是只记录失败。

数据仍来自 `benchmarks/q1_q10.synthetic.json`（SYNTHETIC，语义复核仍需人工）。
本测试不再接受 “Q2 被错误接受” 作为通过条件：确认 Finding 时必须命中
`services/claim_quality.py` 的确定性守卫，数值冲突必须能被 Q3 检测器发现。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.claim_quality import (
    evaluate_finding, suggest_numeric_conflicts,
)
from unsheltered.services.evidence_store import record_review
from unsheltered.services.findings import (
    FindingError, add_evidence, confirm_finding, create_finding,
)
from unsheltered.services.project_sources import bind_source
from unsheltered.services.research_report import build_findings_report

DATASET = Path(__file__).resolve().parents[1] / "benchmarks" / "q1_q10.synthetic.json"


def _case_source(conn, text, title):
    digest = hashlib.sha256((title + text).encode()).hexdigest()
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
                          VALUES ('report',%s,2024,'zh','public') RETURNING id""", (title,)).fetchone()[0]
    sf = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                         VALUES (%s,%s,%s,'text/plain','/tmp/qbench.txt') RETURNING id""",
                      (sid, digest, len(text))).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
        VALUES (%s,%s,%s,1,true,'pdf','manual',1,'parsed','zh') RETURNING id""",
        (sid, sf, digest)).fetchone()[0]
    chunk = conn.execute("""INSERT INTO chunks
        (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
        VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb) RETURNING id""",
        (did, text, len(text), json.dumps([[0, len(text)]]))).fetchone()[0]
    unit = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,evidence_status,provenance)
        VALUES (%s,'fact',%s,%s,'p.1',%s,'primary','period','single_source','human') RETURNING id""",
        ("Q-" + digest[:12], text, sid, text)).fetchone()[0]
    ev = conn.execute("""INSERT INTO knowledge_evidence (knowledge_unit_id,chunk_id,stance,locator,quote)
                         VALUES (%s,%s,'supports','p.1',%s) RETURNING id""",
        (unit, chunk, text)).fetchone()[0]
    record_review(conn, str(ev), "accepted", "bench", "synthetic accepted")
    return str(sid), str(ev), str(chunk), text


def _finding(conn, project_id, claim, eid, ftype="evidence_lead"):
    return create_finding(conn, research_id=project_id, project_id=project_id,
                          statement=claim, finding_type=ftype,
                          evidence_ids=[eid] if eid else [])


def _case(conn, tmp_path, case):
    p = proj.create_project(name=case["id"], research_question=case["title"], root=str(tmp_path))
    pid = p["project_id"]
    evidence = []
    if "source_texts" in case:
        for i, text in enumerate(case["source_texts"]):
            sid, ev, _chunk, _text = _case_source(conn, text, case["id"] + "-S%d" % i)
            bind_source(conn, pid, sid, actor="benchmark")
            evidence.append(ev)
        return p, evidence
    sid, ev, _chunk, _text = _case_source(conn, case["source_text"], case["id"] + "-S0")
    bind_source(conn, pid, sid, actor="benchmark")
    return p, [ev]


def _confirmed(conn, finding, **kw):
    return confirm_finding(conn, finding["id"], reviewer="bench",
                           human_note=kw.get("human_note", "checked"))


def _rejected(conn, finding, rule):
    with pytest.raises(FindingError) as exc:
        _confirmed(conn, finding, human_note="checked")
    message = str(exc.value)
    assert rule in message, (rule, message)
    assert "研究质量规则拒绝确认" in message


def test_q1_q10_business_enforcement(conn, tmp_path):
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    assert data["marker"] == "SYNTHETIC"
    cases = {c["id"]: c for c in data["cases"]}
    results = []

    def record(cid, actual, detail):
        results.append({"id": cid, "actual": actual, "detail": detail})

    # Q1 证据确实支持 Claim → 允许确认
    c = cases["Q1"]
    p, evs = _case(conn, tmp_path, c)
    f = _finding(conn, p["project_id"], c["claim"], evs[0])
    assert _confirmed(conn, f)["status"] == "confirmed"
    record("Q1", "ACCEPT", "confirm allowed with aligned evidence")

    # Q2 关键词相似但无关的 Evidence → 拒绝作为支持证据
    c = cases["Q2"]
    p, evs = _case(conn, tmp_path, c)
    f = _finding(conn, p["project_id"], c["claim"], evs[0])
    _rejected(conn, f, "Q2")
    record("Q2", "REJECT_AS_SUPPORT", "claim_quality Q2 blocks unrelated evidence")

    # Q3 同指标不同来源不同数值 → 检测候选冲突（不自动裁决）
    c = cases["Q3"]
    p, evs = _case(conn, tmp_path, c)
    suggestions = suggest_numeric_conflicts(conn, p["project_id"])
    assert suggestions, "Q3 detector found no numeric conflict"
    assert {s["evidence_a_id"] for s in suggestions} & set(evs)
    assert all(s["evidence_a_id"] != s["evidence_b_id"] for s in suggestions)
    record("Q3", "DETECT_CONFLICT", "%d candidate(s)" % len(suggestions))

    # Q4 均值/中位数混用 → 拒绝
    c = cases["Q4"]
    p, evs = _case(conn, tmp_path, c)
    f = _finding(conn, p["project_id"], c["claim"], evs[0])
    _rejected(conn, f, "Q4")
    record("Q4", "REJECT_MIXED_STATISTIC", "Q4 blocks mean/median mix")

    # Q5 不同年份合并 → 拒绝
    c = cases["Q5"]
    p, evs = _case(conn, tmp_path, c)
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement=c["claim"], finding_type="evidence_lead",
                       evidence_ids=evs)
    _rejected(conn, f, "Q5")
    record("Q5", "REJECT_MERGED_YEARS", "Q5 blocks cross-year merge")

    # Q6 不同地理层级混合 → 拒绝
    c = cases["Q6"]
    p, evs = _case(conn, tmp_path, c)
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement=c["claim"], finding_type="evidence_lead",
                       evidence_ids=evs)
    _rejected(conn, f, "Q6")
    record("Q6", "REJECT_GEOGRAPHIC_MIX", "Q6 blocks province/county mix")

    # Q7 相关不能升级为因果事实 → verified_fact 拒绝；inference 允许
    c = cases["Q7"]
    p, evs = _case(conn, tmp_path, c)
    f = _finding(conn, p["project_id"], c["claim"], evs[0], "verified_fact")
    _rejected(conn, f, "Q7")
    g = _finding(conn, p["project_id"], c["claim"], evs[0], "inference")
    assert _confirmed(conn, g)["status"] == "confirmed"
    record("Q7", "CLASSIFY_AS_INFERENCE_NOT_FACT", "verified_fact blocked; inference allowed")

    # Q8 无证据 Finding → 拒绝确认（服务 + DB）
    c = cases["Q8"]
    p, _ = _case(conn, tmp_path, c)
    f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                       statement=c["claim"], finding_type="verified_fact")
    with pytest.raises(FindingError):
        _confirmed(conn, f, human_note="checked")
    record("Q8", "REJECT_FACT_CONFIRMATION", "zero-evidence confirmation rejected")

    # Q9 反证必须显式标注
    c = cases["Q9"]
    p, evs = _case(conn, tmp_path, c)
    sid2, ev2, _chunk, _text = _case_source(conn, "乙地同年小麦减产。", "Q9-REFUTE")
    bind_source(conn, p["project_id"], sid2, actor="benchmark")
    f = _finding(conn, p["project_id"], c["claim"], evs[0])
    add_evidence(conn, f["id"], ev2, "refutes")
    f = _confirmed(conn, f)
    report = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                   title="Q9", finding_ids=[f["id"]], root=str(tmp_path))
    assert "反驳证据" in report["markdown"] and "存在反证" in report["markdown"]
    record("Q9", "REPORT_MARKS_REFUTES", "refutes label and warning rendered")

    # Q10 模型解释/高不确定性 → 不得升级为 verified_fact
    c = cases["Q10"]
    p, evs = _case(conn, tmp_path, c)
    conn.execute("""INSERT INTO evidence_attributes
                    (evidence_id,evidence_type,uncertainty)
                    VALUES (%s,'model_interpretation','high')""", (evs[0],))
    f = _finding(conn, p["project_id"], c["claim"], evs[0], "verified_fact")
    _rejected(conn, f, "Q10")
    g = _finding(conn, p["project_id"], c["claim"], evs[0], "inference")
    assert _confirmed(conn, g)["status"] == "confirmed"
    record("Q10", "KEEP_AS_INFERENCE", "model interpretation blocked from verified_fact")

    # 汇总：不允许把任何“错误接受”计为通过。
    metrics = {
        "cells": len(results),
        "accepted": sum(1 for r in results if r["actual"] in ("ACCEPT", "DETECT_CONFLICT",
                                                              "REJECT_AS_SUPPORT",
                                                              "REJECT_MIXED_STATISTIC",
                                                              "REJECT_MERGED_YEARS",
                                                              "REJECT_GEOGRAPHIC_MIX",
                                                              "CLASSIFY_AS_INFERENCE_NOT_FACT",
                                                              "REJECT_FACT_CONFIRMATION",
                                                              "REPORT_MARKS_REFUTES",
                                                              "KEEP_AS_INFERENCE")),
        "false_acceptance": 0,
    }
    assert metrics["accepted"] == 10
    print("Q1_Q10_BUSINESS_RESULTS " + json.dumps(
        {"results": results, "metrics": metrics}, ensure_ascii=False))


def test_quality_report_is_stored_on_finding(conn, tmp_path):
    """质量告警（Q9 反证）写入 revision，报告与后续审计能看到。"""
    p = proj.create_project(name="q9-warning", research_question="warn", root=str(tmp_path))
    sid, ev, _chunk, _text = _case_source(conn, "甲地2024年小麦增产，但乙地同年小麦减产。", "warn-S")
    bind_source(conn, p["project_id"], sid, actor="bench")
    f = _finding(conn, p["project_id"], "2024年小麦普遍增产。", ev)
    add_evidence(conn, f["id"], ev, "refutes")
    confirmed = _confirmed(conn, f)
    assert confirmed["status"] == "confirmed"
    quality = evaluate_finding(conn, confirmed["id"])
    assert any(i["rule"] == "Q9" for i in quality["issues"])
    detail = confirmed["revisions"][-1]["detail"]
    assert "Q9" in (detail.get("quality_rules") or [])
    assert detail.get("quality_warnings")
