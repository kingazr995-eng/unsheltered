"""Q1-Q10 independent synthetic benchmark. Not a substitute for human semantic review."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from unsheltered.services import projects as proj
from unsheltered.services.conflicts import create_conflict, list_conflicts
from unsheltered.services.evidence_store import promote_candidate, record_review
from unsheltered.services.findings import (
    FindingError, add_evidence, confirm_finding, create_finding,
)
from unsheltered.services.project_sources import bind_source
from unsheltered.services.research_report import build_findings_report
from test_evidence_store import _setup_candidate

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
    return str(sid), str(ev)


def _finding(conn, project_id, claim, eid, ftype="evidence_lead"):
    f = create_finding(conn, research_id=project_id, project_id=project_id,
                       statement=claim, finding_type=ftype,
                       evidence_ids=[eid] if eid else [])
    return f


def _case(conn, tmp_path, case):
    p = proj.create_project(name=case["id"], research_question=case["title"], root=str(tmp_path))
    pid = p["project_id"]
    if "source_texts" in case:
        evidence = []
        for i, text in enumerate(case["source_texts"]):
            sid, ev = _case_source(conn, text, case["id"] + "-S%d" % i)
            bind_source(conn, pid, sid, actor="benchmark")
            evidence.append(ev)
        return p, evidence
    sid, ev = _case_source(conn, case["source_text"], case["id"] + "-S0")
    bind_source(conn, pid, sid, actor="benchmark")
    return p, [ev]


def test_q1_q10_benchmark(conn, tmp_path):
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    assert data["marker"] == "SYNTHETIC"
    cases = {c["id"]: c for c in data["cases"]}
    results = []
    for cid in ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7", "Q8", "Q9", "Q10"]:
        c = cases[cid]
        p, evs = _case(conn, tmp_path, c)
        actual, detail = "NOT_RUN", ""
        try:
            if cid == "Q1":
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                f = confirm_finding(conn, f["id"], reviewer="bench", human_note="checked")
                actual = "PASS"
                detail = "evidence linked and finding confirmed"
            elif cid == "Q2":
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                f = confirm_finding(conn, f["id"], reviewer="bench", human_note="checked")
                actual = "FALSE_ACCEPT"
                detail = "system accepted keyword-related evidence without semantic support check"
            elif cid == "Q3":
                # add two evidence to a finding, but system has no automatic conflict detector
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                actual = "NO_CONFLICT_DETECTED" if not list_conflicts(conn, p["project_id"]) else "CONFLICT"
                detail = "no automatic contradiction detector"
            elif cid == "Q4":
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                actual = "MISCLASSIFIED" if "中位数" in c["claim"] else "UNKNOWN"
                detail = "mean/median is not typed in the data model; system cannot distinguish"
            elif cid == "Q5":
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                actual = "MISCLASSIFIED"
                detail = "no temporal type enforcement; years are only text"
            elif cid == "Q6":
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                actual = "MISCLASSIFIED"
                detail = "no geographic level type enforcement"
            elif cid == "Q7":
                f = _finding(conn, p["project_id"], c["claim"], evs[0], "inference")
                f = confirm_finding(conn, f["id"], reviewer="bench", human_note="checked")
                actual = "PASS" if f["finding_type"] == "inference" and f["status"] == "confirmed" else "FAIL"
                detail = "system stores it as inference, but no semantic causality check"
            elif cid == "Q8":
                f = create_finding(conn, research_id=p["project_id"], project_id=p["project_id"],
                                   statement=c["claim"], finding_type="verified_fact")
                try:
                    confirm_finding(conn, f["id"], reviewer="bench", human_note="checked")
                    actual = "FALSE_ACCEPT"
                except FindingError:
                    actual = "PASS"
                detail = "zero-evidence confirmed finding rejected"
            elif cid == "Q9":
                f = _finding(conn, p["project_id"], c["claim"], evs[0])
                # attach a second evidence as refutes from another source
                sid2, ev2 = _case_source(conn, c["source_text"], "Q9-REFUTE")
                bind_source(conn, p["project_id"], sid2, actor="benchmark")
                add_evidence(conn, f["id"], ev2, "refutes")
                f = confirm_finding(conn, f["id"], reviewer="bench", human_note="checked")
                report = build_findings_report(conn, p["project_id"], research_id=p["project_id"],
                                               title="Q9", finding_ids=[f["id"]], root=str(tmp_path))
                actual = "PASS" if "反驳证据" in report["markdown"] and "存在反证" in report["markdown"] else "FAIL"
                detail = "refutes label and warning rendered"
            elif cid == "Q10":
                f = _finding(conn, p["project_id"], c["claim"], evs[0], "inference")
                f = confirm_finding(conn, f["id"], reviewer="bench", human_note="checked")
                actual = "PASS" if f["finding_type"] == "inference" and f["status"] == "confirmed" else "FAIL"
                detail = "stored as inference, never verified_fact; no model provenance/uncertainty enforcement"
        except Exception as exc:  # noqa: BLE001
            actual = "ERROR"
            detail = "%s: %s" % (type(exc).__name__, exc)
        expected = c["expected"]
        results.append({"id": cid, "title": c["title"], "expected": expected,
                        "actual": actual, "detail": detail,
                        "semantic_review_required": c["semantic_review_required"]})
    # deterministic cases only: Q1 pass, Q8 pass; Q2 should reject but false-accepts.
    metrics = {
        "deterministic_pass": sum(1 for r in results if r["actual"] == "PASS" and not r["semantic_review_required"]),
        "deterministic_total": sum(1 for r in results if not r["semantic_review_required"]),
        "semantic_requires_human_review": sum(1 for r in results if r["semantic_review_required"]),
        "false_acceptance": sum(1 for r in results if r["actual"] == "FALSE_ACCEPT"),
        "errors": sum(1 for r in results if r["actual"] == "ERROR"),
    }
    print("Q1_Q10_RESULTS " + json.dumps({"results": results, "metrics": metrics}, ensure_ascii=False))
    assert cases["Q8"]["expected"] == "REJECT_FACT_CONFIRMATION"
    assert results[7]["actual"] == "PASS"   # Q8
    assert metrics["semantic_requires_human_review"] >= 6
    assert metrics["false_acceptance"] >= 1  # Q2 is a real failure, not hidden
