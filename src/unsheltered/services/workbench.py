"""G4：研究审核与成果审批工作台服务。

- Evidence 队列/审核/修订使用 G3 数据库服务；
- reviewer 来自当前本地 OS 身份；
- Brief 审批写文件化追加日志，不改写不可变 Brief 版本。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .evidence_store import (
    EvidenceStoreError, evidence_detail, latest_review, list_brief_versions,
    record_review, revise_evidence,
)
from .reviewer_identity import current_reviewer

BRIEF_DECISIONS = {"approved", "rejected", "changes_requested"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def queue(conn, limit: int = 50) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit), 200))
    rows = conn.execute(
        """SELECT e.id,u.code,u.statement,e.quote,e.locator,e.stance,
                  s.title,s.id,e.supersedes_evidence_id,e.created_at,
                  r.decision,r.reviewer,r.reason,r.created_at
           FROM knowledge_evidence e
           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           JOIN chunks c ON c.id=e.chunk_id
           JOIN documents d ON d.id=c.document_id
           JOIN sources s ON s.id=d.source_id
           LEFT JOIN v_evidence_latest_review r ON r.evidence_id=e.id
           WHERE (r.decision IS NULL OR r.decision='needs_revision')
             AND NOT EXISTS (
                 SELECT 1 FROM knowledge_evidence child
                 JOIN v_evidence_latest_review cr ON cr.evidence_id=child.id
                 WHERE child.supersedes_evidence_id=e.id
                   AND cr.decision='accepted'
             )
           ORDER BY e.created_at DESC, e.id DESC LIMIT %s""", (limit,)).fetchall()
    return [{
        "evidence_id": str(r[0]), "unit_code": r[1], "statement": r[2],
        "quote": r[3], "locator": r[4], "stance": r[5],
        "source_title": r[6], "source_id": str(r[7]),
        "supersedes_evidence_id": str(r[8]) if r[8] else None,
        "created_at": r[9].isoformat(),
        "latest_decision": r[10], "latest_reviewer": r[11],
        "latest_reason": r[12],
        "latest_review_at": r[13].isoformat() if r[13] else None,
    } for r in rows]


def show_evidence(conn, evidence_id: str) -> Dict[str, Any]:
    return evidence_detail(conn, evidence_id)


def decide_evidence(conn, evidence_id: str, decision: str, reason: str,
                    replacement_evidence_id: Optional[str] = None) -> Dict[str, Any]:
    reviewer = current_reviewer()["reviewer"]
    review_id = record_review(conn, evidence_id, decision, reviewer, reason,
                              replacement_evidence_id)
    return {"review_id": review_id, "reviewer": reviewer,
            "latest": latest_review(conn, evidence_id)}


def revise(conn, evidence_id: str, quote: str, reason: str) -> Dict[str, Any]:
    reviewer = current_reviewer()["reviewer"]
    return revise_evidence(conn, evidence_id, quote=quote,
                           reviewer=reviewer, reason=reason)


def list_briefs(conn, research_id: str) -> List[Dict[str, Any]]:
    return list_brief_versions(conn, research_id)


def _brief_path(out_root: str, research_id: str) -> str:
    from .research import _safe_research_id
    return os.path.join(os.path.abspath(out_root), _safe_research_id(research_id),
                        "brief_reviews.json")


def load_brief_reviews(out_root: str, research_id: str) -> Dict[str, Any]:
    path = _brief_path(out_root, research_id)
    if not os.path.exists(path):
        return {"research_id": research_id, "reviews": []}
    with open(path, encoding="utf-8") as fh:
        value = json.load(fh)
    if not isinstance(value, dict) or not isinstance(value.get("reviews"), list):
        raise EvidenceStoreError("brief_reviews.json 格式非法")
    return value


def show_brief(conn, research_id: str, version: int) -> Dict[str, Any]:
    if not conn.execute("SELECT to_regclass('public.research_brief_versions')").fetchone()[0]:
        raise EvidenceStoreError("research_brief_versions 不存在")
    row = conn.execute(
        """SELECT id,version,status,markdown,structured_json,evidence_snapshot,
                  created_by,created_at
           FROM research_brief_versions WHERE research_id=%s AND version=%s""",
        (research_id, version)).fetchone()
    if not row:
        raise EvidenceStoreError("Brief 版本不存在：%s v%s" % (research_id, version))
    return {"id": str(row[0]), "version": row[1], "status": row[2],
            "markdown": row[3], "structured_json": row[4],
            "evidence_snapshot": row[5], "created_by": row[6],
            "created_at": row[7].isoformat()}


def decide_brief(conn, *, out_root: str, research_id: str, version: int,
                 decision: str, reason: str) -> Dict[str, Any]:
    if decision not in BRIEF_DECISIONS:
        raise EvidenceStoreError("非法 Brief 审批决定：%s" % decision)
    if not reason.strip():
        raise EvidenceStoreError("Brief 审批必须提供理由")
    brief = show_brief(conn, research_id, version)
    reviewer = current_reviewer()["reviewer"]
    doc = load_brief_reviews(out_root, research_id)
    for item in doc["reviews"]:
        if item.get("version") == version and item.get("status") == "approved" \
                and decision == "approved":
            raise EvidenceStoreError("该 Brief 版本已 approved，不能重复批准")
    entry = {
        "brief_id": brief["id"], "version": version,
        "decision": decision, "reviewer": reviewer,
        "reason": reason, "created_at": _now(),
        "markdown_sha256": hashlib.sha256(brief["markdown"].encode("utf-8")).hexdigest(),
    }
    doc["reviews"].append(entry)
    path = _brief_path(out_root, research_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return entry
