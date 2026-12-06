"""G2-C-04：Evidence 数据库闭环服务。

边界：
- 候选、审核、Span、Brief 版本写入数据库；
- 原始 Evidence 不 UPDATE/DELETE；
- 修订是新增 Evidence 行 + supersedes 链；
- 人工审核必须提供 reviewer/reason；不自动接受。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional


class EvidenceStoreError(RuntimeError):
    pass


def table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(%s)", ("public." + name,)).fetchone()[0] is not None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def persist_candidates(conn, result: Dict[str, Any], *, actor: str = "extractor") -> List[str]:
    """把 C-02A 返回的候选持久化；只写候选，不写正式 Evidence。"""
    if not table_exists(conn, "extraction_candidates"):
        raise EvidenceStoreError("extraction_candidates 不存在：需要先应用 026")
    inserted = []
    for cand in result.get("candidates", []):
        run_id = cand.get("extraction_run_id") or result.get("extraction_run_id")
        if not run_id:
            raise EvidenceStoreError("候选缺少 extraction_run_id")
        key = cand.get("candidate_id")
        if not key:
            raise EvidenceStoreError("候选缺少 candidate_id")
        row = conn.execute(
            """INSERT INTO extraction_candidates
               (candidate_key, extraction_run_id, document_id, chunk_id, source_id,
                quote, statement, evidence_type, temporal, subjects, uncertainty,
                validation_status, validation_errors)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,'valid','[]'::jsonb)
               ON CONFLICT (candidate_key) DO NOTHING
               RETURNING id""",
            (key, run_id, cand["document_id"], cand["chunk_id"], cand["source_id"],
             cand["quote"], cand["statement"], cand["evidence_type"],
             json.dumps(cand.get("temporal") or {}, ensure_ascii=False),
             cand.get("subjects") or [], cand.get("uncertainty") or "low")).fetchone()
        if row:
            inserted.append(str(row[0]))
    return inserted


def _candidate(conn, key: str):
    row = conn.execute(
        """SELECT id,candidate_key,extraction_run_id,document_id,chunk_id,source_id,
                  quote,statement,evidence_type,temporal,subjects,uncertainty,validation_status
           FROM extraction_candidates WHERE candidate_key=%s""", (key,)).fetchone()
    if not row:
        raise EvidenceStoreError("候选不存在：%s" % key)
    if row[12] != "valid":
        raise EvidenceStoreError("候选未通过校验：%s" % key)
    return row


def _chunk_info(conn, chunk_id: str):
    row = conn.execute(
        """SELECT c.id,c.body,c.locator,c.page_start,c.page_end,c.char_start,c.char_end,c.ranges,
                  d.source_id,d.id,d.page_count
           FROM chunks c JOIN documents d ON d.id=c.document_id WHERE c.id=%s""",
        (chunk_id,)).fetchone()
    if not row:
        raise EvidenceStoreError("chunk 不存在：%s" % chunk_id)
    return row


def _quote_span(chunk, quote: str):
    """在单页 chunk 的正文/ranges 中定位 quote，返回页内字符范围。

    chunking 约定 body = "\n".join(page_text[r0:r1] for r in ranges)。
    ranges 片段内部可能仍有换行，不能简单用 body.split("\n") 对齐；
    这里用 ranges 的长度重建 body 边界。
    """
    body = chunk[1] or ""
    ranges = chunk[7] or []
    if not quote or quote not in body:
        return None
    if body.count(quote) != 1:
        return None
    if chunk[3] != (chunk[4] if chunk[4] is not None else chunk[3]):
        return None
    if not ranges:
        return None
    lengths = [int(r[1]) - int(r[0]) for r in ranges]
    if any(n <= 0 for n in lengths):
        return None
    if len(body) != sum(lengths) + max(0, len(lengths) - 1):
        return None
    starts = []
    boff = 0
    for length, rng in zip(lengths, ranges):
        starts.append((boff, boff + length, int(rng[0]), int(rng[1])))
        boff += length + 1
    pos = body.find(quote)
    end = pos + len(quote)
    mapped = []
    for b0, b1, c0, _c1 in starts:
        a, b = max(pos, b0), min(end, b1)
        if a < b:
            mapped.append([c0 + (a - b0), c0 + (b - b0)])
    if not mapped:
        return None
    return mapped[0][0], mapped[-1][1], mapped

def _insert_span(conn, evidence_id: str, chunk, quote: str,
                 precision: str = "chunk") -> str:
    body = chunk[1] or ""
    if not isinstance(quote, str) or not quote.strip() or quote not in body:
        raise EvidenceStoreError("quote 不是 chunk.body 的连续子串，拒绝写 Span")
    page_start = chunk[3]
    page_end = chunk[4] if chunk[4] is not None else page_start
    page_count = chunk[10] if len(chunk) > 10 else None
    if page_start is None or page_end is None or page_start < 1 or page_end < page_start:
        raise EvidenceStoreError("chunk 页码非法，拒绝写 Span")
    if page_count is not None and page_end > page_count:
        raise EvidenceStoreError("chunk 页码超出 Document.page_count，拒绝写 Span")
    span = (_quote_span(chunk, quote)
            if page_start == page_end and page_count is not None else None)
    if span is not None:
        _page_start_char, _page_end_char, mapped = span
        # DB 契约：verified span 的 char_start/char_end 是 Chunk.body 的真实字符偏移。
        char_start = body.find(quote)
        char_end = char_start + len(quote)
        precision = "page_char"
        validation_status = "verified"
    else:
        # 跨页、重复文本、ranges 不完整或无法精确 round-trip：只能写 unverified。
        char_start = char_end = None
        mapped = chunk[7] or []
        precision = "chunk"
        validation_status = "unverified"
    return str(conn.execute(
        """INSERT INTO evidence_spans
           (evidence_id,page_start,page_end,char_start,char_end,ranges,
            precision,quote_sha256,validation_status)
           VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
           RETURNING id""",
        (evidence_id, page_start, page_end, char_start, char_end,
         json.dumps(mapped, ensure_ascii=False), precision, _sha(quote),
         validation_status)).fetchone()[0])


def promote_candidate(conn, candidate_key: str, *, unit_code: str,
                      reviewer: str, reason: str,
                      actor: str = "evidence-store",
                      project_id: Optional[str] = None) -> Dict[str, Any]:
    """人工接受候选：创建 Knowledge Unit + Evidence + 属性 + Span + accepted review。"""
    if not reviewer.strip():
        raise EvidenceStoreError("reviewer 不能为空；不得伪造人工审核")
    if not reason.strip():
        raise EvidenceStoreError("reason 不能为空")
    if not unit_code.strip():
        raise EvidenceStoreError("unit_code 不能为空")
    # 整个 promotion 是一个业务事务：unit/evidence/attributes/span/review 全有或全无。
    with conn.transaction():
        cand = _candidate(conn, candidate_key)
        if project_id:
            # 候选本身不携带项目；项目边界由候选来源的正式绑定决定。
            bound = conn.execute(
                """SELECT 1 FROM project_sources
                   WHERE project_id=%s AND source_id=%s""",
                (project_id, cand[5])).fetchone()
            if not bound:
                raise EvidenceStoreError("Candidate 的来源未绑定到项目，拒绝 promotion")
        existing = conn.execute(
            "SELECT evidence_id FROM evidence_attributes WHERE candidate_id=%s",
            (cand[0],)).fetchone()
        if existing:
            return {"status": "already_promoted", "evidence_id": str(existing[0])}
        chunk = _chunk_info(conn, str(cand[4]))
        if str(cand[3]) != str(chunk[9]):
            raise EvidenceStoreError("候选 document_id 与 chunk 所属 Document 不一致")
        if str(cand[5]) != str(chunk[8]):
            raise EvidenceStoreError("候选 source_id 与 chunk 所属 Source 不一致")
        if cand[6] not in (chunk[1] or ""):
            raise EvidenceStoreError("候选 quote 不在 chunk.body 中，拒绝 promotion")
        kind = {"direct": "fact", "derived": "fact",
                "model_interpretation": "opinion", "uncertain": "concept"}[cand[8]]
        stance = "supports" if cand[8] == "direct" else "context"
        unit_id = conn.execute(
            """INSERT INTO knowledge_units
               (code,kind,statement,source_id,locator,quote,source_quality,freshness,
                evidence_status,provenance,review_state)
               VALUES (%s,%s,%s,%s,%s,%s,'commentary','period','unverified','ai','ai_extracted')
               RETURNING id""",
            (unit_code, kind, cand[7], cand[5], chunk[2], cand[6])).fetchone()[0]
        evidence_id = conn.execute(
            """INSERT INTO knowledge_evidence
               (knowledge_unit_id,chunk_id,stance,locator,quote,extraction_run_id)
               VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
            (unit_id, cand[4], stance, chunk[2], cand[6], cand[2])).fetchone()[0]
        conn.execute(
            """INSERT INTO evidence_attributes
               (evidence_id,candidate_id,evidence_type,temporal,subjects,uncertainty)
               VALUES (%s,%s,%s,%s::jsonb,%s,%s)""",
            (evidence_id, cand[0], cand[8],
             json.dumps(cand[9] or {}, ensure_ascii=False), cand[10] or [], cand[11]))
        span_id = _insert_span(conn, str(evidence_id), chunk, cand[6])
        review_id = conn.execute(
            """INSERT INTO evidence_reviews (evidence_id,decision,reviewer,reason)
               VALUES (%s,'accepted',%s,%s) RETURNING id""",
            (evidence_id, reviewer, reason)).fetchone()[0]
        return {"status": "promoted", "unit_id": str(unit_id),
                "evidence_id": str(evidence_id), "span_id": span_id,
                "review_id": str(review_id)}


