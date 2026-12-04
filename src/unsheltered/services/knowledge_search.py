"""G2-B-B2-5：最小只读知识检索与证据回溯。

边界：
- 只读：不写 knowledge_units/knowledge_evidence/audit_log；
- 关键词使用 ILIKE，不声称语义检索；
- 向量检索、Agent、研究简报不在本模块范围。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional
import uuid

KINDS = {"concept", "theory", "fact", "case", "opinion", "method"}
STATUS_OK = "ok"
STATUS_NOT_FOUND = "not_found"
STATUS_EVIDENCE_UNAVAILABLE = "evidence_unavailable"
STATUS_INVALID = "invalid_query"


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _invalid(reason: str, field: str = "") -> Dict[str, Any]:
    return {"status": STATUS_INVALID, "error": reason, "field": field}


def _unit_from_row(row) -> Dict[str, Any]:
    return {
        "id": str(row[0]),
        "code": row[1],
        "kind": row[2],
        "statement": row[3],
        "source_id": str(row[4]),
        "locator": row[5],
        "quote": row[6],
        "discipline": row[7],
        "source_quality": row[8],
        "freshness": row[9],
        "evidence_status": row[10],
        "provenance": row[11],
        "review_state": row[12],
        "reviewed_by": row[13],
        "reviewed_at": row[14],
        "created_at": row[15],
        "updated_at": row[16],
        "deleted_at": row[17],
        "has_embedding": bool(row[18]),
    }


_UNIT_COLUMNS = """u.id,u.code,u.kind,u.statement,u.source_id,u.locator,u.quote,
u.discipline,u.source_quality,u.freshness,u.evidence_status,u.provenance,
u.review_state,u.reviewed_by,u.reviewed_at,u.created_at,u.updated_at,
u.deleted_at,(u.embedding IS NOT NULL) AS has_embedding"""


def search_knowledge(conn, code: Optional[str] = None, kind: Optional[str] = None,
                     query: Optional[str] = None, limit: int = 20) -> Dict[str, Any]:
    """按 code/kind/statement 关键词组合检索知识。

    code 精确；kind 枚举；query 为 ILIKE 关键词，不是语义检索。
    """
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        return _invalid("limit 必须是 1–100 的整数", "limit")
    clauses: List[str] = ["u.deleted_at IS NULL"]
    params: List[Any] = []
    code = code.strip() if isinstance(code, str) else code
    query = query.strip() if isinstance(query, str) else query
    if code is not None:
        if not isinstance(code, str) or not code:
            return _invalid("code 必须是非空字符串", "code")
        clauses.append("u.code = %s")
        params.append(code)
    if kind is not None:
        if kind not in KINDS:
            return _invalid("kind 必须是 %s 之一" % "/".join(sorted(KINDS)), "kind")
        clauses.append("u.kind = %s")
        params.append(kind)
    if query is not None:
        if not isinstance(query, str) or not query:
            return _invalid("query 必须是非空字符串", "query")
        clauses.append("u.statement ILIKE %s")
        params.append("%" + query + "%")
    if not (code or kind or query):
        return _invalid("至少提供 code、kind、query 之一", "")

    sql = ("""SELECT %s, count(e.id) AS evidence_count
              FROM knowledge_units u
              LEFT JOIN knowledge_evidence e ON e.knowledge_unit_id = u.id
              WHERE %s
              GROUP BY u.id
              ORDER BY u.code
              LIMIT %%s""" % (_UNIT_COLUMNS, " AND ".join(clauses)))
    rows = conn.execute(sql, tuple(params + [limit])).fetchall()
    if not rows:
        return {"status": STATUS_NOT_FOUND, "count": 0, "records": []}
    unit_ids = [str(r[0]) for r in rows]
    ev_rows = conn.execute(
        """SELECT knowledge_unit_id, stance, chunk_id, locator, quote
           FROM knowledge_evidence WHERE knowledge_unit_id = ANY(%s)
           ORDER BY knowledge_unit_id, stance, chunk_id""",
        (unit_ids,)).fetchall()
    ev_by_unit: Dict[str, List[Dict[str, Any]]] = {}
    for e in ev_rows:
        ev_by_unit.setdefault(str(e[0]), []).append({
            "stance": e[1], "chunk_id": str(e[2]), "locator": e[3],
            "quote_preview": (e[4] or "")[:80],
        })
    records = []
    for r in rows:
        unit = _unit_from_row(r)
        evidence = ev_by_unit.get(unit["id"], [])
        unit["evidence_count"] = int(r[19])
        unit["evidence_summary"] = evidence
        unit["supports_count"] = sum(1 for e in evidence if e["stance"] == "supports")
        unit["context_count"] = sum(1 for e in evidence if e["stance"] == "context")
        records.append(unit)
    return {"status": STATUS_OK, "count": len(records), "records": _jsonable(records)}


def get_knowledge(conn, code: str) -> Dict[str, Any]:
    """按 code 返回完整 unit 和全部 evidence，并检查 unit→evidence→chunk→document→source 链路。"""
    if not isinstance(code, str) or not code.strip():
        return _invalid("code 必须是非空字符串", "code")
    code = code.strip()
    row = conn.execute(
        "SELECT %s FROM knowledge_units u WHERE u.code=%%s AND u.deleted_at IS NULL" % _UNIT_COLUMNS,
        (code,)).fetchone()
    if row is None:
        return {"status": STATUS_NOT_FOUND, "code": code}
    unit = _unit_from_row(row)
    ev_rows = conn.execute(
        """SELECT e.id,e.stance,e.chunk_id,e.locator,e.quote,e.extraction_run_id,e.created_at,
                  c.id,c.document_id,c.body,c.locator,c.page_start,c.page_end,c.ordinal,
                  c.obj_type,c.structure_status,c.ranges,
                  d.id,d.source_id,d.version,d.is_current,d.kind,d.parser,d.parser_version,
                  d.file_sha256,d.page_count,d.language,d.status,
                  s.id,s.title,s.kind,s.year,s.language,s.url
           FROM knowledge_evidence e
           LEFT JOIN chunks c ON c.id=e.chunk_id
           LEFT JOIN documents d ON d.id=c.document_id
           LEFT JOIN sources s ON s.id=d.source_id
           WHERE e.knowledge_unit_id=%s
           ORDER BY e.stance,e.chunk_id,e.id""", (unit["id"],)).fetchall()
    if not ev_rows:
        return {"status": STATUS_EVIDENCE_UNAVAILABLE, "code": code,
                "unit": _jsonable(unit), "problems": ["no_evidence"]}

    problems: List[str] = []
    evidence: List[Dict[str, Any]] = []
    for e in ev_rows:
        ev = {
            "id": str(e[0]), "stance": e[1], "chunk_id": str(e[2]),
            "locator": e[3], "quote": e[4],
            "extraction_run_id": str(e[5]) if e[5] else None,
            "created_at": e[6],
            "chunk": None, "document": None, "source": None,
        }
        if e[7] is None:
            problems.append("chunk_missing:%s" % ev["chunk_id"])
        else:
            ev["chunk"] = {
                "id": str(e[7]), "document_id": str(e[8]), "body": e[9],
                "locator": e[10], "page_start": e[11], "page_end": e[12],
                "ordinal": e[13], "obj_type": e[14], "structure_status": e[15],
                "ranges": e[16],
            }
            if e[17] is None:
                problems.append("document_missing:%s" % ev["chunk_id"])
            else:
                ev["document"] = {
                    "id": str(e[17]), "source_id": str(e[18]), "version": e[19],
                    "is_current": e[20], "kind": e[21], "parser": e[22],
                    "parser_version": e[23], "file_sha256": e[24],
                    "page_count": e[25], "language": e[26], "status": e[27],
                }
                if e[18] is not None and str(e[18]) != unit["source_id"]:
                    problems.append("document_source_mismatch:%s" % ev["chunk_id"])
                if e[28] is None:
                    problems.append("source_missing:%s" % ev["chunk_id"])
                else:
                    ev["source"] = {
                        "id": str(e[28]), "title": e[29], "kind": e[30],
                        "year": e[31], "language": e[32], "url": e[33],
                    }
                    if str(e[28]) != unit["source_id"]:
                        problems.append("source_mismatch:%s" % ev["chunk_id"])
            if ev["chunk"] is not None:
                if not ev["quote"] or ev["quote"] not in ev["chunk"]["body"]:
                    problems.append("quote_not_in_chunk:%s" % ev["chunk_id"])
                if ev["locator"] != ev["chunk"]["locator"]:
                    problems.append("locator_mismatch:%s" % ev["chunk_id"])
        evidence.append(ev)

    if problems:
        return {"status": STATUS_EVIDENCE_UNAVAILABLE, "code": code,
                "unit": _jsonable(unit), "evidence": _jsonable(evidence),
                "problems": problems}
    return {"status": STATUS_OK, "code": code, "unit": _jsonable(unit),
            "evidence_count": len(evidence), "evidence": _jsonable(evidence),
            "supports_count": sum(1 for e in evidence if e["stance"] == "supports"),
            "context_count": sum(1 for e in evidence if e["stance"] == "context")}
