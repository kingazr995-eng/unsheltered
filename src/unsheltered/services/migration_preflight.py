"""Read-only preflight for 027/028/029 on a legacy database.

Never mutates. Reports counts and representative IDs so an operator can repair
legacy rows before an authorized migration.
"""
from __future__ import annotations

from typing import Any, Dict


def preflight(conn) -> Dict[str, Any]:
    checks = {}
    def count(name, sql):
        try:
            checks[name] = int(conn.execute(sql).fetchone()[0])
        except Exception as exc:  # noqa: BLE001
            checks[name] = {"error": type(exc).__name__}
    count("reviewed_without_evidence", """
        SELECT count(*) FROM knowledge_units u WHERE u.review_state IN ('reviewed','approved')
        AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e
                        WHERE e.knowledge_unit_id=u.id AND e.quote IS NOT NULL
                          AND btrim(e.quote)<>'')""")
    count("verified_fact_without_verified_span", """
        SELECT count(*) FROM knowledge_units u WHERE u.kind='fact' AND u.evidence_status='verified'
        AND u.review_state IN ('reviewed','approved')
        AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e
                        JOIN evidence_spans s ON s.evidence_id=e.id
                        WHERE e.knowledge_unit_id=u.id AND s.validation_status='verified')""")
    count("rejected_evidence_supporting_finding", """
        SELECT count(*) FROM finding_evidence fe
        WHERE fe.relation='supports' AND EXISTS (
          SELECT 1 FROM v_evidence_latest_review r
          WHERE r.evidence_id=fe.evidence_id AND r.decision='rejected')""")
    count("duplicate_finding_successors", """
        SELECT count(*) FROM (SELECT supersedes_finding_id FROM research_findings
          WHERE supersedes_finding_id IS NOT NULL GROUP BY 1 HAVING count(*)>1) x""")
    count("evidence_cross_source", """
        SELECT count(*) FROM knowledge_evidence e
        JOIN knowledge_units u ON u.id=e.knowledge_unit_id
        JOIN chunks c ON c.id=e.chunk_id JOIN documents d ON d.id=c.document_id
        WHERE u.source_id <> d.source_id""")
    count("document_sourcefile_mismatch", """
        SELECT count(*) FROM documents d JOIN source_files f ON f.id=d.source_file_id
        WHERE f.source_id <> d.source_id""")
    count("verified_span_bad_offset", """
        SELECT count(*) FROM evidence_spans s JOIN knowledge_evidence e ON e.id=s.evidence_id
        JOIN chunks c ON c.id=e.chunk_id
        WHERE s.validation_status='verified' AND s.char_start IS NOT NULL
          AND substring(c.body FROM s.char_start+1 FOR s.char_end-s.char_start) <> e.quote""")
    count("verified_span_bad_hash", """
        SELECT count(*) FROM evidence_spans s JOIN knowledge_evidence e ON e.id=s.evidence_id
        WHERE s.validation_status='verified'
          AND s.quote_sha256 <> encode(sha256(convert_to(e.quote,'UTF8')), 'hex')""")
    blockers = {k: v for k, v in checks.items() if isinstance(v, int) and v > 0}
    return {"status": "ok" if not blockers else "blocked",
            "checks": checks, "blockers": blockers,
            "safe_to_migrate": not blockers,
            "note": "Read-only. Migration execution remains separately authorized."}