def record_review(conn, evidence_id: str, decision: str, reviewer: str,
                  reason: str, replacement_evidence_id: Optional[str] = None) -> str:
    if decision not in ("accepted", "rejected", "needs_revision"):
        raise EvidenceStoreError("非法审核决定：%s" % decision)
    if not reviewer.strip() or not reason.strip():
        raise EvidenceStoreError("reviewer 和 reason 不能为空")
    if replacement_evidence_id:
        row = conn.execute("SELECT 1 FROM knowledge_evidence WHERE id=%s",
                           (replacement_evidence_id,)).fetchone()
        if not row:
            raise EvidenceStoreError("replacement_evidence_id 不存在")
    return str(conn.execute(
        """INSERT INTO evidence_reviews
           (evidence_id,decision,reviewer,reason,replacement_evidence_id)
           VALUES (%s,%s,%s,%s,%s) RETURNING id""",
        (evidence_id, decision, reviewer, reason, replacement_evidence_id)).fetchone()[0])


def latest_review(conn, evidence_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        """SELECT decision,reviewer,reason,replacement_evidence_id,created_at
           FROM v_evidence_latest_review WHERE evidence_id=%s""", (evidence_id,)).fetchone()
    if not row:
        return None
    return {"decision": row[0], "reviewer": row[1], "reason": row[2],
            "replacement_evidence_id": str(row[3]) if row[3] else None,
            "created_at": row[4].isoformat()}


