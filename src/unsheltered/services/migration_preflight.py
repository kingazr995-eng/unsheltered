"""Fail-closed, read-only preflight for legacy migration upgrades.

A check has an explicit status:
  PASS / BLOCKED / ERROR / NOT_APPLICABLE

Only PASS or a version-declared NOT_APPLICABLE may count as success. Any
exception, missing expected table, malformed result, or missing required check
makes safe_to_migrate=False.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

PASS = "PASS"
BLOCKED = "BLOCKED"
ERROR = "ERROR"
NOT_APPLICABLE = "NOT_APPLICABLE"

# name, required migration version prefix, required tables, SQL
_CHECKS = [
    ("reviewed_without_evidence", "026", [], """
        SELECT count(*) FROM knowledge_units u
        WHERE u.review_state IN ('reviewed','approved')
          AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e
                          WHERE e.knowledge_unit_id=u.id
                            AND e.quote IS NOT NULL AND btrim(e.quote)<>'')"""),
    ("verified_fact_without_verified_span", "026", [], """
        SELECT count(*) FROM knowledge_units u
        WHERE u.kind='fact' AND u.evidence_status='verified'
          AND u.review_state IN ('reviewed','approved')
          AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e
                          JOIN evidence_spans s ON s.evidence_id=e.id
                          WHERE e.knowledge_unit_id=u.id
                            AND s.validation_status='verified')"""),
    ("rejected_evidence_supporting_finding", "028",
     ["finding_evidence", "v_evidence_latest_review"], """
        SELECT count(*) FROM finding_evidence fe
        WHERE fe.relation='supports' AND EXISTS (
          SELECT 1 FROM v_evidence_latest_review r
          WHERE r.evidence_id=fe.evidence_id AND r.decision='rejected')"""),
    ("duplicate_finding_successors", "028", ["research_findings"], """
        SELECT count(*) FROM (SELECT supersedes_finding_id FROM research_findings
          WHERE supersedes_finding_id IS NOT NULL GROUP BY 1 HAVING count(*)>1) x"""),
    ("duplicate_evidence_successors", "026", ["knowledge_evidence"], """
        SELECT count(*) FROM (SELECT supersedes_evidence_id FROM knowledge_evidence
          WHERE supersedes_evidence_id IS NOT NULL GROUP BY 1 HAVING count(*)>1) x"""),
    ("evidence_cross_source", "020", [], """
        SELECT count(*) FROM knowledge_evidence e
        JOIN knowledge_units u ON u.id=e.knowledge_unit_id
        JOIN chunks c ON c.id=e.chunk_id JOIN documents d ON d.id=c.document_id
        WHERE u.source_id <> d.source_id"""),
    ("document_sourcefile_mismatch", "020", [], """
        SELECT count(*) FROM documents d JOIN source_files f ON f.id=d.source_file_id
        WHERE f.source_id <> d.source_id"""),
    ("verified_span_bad_offset", "026", ["evidence_spans"], """
        SELECT count(*) FROM evidence_spans s
        JOIN knowledge_evidence e ON e.id=s.evidence_id
        JOIN chunks c ON c.id=e.chunk_id
        WHERE s.validation_status='verified' AND s.char_start IS NOT NULL
          AND substring(c.body FROM s.char_start+1 FOR s.char_end-s.char_start) <> e.quote"""),
    ("verified_span_bad_hash", "026", ["evidence_spans"], """
        SELECT count(*) FROM evidence_spans s JOIN knowledge_evidence e ON e.id=s.evidence_id
        WHERE s.validation_status='verified'
          AND s.quote_sha256 <> encode(sha256(convert_to(e.quote,'UTF8')), 'hex')"""),
]


def _version_key(value: Optional[str]) -> int:
    if not value:
        return -1
    head = str(value).split("_", 1)[0]
    try:
        return int(head)
    except ValueError:
        return -1


def _current_version(conn) -> Optional[str]:
    row = conn.execute("SELECT version FROM public.schema_migrations ORDER BY applied_at DESC LIMIT 1").fetchone()
    return str(row[0]) if row else None


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(%s)", ("public." + name,)).fetchone()[0] is not None


def preflight(conn) -> Dict[str, Any]:
    """Return fail-closed check results; any error makes safe_to_migrate false."""
    checks: Dict[str, Dict[str, Any]] = {}
    try:
        current = _current_version(conn)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "checks": {}, "blockers": {},
                "safe_to_migrate": False,
                "error": "无法读取 schema_migrations：%s: %s" % (
                    type(exc).__name__, str(exc)[:200]),
                "note": "Read-only. Migration execution remains separately authorized."}

    for name, required, tables, sql in _CHECKS:
        try:
            missing = [t for t in tables if not _has_table(conn, t)] if tables else []
            if missing:
                # Version-declared NOT_APPLICABLE: the prerequisite migration has
                # not been applied yet. If it *has* been applied, this is ERROR.
                if _version_key(current) < _version_key(required):
                    checks[name] = {"status": NOT_APPLICABLE, "count": None,
                                    "reason": "prerequisite %s not applied; table(s) %s absent"
                                              % (required, ", ".join(missing))}
                    continue
                checks[name] = {"status": ERROR, "count": None,
                                "reason": "required table(s) missing after migration %s: %s"
                                          % (required, ", ".join(missing))}
                continue
            row = conn.execute(sql).fetchone()
            if row is None or len(row) == 0:
                checks[name] = {"status": ERROR, "count": None,
                                "reason": "query returned no row"}
                continue
            value = row[0]
            if isinstance(value, bool) or not isinstance(value, int):
                checks[name] = {"status": ERROR, "count": None,
                                "reason": "unexpected result type: %s" % type(value).__name__}
                continue
            checks[name] = {"status": BLOCKED if value > 0 else PASS,
                            "count": int(value), "reason": None}
        except Exception as exc:  # noqa: BLE001
            checks[name] = {"status": ERROR, "count": None,
                            "reason": "%s: %s" % (type(exc).__name__, str(exc)[:300])}

    blockers = {k: v for k, v in checks.items() if v["status"] == BLOCKED}
    errors = {k: v for k, v in checks.items() if v["status"] == ERROR}
    if errors:
        status = "error"
    elif blockers:
        status = "blocked"
    else:
        status = "ok"
    safe = status == "ok" and len(checks) == len(_CHECKS) and all(
        v["status"] in (PASS, NOT_APPLICABLE) for v in checks.values())
    return {"status": status, "checks": checks, "blockers": blockers,
            "errors": errors, "current_version": current,
            "safe_to_migrate": bool(safe),
            "note": "Read-only. Migration execution remains separately authorized."}
