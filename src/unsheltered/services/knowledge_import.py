"""G2-B-B2-1：JSONL 知识导入的最小实现。

边界：
- 只写 knowledge_units / knowledge_evidence / audit_log；
- 不新增迁移；不调用模型 API；
- 预校验全部通过后才开始导入事务；
- 每条 item 独立 SAVEPOINT；unit 与 evidence 原子提交；
- dry-run 只读，不写 DB（含 audit）。

已知 schema 限制：knowledge_units 没有 chunk_id/document_id 列（021 未应用）。
因此本工具要求每条 item 至少有一条 evidence 锚定到主 chunk，document/chunk
由 evidence 推导并参与幂等比较；无锚点的 AI 推断拒绝导入（避免无法追溯）。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

KIND = {"concept", "theory", "fact", "case", "opinion", "method"}
PROVENANCE = {"imported", "ai"}
STANCE = {"supports", "refutes", "context"}
SOURCE_QUALITY = {"primary", "peer_reviewed", "academic_book",
                  "official_stats", "reliable_news", "commentary"}
FRESHNESS = {"long_term", "period", "short_term", "realtime"}
EVIDENCE_STATUS = {"verified", "cross_checked", "single_source", "disputed", "unverified"}
REQUIRED = ("item_id", "source_id", "document_id", "chunk_id", "code",
            "kind", "provenance", "statement", "review_state")


class ImportValidationError(RuntimeError):
    def __init__(self, errors: List[Dict[str, Any]]):
        self.errors = errors
        super().__init__("JSONL 预校验失败：%d 个错误" % len(errors))


class ImportError(RuntimeError):
    pass


@dataclass
class Validation:
    valid: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[Dict[str, Any]] = field(default_factory=list)
    total: int = 0


def _short(value: Any, limit: int = 120) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _err(errors: List[Dict[str, Any]], item_id: str, field_name: str,
         actual: Any, expected: str, reason: str) -> None:
    errors.append({"item_id": item_id, "field": field_name,
                   "actual": _short(actual), "expected": expected, "reason": reason})


def _chunk_info(conn, chunk_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        """SELECT c.id, c.document_id, c.body, c.locator,
                  d.source_id, d.source_file_id, f.source_id
           FROM chunks c
           JOIN documents d ON d.id = c.document_id
           LEFT JOIN source_files f ON f.id = d.source_file_id
           WHERE c.id = %s""", (chunk_id,)).fetchone()
    if not row:
        return None
    return {"chunk_id": str(row[0]), "document_id": str(row[1]), "body": row[2],
            "locator": row[3], "document_source_id": str(row[4]),
            "source_file_id": str(row[5]) if row[5] else None,
            "source_file_source_id": str(row[6]) if row[6] else None}


def _validate_chunk_ref(conn, errors, item_id, field_name, chunk_id,
                        expected_document_id, expected_source_id) -> Optional[Dict[str, Any]]:
    try:
        uuid.UUID(str(chunk_id))
    except (ValueError, AttributeError, TypeError):
        _err(errors, item_id, field_name, chunk_id, "uuid", "chunk_id 不是合法 UUID")
        return None
    info = _chunk_info(conn, str(chunk_id))
    if info is None:
        _err(errors, item_id, field_name, chunk_id, "存在的 chunk", "chunk 不存在")
        return None
    if info["document_id"] != expected_document_id:
        _err(errors, item_id, field_name, chunk_id,
             "document_id=%s" % expected_document_id, "chunk 不属于该 document")
        return None
    if info["document_source_id"] != expected_source_id:
        _err(errors, item_id, field_name, chunk_id,
             "source_id=%s" % expected_source_id, "chunk 不属于该 source")
        return None
    if info["source_file_source_id"] is not None and info["source_file_source_id"] != expected_source_id:
        _err(errors, item_id, field_name, chunk_id,
             "source_id=%s" % expected_source_id, "chunk 的 source_file 归属不一致")
        return None
    return info


def validate_items(conn, items: List[Dict[str, Any]]) -> Validation:
    result = Validation(total=len(items))
    seen_codes: Dict[str, str] = {}
    seen_item_ids = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            _err(result.errors, "line-%d" % (index + 1), "item", item, "object", "JSONL 行必须是对象")
            continue
        item_id = item.get("item_id")
        label = str(item_id) if item_id else "line-%d" % (index + 1)
        before = len(result.errors)

        for key in REQUIRED:
            if key not in item or item.get(key) is None:
                _err(result.errors, label, key, item.get(key), "必填", "缺少必填字段")
        if not isinstance(item_id, str) or not item_id.strip():
            _err(result.errors, label, "item_id", item_id, "非空字符串", "item_id 非法")
        elif item_id in seen_item_ids:
            _err(result.errors, label, "item_id", item_id, "唯一", "同批次 item_id 重复")
        else:
            seen_item_ids.add(item_id)

        if item.get("kind") not in KIND:
            _err(result.errors, label, "kind", item.get("kind"), "/".join(sorted(KIND)), "kind 非法")
        if item.get("provenance") not in PROVENANCE:
            _err(result.errors, label, "provenance", item.get("provenance"),
                 "/".join(sorted(PROVENANCE)), "provenance 非法")
        rs = item.get("review_state")
        if item.get("provenance") == "imported":
            if rs not in ("draft", "ai_extracted"):
                _err(result.errors, label, "review_state", rs,
                     "draft/ai_extracted", "imported 只能进入 draft 或兼容旧值 ai_extracted")
        elif rs != "ai_extracted":
            _err(result.errors, label, "review_state", rs,
                 "ai_extracted", "非 imported 导入只能进入 ai_extracted")
        for forbidden in ("reviewed_by", "reviewed_at"):
            if forbidden in item:
                _err(result.errors, label, forbidden, item.get(forbidden), "不允许出现",
                     "JSONL 不得设置审核签名")
        statement = item.get("statement")
        if not isinstance(statement, str) or not (1 <= len(statement.strip()) <= 500):
            _err(result.errors, label, "statement", statement, "1–500 字符", "statement 长度非法")
        code = item.get("code")
        if not isinstance(code, str) or not (1 <= len(code.strip()) <= 128):
            _err(result.errors, label, "code", code, "1–128 字符", "code 非法")
        elif code in seen_codes:
            _err(result.errors, label, "code", code, "唯一", "同批次 code 重复")
        else:
            seen_codes[code] = label

        provenance = item.get("provenance")
        if provenance == "ai" and isinstance(code, str) and not code.startswith("INF-"):
            _err(result.errors, label, "code", code, "INF- 前缀", "AI 推断 code 必须以 INF- 开头")

        source_id = str(item.get("source_id") or "")
        document_id = str(item.get("document_id") or "")
        chunk_id = str(item.get("chunk_id") or "")
        try:
            uuid.UUID(source_id); uuid.UUID(document_id)
        except (ValueError, AttributeError):
            _err(result.errors, label, "source_id/document_id", source_id + "/" + document_id,
                 "uuid", "source_id 或 document_id 不是合法 UUID")
            continue
        primary = _validate_chunk_ref(conn, result.errors, label, "chunk_id",
                                      chunk_id, document_id, source_id)
        if primary is None:
            continue

        quote = item.get("quote")
        locator = item.get("locator")
        if provenance == "imported":
            if not isinstance(quote, str) or not (1 <= len(quote) <= 200):
                _err(result.errors, label, "quote", quote, "1–200 字符", "imported 必须有 quote")
            elif quote not in primary["body"]:
                _err(result.errors, label, "quote", quote[:80], "chunk.body 连续子串", "quote 不是原文连续子串")
            if locator != primary["locator"]:
                _err(result.errors, label, "locator", locator, primary["locator"], "locator 与 chunk 不一致")
        else:
            if quote is not None:
                if not isinstance(quote, str) or not (1 <= len(quote) <= 200):
                    _err(result.errors, label, "quote", quote, "1–200 字符或 null", "AI quote 非法")
                elif quote not in primary["body"]:
                    _err(result.errors, label, "quote", quote[:80], "chunk.body 连续子串", "quote 不是原文连续子串")
            if locator is not None and locator != primary["locator"]:
                _err(result.errors, label, "locator", locator, primary["locator"], "locator 与 chunk 不一致")

        for required_opt in ("source_quality", "freshness"):
            if item.get(required_opt) is None:
                _err(result.errors, label, required_opt, None,
                     "/".join(sorted(SOURCE_QUALITY if required_opt == "source_quality" else FRESHNESS)),
                     "%s 不能为空（DB NOT NULL）" % required_opt)
        for opt, allowed in (("source_quality", SOURCE_QUALITY),
                             ("freshness", FRESHNESS),
                             ("evidence_status", EVIDENCE_STATUS)):
            if item.get(opt) is not None and item[opt] not in allowed:
                _err(result.errors, label, opt, item[opt], "/".join(sorted(allowed)), "%s 非法" % opt)

        evidence = item.get("evidence")
        if not isinstance(evidence, list):
            _err(result.errors, label, "evidence", evidence, "list", "evidence 必须是数组")
            evidence = []
        if not evidence:
            _err(result.errors, label, "evidence", evidence, "至少 1 条",
                 "必须有锚定主 chunk 的 evidence（schema 无 unit.chunk_id）")
        has_primary = False
        seen_ev = set()
        for ev_index, ev in enumerate(evidence):
            ev_label = "%s.evidence[%d]" % (label, ev_index)
            if not isinstance(ev, dict):
                _err(result.errors, ev_label, "evidence", ev, "object", "evidence 项必须是对象")
                continue
            if ev.get("stance") not in STANCE:
                _err(result.errors, ev_label, "stance", ev.get("stance"),
                     "/".join(sorted(STANCE)), "stance 非法")
            if provenance == "ai" and ev.get("stance") == "supports":
                _err(result.errors, ev_label, "stance", "supports", "context/refutes",
                     "AI 推断不得创建 supports 证据")
            ev_chunk = _validate_chunk_ref(conn, result.errors, ev_label, "chunk_id",
                                           ev.get("chunk_id"), document_id, source_id)
            if ev_chunk is None:
                continue
            ev_quote = ev.get("quote")
            if not isinstance(ev_quote, str) or not (1 <= len(ev_quote) <= 200):
                _err(result.errors, ev_label, "quote", ev_quote, "1–200 字符", "evidence quote 非法")
            elif ev_quote not in ev_chunk["body"]:
                _err(result.errors, ev_label, "quote", ev_quote[:80],
                     "chunk.body 连续子串", "evidence quote 不是原文连续子串")
            if ev.get("locator") != ev_chunk["locator"]:
                _err(result.errors, ev_label, "locator", ev.get("locator"),
                     ev_chunk["locator"], "evidence locator 不一致")
            key = (str(ev.get("chunk_id")), ev.get("stance"))
            if key in seen_ev:
                result.warnings.append({"item_id": label, "warning": "duplicate_evidence",
                                        "chunk_id": key[0], "stance": key[1]})
            seen_ev.add(key)
            if str(ev.get("chunk_id")) == chunk_id:
                has_primary = True
        if evidence and not has_primary:
            _err(result.errors, label, "evidence", None, "包含主 chunk 的证据",
                 "缺少锚定主 chunk 的 evidence，无法持久化 document/chunk")
        if len(result.errors) == before:
            result.valid.append(item)
    return result


def _existing(conn, code: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        """SELECT id, source_id, kind, provenance, statement, quote, locator
           FROM knowledge_units WHERE code=%s""", (code,)).fetchone()
    if not row:
        return None
    unit_id = str(row[0])
    evidence = conn.execute(
        """SELECT chunk_id, stance, quote, locator FROM knowledge_evidence
           WHERE knowledge_unit_id=%s""", (unit_id,)).fetchall()
    return {"unit_id": unit_id, "source_id": str(row[1]), "kind": row[2],
            "provenance": row[3], "statement": row[4], "quote": row[5],
            "locator": row[6],
            "evidence": sorted([(str(e[0]), e[1], e[2], e[3]) for e in evidence])}


def _item_evidence(item) -> List[Tuple[str, str, Optional[str], str]]:
    return sorted((str(e["chunk_id"]), e["stance"], e.get("quote"), e["locator"])
                  for e in item.get("evidence", []))


def _same(item, existing) -> bool:
    unit_fields = ("source_id", "kind", "provenance", "statement")
    if any(str(item.get(k)) != str(existing.get(k)) for k in unit_fields):
        return False
    if item.get("provenance") == "imported":
        if item.get("quote") != existing.get("quote") or item.get("locator") != existing.get("locator"):
            return False
    return _item_evidence(item) == existing["evidence"]


def _plan(conn, item) -> str:
    existing = _existing(conn, item["code"])
    if existing is None:
        return "insert"
    return "skip" if _same(item, existing) else "conflict"


def dry_run(conn, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    validation = validate_items(conn, items)
    counts = {"total": validation.total, "invalid": 0, "valid": len(validation.valid),
              "would_insert": 0, "would_skip": 0, "conflicts": 0,
              "warnings": len(validation.warnings), "errors": validation.errors}
    counts["invalid"] = validation.total - len(validation.valid)
    for item in validation.valid:
        action = _plan(conn, item)
        counts[{"insert": "would_insert", "skip": "would_skip",
                "conflict": "conflicts"}[action]] += 1
    counts["dry_run"] = True
    return counts


def import_items(conn, items: List[Dict[str, Any]], batch_id: Optional[str] = None,
                 actor: str = "cli") -> Dict[str, Any]:
    validation = validate_items(conn, items)
    if validation.errors:
        raise ImportValidationError(validation.errors)
    batch_id = batch_id or "kimp-%s" % uuid.uuid4().hex[:12]
    started = time.time()
    inserted = skipped = conflicts = failed = 0
    failures: List[Dict[str, Any]] = []
    with conn.transaction():
        for item in validation.valid:
            action = _plan(conn, item)
            if action == "skip":
                skipped += 1
                continue
            if action == "conflict":
                conflicts += 1
                failures.append({"item_id": item["item_id"], "code": item["code"],
                                 "reason": "code_conflict", "action": None})
                continue
            primary_locator = next((ev["locator"] for ev in item["evidence"]
                                    if str(ev["chunk_id"]) == item["chunk_id"]), None)
            try:
                with conn.transaction():  # savepoint
                    unit_id = conn.execute(
                        """INSERT INTO knowledge_units
                           (code, kind, statement, source_id, locator, quote,
                            source_quality, freshness, evidence_status, provenance,
                            review_state, discipline)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                           RETURNING id""",
                        (item["code"], item["kind"], item["statement"],
                         item["source_id"],
                         item.get("locator") or primary_locator,
                         item.get("quote") if item["provenance"] == "imported" else None,
                         item["source_quality"], item["freshness"],
                         item.get("evidence_status") or "unverified", item["provenance"],
                         "draft" if item["provenance"] == "imported" else "ai_extracted",
                         item.get("discipline") or [])).fetchone()[0]
                    for ev in item["evidence"]:
                        evidence_id = conn.execute(
                            """INSERT INTO knowledge_evidence
                               (knowledge_unit_id, chunk_id, stance, locator, quote)
                               VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                            (unit_id, ev["chunk_id"], ev["stance"],
                             ev["locator"], ev.get("quote"))).fetchone()[0]
                        # 人工/导入 Evidence 也写 Span：quote 已经通过“chunk 连续子串”
                        # 校验，可验证时记录 page_char，否则记录 unverified。
                        if item["provenance"] == "imported" and ev.get("quote"):
                            from .evidence_store import _insert_span
                            chunk = conn.execute(
                                """SELECT c.id,c.body,c.locator,c.page_start,c.page_end,
                                          c.char_start,c.char_end,c.ranges,d.source_id,
                                          d.id,d.page_count
                                   FROM chunks c JOIN documents d ON d.id=c.document_id
                                   WHERE c.id=%s""", (ev["chunk_id"],)).fetchone()
                            if chunk:
                                _insert_span(conn, str(evidence_id), chunk, ev["quote"])
                inserted += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其他条
                failed += 1
                failures.append({"item_id": item["item_id"], "code": item["code"],
                                 "reason": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
                                 "action": "rolled_back"})
        elapsed_ms = int((time.time() - started) * 1000)
        detail = {"batch_id": batch_id, "total": len(items),
                  "inserted": inserted, "skipped": skipped, "conflicts": conflicts,
                  "failed": failed, "elapsed_ms": elapsed_ms, "dry_run": False}
        conn.execute(
            """INSERT INTO audit_log (actor, action, entity, entity_id, detail)
               VALUES (%s, 'knowledge.extract.import', 'knowledge_batch', %s, %s)""",
            (actor, uuid.uuid4(), json.dumps(detail, ensure_ascii=False)))
    return {"batch_id": batch_id, "total": len(items), "inserted": inserted,
            "skipped": skipped, "conflicts": conflicts, "failed": failed,
            "failures": failures, "warnings": validation.warnings, "dry_run": False}


def load_jsonl(path: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    items: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError as exc:
                errors.append({"item_id": "line-%d" % lineno, "field": "json",
                               "actual": line[:80], "expected": "合法 JSON",
                               "reason": str(exc)})
                continue
            if not isinstance(value, dict):
                errors.append({"item_id": "line-%d" % lineno, "field": "item",
                               "actual": _short(value), "expected": "object",
                               "reason": "JSONL 行必须是对象"})
                continue
            items.append(value)
    return items, errors
