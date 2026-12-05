"""Actual input/output tests for first tool batch."""
from __future__ import annotations

import hashlib
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF = os.path.join(ROOT, "tests", "fixtures", "p1", "P1.pdf")


def _seed_source_file(conn, path=PDF):
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
                          VALUES ('report','Tool OCR source',2025,'zh','public') RETURNING id""").fetchone()[0]
    sha = hashlib.sha256(open(path, "rb").read()).hexdigest()
    sfid = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                           VALUES (%s,%s,%s,'application/pdf',%s) RETURNING id""",
                        (sid, sha, os.path.getsize(path), path)).fetchone()[0]
    return sid, sfid


def test_ocr_pdf_and_persist_document(conn):
    from unsheltered.services.ocr import ocr_pdf, persist_ocr_document
    result = ocr_pdf(PDF, dpi=150, max_pages=1)
    assert result["engine"] == "macos-vision"
    assert result["page_count"] == 1
    assert result["pages"][0]["text"].strip()
    assert result["has_text"] is True
    sid, sfid = _seed_source_file(conn)
    out = persist_ocr_document(conn, str(sfid), actor="test", dpi=150, max_pages=1)
    assert out["document_id"] and out["page_count"] == 1
    chunk = conn.execute("SELECT body,page_start,locator FROM chunks WHERE document_id=%s",
                         (out["document_id"],)).fetchone()
    assert chunk[1] == 1 and chunk[2] == "p.1"
    assert chunk[0].strip()


def test_tibetan_normalize_segment_search():
    from unsheltered.services.tibetan import normalize, segment, tokens, search
    raw = "བོད་ཡིག་ནི་ཤིན་ཏུ་གལ་ཆེན་པོ་ཡིན།"
    assert normalize(raw) == raw
    seg = segment(raw)
    assert seg and "".join(seg) == raw
    assert any("བོད" in x for x in seg)
    assert tokens(raw)
    assert search([raw, "中文"], "བོད་ཡིག")
    assert "བོད་ཡིག" in raw


def test_argument_graph_export_cycle_and_orphan(tmp_path):
    from unsheltered.services.argument_graph import build_graph, to_mermaid, to_dot
    project = {"arguments": [
        {"id": "A-1", "claim": "root", "parent_id": None, "relation": "inference"},
        {"id": "A-2", "claim": "support", "parent_id": "A-1", "relation": "supports"},
        {"id": "A-3", "claim": "refute", "parent_id": "A-1", "relation": "refutes"},
        {"id": "A-4", "claim": "orphan", "parent_id": "A-MISSING", "relation": "supports"},
    ]}
    g = build_graph(project)
    assert len(g["nodes"]) == 4 and len(g["edges"]) == 3
    assert g["orphan_edges"]
    assert "flowchart TD" in to_mermaid(g)
    assert "digraph arguments" in to_dot(g)
    assert "refutes" in to_mermaid(g)


def test_ast_diagnostics_cycles_and_layers(tmp_path):
    from unsheltered.services.diagnostics import build_import_graph, human_report, health_report
    root = tmp_path / "pkg"; root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "a.py").write_text("from pkg import b\n")
    (root / "b.py").write_text("from pkg import a\n")
    (root / "web.py").write_text("from pkg import services\n")
    (root / "services.py").write_text("from pkg import web\n")
    g = build_import_graph(str(root))
    assert g["module_count"] >= 3
    assert g["cycles"] or g["layer_violations"]
    report = health_report(root=str(root))
    assert "architecture" in report
    assert "UNSHELTERED" in human_report(report)


def test_local_auth_roles_and_project_acl(tmp_path):
    from unsheltered.services import auth
    path = str(tmp_path / "users.json")
    auth.create_user("admin", "adminpass123", "admin", path=path)
    auth.create_user("alice", "alicepass123", "researcher", path=path)
    auth.create_user("viewer", "viewerpass123", "viewer", path=path)
    assert auth.authenticate("alice", "alicepass123", path=path)
    assert auth.authenticate("alice", "wrong", path=path) is None
    auth.grant_project("admin", "P1", "alice", "researcher", path=path)
    auth.grant_project("admin", "P1", "viewer", "viewer", path=path)
    assert auth.can("alice", "P1", "write", path=path) is True
    assert auth.can("viewer", "P1", "write", path=path) is False
    assert auth.can("viewer", "P1", "read", path=path) is True
    assert auth.can("alice", "P2", "read", path=path) is False
    assert auth.can("admin", "P2", "read", path=path) is True
    try:
        auth.create_user("bob", "bobpass123", "viewer", path=path)
        auth.grant_project("alice", "P1", "bob", "viewer", path=path)
        assert False
    except auth.AuthError:
        pass
