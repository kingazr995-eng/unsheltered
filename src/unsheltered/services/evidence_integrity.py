"""Evidence locator integrity classification and safe span repair.

Never fabricates a span. Only inserts a verified/unverified span when the
quote can be checked against the *current* Document/Chunk body.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .evidence_store import _insert_span, table_exists
from .project_sources import assert_project


class EvidenceIntegrityError(RuntimeError):
    pass


STATUSES = ("precise", "quote_only", "unverifiable_quote", "source_missing", "stale_document")


def _rows(conn, project_id: Optional[str]):
    if not project_id:
        return conn.execute("""SELECT e.id,e.chunk_id,e.quote,u.source_id,c.document_id,
                                      c.body,c.page_start,c.page_end,d.page_count,d.is_current,
                                      d.source_file_id,s.deleted_at
                               FROM knowledge_evidence e
                               JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                               JOIN chunks c ON c.id=e.chunk_id
                               JOIN documents d ON d.id=c.document_id
                               JOIN sources s ON s.id=u.source_id
                               ORDER BY e.created_at,e.id""").fetchall()
    return conn.execute("""SELECT e.id,e.chunk_id,e.quote,u.source_id,c.document_id,
                                  c.body,c.page_start,c.page_end,d.page_count,d.is_current,
                                  d.source_file_id,s.deleted_at
                           FROM knowledge_evidence e
                           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                           JOIN chunks c ON c.id=e.chunk_id
                           JOIN documents d ON d.id=c.document_id
                           JOIN sources s ON s.id=u.source_id
                           JOIN project_sources ps ON ps.source_id=u.source_id
                           WHERE ps.project_id=%s
                           ORDER BY e.created_at,e.id""", (project_id,)).fetchall()


def classify_one(conn, evidence_id: str) -> Dict[str, Any]:
    row = conn.execute("""SELECT e.id,e.chunk_id,e.quote,u.source_id,c.document_id,c.body,
                                 c.page_start,c.page_end,d.page_count,d.is_current,s.deleted_at
                          FROM knowledge_evidence e
                          JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                          JOIN chunks c ON c.id=e.chunk_id
                          JOIN documents d ON d.id=c.document_id
                          JOIN sources s ON s.id=u.source_id
                          WHERE e.id=%s""", (evidence_id,)).fetchone()
    if not row:
        return {"evidence_id": evidence_id, "class": "source_missing", "span_id": None,
                "reason": "Evidence 或关联 Source/Document/Chunk 不存在"}
    quote = row[2] or ""; body = row[5] or ""
    if row[10] is not None:
        cls, reason = "source_missing", "Source 已失效"
    elif row[9] is False:
        cls, reason = "stale_document", "Chunk 属于非当前 Document 版本"
    elif not quote.strip():
        cls, reason = "unverifiable_quote", "Evidence 没有 quote，无法定位"
    elif quote not in body:
        cls, reason = "unverifiable_quote", "quote 不是当前 Chunk.body 的连续子串"
    else:
        span = conn.execute("""SELECT id,precision,validation_status,char_start,char_end
                               FROM evidence_spans WHERE evidence_id=%s
                               ORDER BY created_at DESC LIMIT 1""", (evidence_id,)).fetchone()
        if span and span[1] == "page_char" and span[2] == "verified" \
                and span[3] is not None and span[4] is not None \
                and body[span[3]:span[4]] == quote:
            cls, reason = "precise", "存在与当前 Chunk.body 匹配的 verified page_char span"
            return {"evidence_id": evidence_id, "class": cls, "reason": reason,
                    "span_id": str(span[0]), "quote": quote, "chunk_id": str(row[1]),
                    "document_id": str(row[4]), "source_id": str(row[3])}
        cls = "quote_only"
        reason = "quote 可在当前 Chunk 中验证，但缺少 verified span"
        if span:
            reason = "有 span 但非 verified page_char，不能视为精确定位"
    return {"evidence_id": evidence_id, "class": cls, "reason": reason,
            "span_id": None, "quote": quote, "chunk_id": str(row[1]),
            "document_id": str(row[4]), "source_id": str(row[3])}


def classify_evidence(conn, project_id: Optional[str] = None,
                      limit: int = 10000) -> Dict[str, Any]:
    if not table_exists(conn, "evidence_spans"):
        raise EvidenceIntegrityError("evidence_spans 不存在：需要先应用 Migration 026")
    if project_id:
        assert_project(conn, project_id)
    items = [classify_one(conn, str(r[0])) for r in _rows(conn, project_id)[:limit]]
    counts = {s: 0 for s in STATUSES}
    for x in items:
        counts[x["class"]] = counts.get(x["class"], 0) + 1
    return {"project_id": project_id, "total": len(items), "counts": counts, "items": items}


def repair_spans(conn, project_id: str, *, dry_run: bool = True,
                 actor: str = "backfill") -> Dict[str, Any]:
    if not table_exists(conn, "evidence_spans"):
        raise EvidenceIntegrityError("evidence_spans 不存在")
    assert_project(conn, project_id)
    report = classify_evidence(conn, project_id)
    candidates = [x for x in report["items"] if x["class"] == "quote_only"]
    would, repaired, skipped = [], 0, []
    for item in candidates:
        if item["span_id"] or conn.execute(
                "SELECT 1 FROM evidence_spans WHERE evidence_id=%s LIMIT 1",
                (item["evidence_id"],)).fetchone():
            skipped.append({"evidence_id": item["evidence_id"], "reason": "span_exists"})
            continue
        chunk = conn.execute("""SELECT c.id,c.body,c.locator,c.page_start,c.page_end,
                                      c.char_start,c.char_end,c.ranges,d.source_id,
                                      d.id,d.page_count
                               FROM chunks c JOIN documents d ON d.id=c.document_id
                               WHERE c.id=%s""", (item["chunk_id"],)).fetchone()
        if not chunk:
            skipped.append({"evidence_id": item["evidence_id"], "reason": "chunk_missing"})
            continue
        try:
            if dry_run:
                class _DryRollback(Exception):
                    pass
                try:
                    with conn.transaction():
                        _insert_span(conn, item["evidence_id"], chunk, item["quote"])
                        raise _DryRollback()
                except _DryRollback:
                    would.append(item["evidence_id"])
            else:
                with conn.transaction():
                    span_id = _insert_span(conn, item["evidence_id"], chunk, item["quote"])
                    conn.execute("""INSERT INTO audit_log
                        (actor,action,entity,entity_id,detail)
                        VALUES (%s,'evidence.span.repair','knowledge_evidence',%s,%s)""",
                        (actor, item["evidence_id"],
                         json.dumps({"span_id": span_id, "project_id": project_id,
                                     "class_before": "quote_only"}, ensure_ascii=False)))
                repaired += 1
        except Exception as exc:  # noqa: BLE001
            skipped.append({"evidence_id": item["evidence_id"],
                            "reason": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
    return {"project_id": project_id, "dry_run": dry_run, "candidates": len(candidates),
            "would_repair": len(would), "repaired": repaired,
            "would_ids": would, "skipped": skipped}
