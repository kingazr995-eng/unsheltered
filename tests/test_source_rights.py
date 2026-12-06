"""Source rights governance: unknown is not unrestricted."""
from __future__ import annotations

import pytest

from unsheltered.services.source_rights import get_rights, missing_rights, set_rights
from test_b2_knowledge_brief import _seed


def test_unknown_default_and_required_fields(conn):
    sid = _seed(conn)["sid"]
    before = get_rights(conn, str(sid))
    assert before["rights_status"] == "unknown"
    assert before["external_publish_allowed"] is False
    with pytest.raises(Exception):
        set_rights(conn, str(sid), rights_status="licensed", retrieved_at="2026-12-06")
    out = set_rights(conn, str(sid), rights_status="internal_research",
                     retrieved_at="2026-12-06", usage_scope="internal_research")
    assert out["rights_status"] == "internal_research"
    assert get_rights(conn, str(sid))["external_publish_allowed"] is False
    assert all(x["source_id"] != str(sid) for x in missing_rights(conn))


def test_unknown_never_becomes_public(conn):
    sid = _seed(conn)["sid"]
    assert get_rights(conn, str(sid))["external_publish_allowed"] is False


def test_external_ai_requires_explicit_permission(conn):
    from unsheltered.services.source_rights import (assert_external_ai_allowed,
                                                    external_ai_allowed)
    from test_b2_knowledge_brief import _seed
    sid = str(_seed(conn)["sid"])
    assert external_ai_allowed(conn, [sid]) is False
    with pytest.raises(Exception):
        assert_external_ai_allowed(conn, [sid])
    set_rights(conn, sid, rights_status="external_ai_processing_allowed",
               retrieved_at="2026-12-06", external_ai_processing_allowed=True)
    assert external_ai_allowed(conn, [sid]) is True
