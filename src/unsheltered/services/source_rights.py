"""Source rights governance stored in sources.metadata.rights (no new schema).

Unknown rights are the default and never imply unrestricted use.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

STATUSES = ("unknown", "internal_research", "public_domain", "open_license",
            "licensed", "restricted", "processing_allowed",
            "external_ai_processing_allowed", "publication_allowed")
_REQUIRED = ("rights_status", "usage_scope", "citation_required",
             "external_publish_allowed", "retrieved_at")


class RightsError(RuntimeError):
    pass


def set_rights(conn, source_id: str, *, rights_status: str,
               usage_scope: str = "internal_research",
               citation_required: bool = True,
               external_publish_allowed: bool = False,
               external_ai_processing_allowed: bool = False,
               basis: str = "", retrieved_at: str = "",
               notes: str = "", actor: str = "web") -> Dict[str, Any]:
    if rights_status not in STATUSES:
        raise RightsError("非法 rights_status：%s" % rights_status)
    if not retrieved_at:
        raise RightsError("retrieved_at 不能为空")
    if rights_status in ("licensed", "open_license") and not basis.strip():
        raise RightsError("licensed/open 必须提供授权依据")
    row = conn.execute("SELECT metadata FROM sources WHERE id=%s", (source_id,)).fetchone()
    if not row:
        raise RightsError("Source 不存在")
    metadata = dict(row[0] or {})
    value = {"rights_status": rights_status, "usage_scope": usage_scope,
             "citation_required": bool(citation_required),
             "external_publish_allowed": bool(external_publish_allowed),
             "external_ai_processing_allowed": bool(external_ai_processing_allowed),
             "basis": basis.strip(), "retrieved_at": retrieved_at,
             "notes": notes.strip(), "recorded_by": actor}
    metadata["rights"] = value
    with conn.transaction():
        conn.execute("UPDATE sources SET metadata=%s::jsonb, updated_at=now() WHERE id=%s",
                     (json.dumps(metadata, ensure_ascii=False), source_id))
    return value


def get_rights(conn, source_id: str) -> Dict[str, Any]:
    row = conn.execute("SELECT metadata FROM sources WHERE id=%s", (source_id,)).fetchone()
    if not row:
        raise RightsError("Source 不存在")
    value = (row[0] or {}).get("rights")
    if not value:
        return {"rights_status": "unknown", "usage_scope": "unknown",
                "citation_required": True, "external_publish_allowed": False,
                "basis": "", "retrieved_at": "", "notes": "", "recorded_by": None}
    return value


def external_ai_allowed(conn, source_ids) -> bool:
    """True only for an explicit external-AI processing permission."""
    ids = [str(x) for x in (source_ids or [])]
    if not ids:
        return False
    rows = conn.execute("SELECT metadata FROM sources WHERE id = ANY(%s)", (ids,)).fetchall()
    if len(rows) != len(set(ids)):
        return False
    for (meta,) in rows:
        rights = (meta or {}).get("rights") or {}
        if rights.get("rights_status") not in (
                "processing_allowed", "external_ai_processing_allowed", "publication_allowed"):
            return False
        if rights.get("external_ai_processing_allowed") is not True:
            return False
    return True


def assert_external_ai_allowed(conn, source_ids) -> None:
    if not external_ai_allowed(conn, source_ids):
        raise RightsError("Source rights do not explicitly permit external AI processing")


def missing_rights(conn) -> List[Dict[str, Any]]:
    rows = conn.execute("""SELECT id,title,metadata FROM sources
                           WHERE deleted_at IS NULL ORDER BY title""").fetchall()
    out = []
    for sid, title, meta in rows:
        rights = (meta or {}).get("rights")
        if not rights or rights.get("rights_status") in (None, "unknown"):
            out.append({"source_id": str(sid), "title": title,
                        "rights_status": (rights or {}).get("rights_status", "unknown")})
    return out