def revise_evidence(conn, evidence_id: str, *, quote: str, reviewer: str,
                    reason: str, actor: str = "evidence-store") -> Dict[str, Any]:
    """在原文 chunk 上创建新的 Evidence 行，旧行不修改。"""
    if not reviewer.strip() or not reason.strip():
        raise EvidenceStoreError("reviewer 和 reason 不能为空")
    with conn.transaction():
        old = conn.execute(
            """SELECT knowledge_unit_id,chunk_id,stance,locator,extraction_run_id
               FROM knowledge_evidence WHERE id=%s FOR UPDATE""", (evidence_id,)).fetchone()
        if not old:
            raise EvidenceStoreError("Evidence 不存在：%s" % evidence_id)
        chunk = _chunk_info(conn, str(old[1]))
        if not isinstance(quote, str) or not quote.strip() or quote not in (chunk[1] or ""):
            raise EvidenceStoreError("修订 quote 不在 chunk.body 中，拒绝插入")
        new_id = conn.execute(
            """INSERT INTO knowledge_evidence
               (knowledge_unit_id,chunk_id,stance,locator,quote,extraction_run_id,
                supersedes_evidence_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (old[0], old[1], old[2], old[3], quote, old[4], evidence_id)).fetchone()[0]
        old_attr = conn.execute(
            """SELECT evidence_type,temporal,subjects,uncertainty
               FROM evidence_attributes WHERE evidence_id=%s""", (evidence_id,)).fetchone()
        if old_attr:
            conn.execute(
                """INSERT INTO evidence_attributes
                   (evidence_id,candidate_id,evidence_type,temporal,subjects,uncertainty)
                   VALUES (%s,NULL,%s,%s::jsonb,%s,%s)""",
                (new_id, old_attr[0], json.dumps(old_attr[1], ensure_ascii=False),
                 old_attr[2], old_attr[3]))
        _insert_span(conn, str(new_id), chunk, quote)
        record_review(conn, evidence_id, "needs_revision", reviewer, reason,
                      replacement_evidence_id=str(new_id))
        return {"status": "revised", "evidence_id": str(new_id),
                "supersedes": evidence_id}



def list_candidates(conn, limit: int = 50) -> List[Dict[str, Any]]:
    if not table_exists(conn, "extraction_candidates"):
        return []
    limit = max(1, min(int(limit), 200))
    rows = conn.execute(
        """SELECT c.id,c.candidate_key,c.extraction_run_id,c.document_id,c.chunk_id,c.source_id,
                  c.quote,c.statement,c.evidence_type,c.uncertainty,c.validation_status,c.created_at,
                  oc.model, er.prompt_version_id, oc.prompt_sha256
           FROM extraction_candidates c
           LEFT JOIN LATERAL (
               SELECT mc.model, mc.prompt_sha256 FROM extraction_run_calls erc
               JOIN model_calls mc ON mc.request_id=erc.model_call_request_id
               WHERE erc.extraction_run_id=c.extraction_run_id
               ORDER BY erc.call_order LIMIT 1
           ) oc ON true
           LEFT JOIN extraction_runs er ON er.id=c.extraction_run_id
           ORDER BY c.created_at DESC, c.id DESC LIMIT %s""",
        (limit,)).fetchall()
    return [{"id": str(r[0]), "candidate_key": r[1], "extraction_run_id": str(r[2]),
             "document_id": str(r[3]), "chunk_id": str(r[4]), "source_id": str(r[5]),
             "quote": r[6], "statement": r[7], "evidence_type": r[8],
             "uncertainty": r[9], "validation_status": r[10],
             "created_at": r[11].isoformat(), "model": r[12],
             "prompt_version_id": str(r[13]) if r[13] else None} for r in rows]


def evidence_detail(conn, evidence_id: str) -> Dict[str, Any]:
    row = conn.execute(
        """SELECT e.id,e.knowledge_unit_id,e.chunk_id,e.stance,e.locator,e.quote,
                  e.extraction_run_id,e.supersedes_evidence_id,e.created_at,
                  u.code,u.statement,u.source_id,u.review_state
           FROM knowledge_evidence e JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           WHERE e.id=%s""", (evidence_id,)).fetchone()
    if not row:
        raise EvidenceStoreError("Evidence 不存在：%s" % evidence_id)
    attrs = conn.execute(
        """SELECT evidence_type,temporal,subjects,uncertainty
           FROM evidence_attributes WHERE evidence_id=%s""", (evidence_id,)).fetchone()
    spans = conn.execute(
        """SELECT page_start,page_end,char_start,char_end,ranges,bbox,precision,
                  quote_sha256,validation_status
           FROM evidence_spans WHERE evidence_id=%s ORDER BY created_at""",
        (evidence_id,)).fetchall()
    reviews = conn.execute(
        """SELECT decision,reviewer,reason,replacement_evidence_id,created_at
           FROM evidence_reviews WHERE evidence_id=%s ORDER BY created_at,review_seq""",
        (evidence_id,)).fetchall()
    return {
        "evidence_id": str(row[0]), "knowledge_unit_id": str(row[1]),
        "chunk_id": str(row[2]), "stance": row[3], "locator": row[4],
        "quote": row[5], "extraction_run_id": str(row[6]) if row[6] else None,
        "supersedes_evidence_id": str(row[7]) if row[7] else None,
        "created_at": row[8].isoformat(), "unit_code": row[9],
        "statement": row[10], "source_id": str(row[11]), "unit_review_state": row[12],
        "attributes": ({"evidence_type": attrs[0], "temporal": attrs[1],
                        "subjects": attrs[2], "uncertainty": attrs[3]} if attrs else None),
        "spans": [{"page_start": r[0], "page_end": r[1], "char_start": r[2],
                   "char_end": r[3], "ranges": r[4], "bbox": r[5],
                   "precision": r[6], "quote_sha256": r[7],
                   "validation_status": r[8]} for r in spans],
        "reviews": [{"decision": r[0], "reviewer": r[1], "reason": r[2],
                     "replacement_evidence_id": str(r[3]) if r[3] else None,
                     "created_at": r[4].isoformat()} for r in reviews],
        "latest_review": latest_review(conn, evidence_id),
    }


def list_brief_versions(conn, research_id: str) -> List[Dict[str, Any]]:
    if not table_exists(conn, "research_brief_versions"):
        return []
    rows = conn.execute(
        """SELECT id,version,status,created_by,created_at,markdown
           FROM research_brief_versions WHERE research_id=%s ORDER BY version DESC""",
        (research_id,)).fetchall()
    return [{"id": str(r[0]), "version": r[1], "status": r[2],
             "created_by": r[3], "created_at": r[4].isoformat(),
             "markdown_sha256": _sha(r[5])} for r in rows]

def review_map(conn, evidence_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    if not table_exists(conn, "v_evidence_latest_review"):
        return {}
    if not evidence_ids:
        return {}
    rows = conn.execute(
        """SELECT evidence_id,decision,reviewer,reason,replacement_evidence_id,created_at
           FROM v_evidence_latest_review WHERE evidence_id = ANY(%s)""",
        (evidence_ids,)).fetchall()
    return {
        str(r[0]): {"decision": r[1], "reviewer": r[2], "reason": r[3],
                    "replacement_evidence_id": str(r[4]) if r[4] else None,
                    "created_at": r[5].isoformat()}
        for r in rows
    }


def persist_brief_version(conn, *, research_id: str, markdown: str,
                          structured: Dict[str, Any],
                          evidence_snapshot: Dict[str, Any],
                          actor: str = "research-task") -> Optional[str]:
    if not table_exists(conn, "research_brief_versions"):
        return None
    row = conn.execute(
        "SELECT coalesce(max(version),0)+1 FROM research_brief_versions WHERE research_id=%s",
        (research_id,)).fetchone()
    version = int(row[0])
    return str(conn.execute(
        """INSERT INTO research_brief_versions
           (research_id,version,status,markdown,structured_json,evidence_snapshot,created_by)
           VALUES (%s,%s,'generated',%s,%s::jsonb,%s::jsonb,%s) RETURNING id""",
        (research_id, version, markdown,
         json.dumps(structured, ensure_ascii=False),
         json.dumps(evidence_snapshot, ensure_ascii=False), actor)).fetchone()[0])
