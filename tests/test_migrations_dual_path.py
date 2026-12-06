"""R3/R4 migration 双路径：空库全量 + 22→24 升级路径（临时库）。"""
from __future__ import annotations

import dataclasses
import os
import shutil
import uuid

import psycopg

from unsheltered import migrations
from unsheltered.migrations import MIGRATIONS_DIR


def _migration_names():
    with open(os.path.join(MIGRATIONS_DIR, "APPLY_ORDER"), encoding="utf-8") as fh:
        return [x.strip() for x in fh if x.strip() and not x.strip().startswith("#")]


def test_fresh_and_upgrade_paths(pg_env, tmp_path):
    from dbtest import open_guarded
    names = _migration_names()
    assert "027_evidence_integrity.sql" in names
    assert "028_findings_retrieval.sql" in names
    assert "029_r4_audit_hardening.sql" in names
    assert "030_vision_ocr_parser.sql" in names
    assert "031_project_sources.sql" in names
    assert "032_project_boundary_guards.sql" in names
    assert "033_conflicts.sql" in names
    assert "034_unified_reports.sql" in names
    assert "035_fix_finding_uuid_guard.sql" in names
    assert "036_chunk_embeddings.sql" in names
    assert "037_embedding_versions_projects.sql" in names
    assert "038_retrieval_candidates.sql" in names
    assert "039_embedding_jobs.sql" in names
    old_names = [n for n in names if n not in ("027_evidence_integrity.sql",
                                               "028_findings_retrieval.sql",
                                               "029_r4_audit_hardening.sql",
                                               "030_vision_ocr_parser.sql",
                                               "031_project_sources.sql",
                                               "032_project_boundary_guards.sql",
                                               "033_conflicts.sql",
                                               "034_unified_reports.sql",
                                               "035_fix_finding_uuid_guard.sql",
                                               "036_chunk_embeddings.sql",
                                               "037_embedding_versions_projects.sql",
                                               "038_retrieval_candidates.sql",
                                               "039_embedding_jobs.sql",
                                               "040_imported_review_state.sql")]
    old_dir = tmp_path / "migrations_old"
    old_dir.mkdir()
    for n in old_names:
        shutil.copy(os.path.join(MIGRATIONS_DIR, n), old_dir / n)
    (old_dir / "APPLY_ORDER").write_text("\n".join(old_names) + "\n", encoding="utf-8")

    db = "dual_path_" + uuid.uuid4().hex[:8]
    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute('CREATE DATABASE "%s"' % db)
    admin.close()
    settings = dataclasses.replace(pg_env["settings"], pg_db=db)
    try:
        base = migrations.apply_all(settings, directory=str(old_dir), verbose=False)
        assert len(base) == 22
        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 22
            assert conn.execute("SELECT to_regclass('public.research_findings')").fetchone()[0] is None
        finally:
            conn.close()
        upgraded = migrations.apply_all(settings, verbose=False)
        assert upgraded == ["027_evidence_integrity.sql", "028_findings_retrieval.sql", "029_r4_audit_hardening.sql", "030_vision_ocr_parser.sql", "031_project_sources.sql", "032_project_boundary_guards.sql", "033_conflicts.sql", "034_unified_reports.sql", "035_fix_finding_uuid_guard.sql", "036_chunk_embeddings.sql", "037_embedding_versions_projects.sql", "038_retrieval_candidates.sql", "039_embedding_jobs.sql", "040_imported_review_state.sql"]
        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 36
            assert conn.execute("SELECT to_regclass('public.research_findings')").fetchone()[0] is not None
            assert conn.execute("SELECT to_regclass('public.chunks_body_fts_idx')").fetchone()[0] is not None
            assert conn.execute("SELECT to_regclass('public.v_evidence_current')").fetchone()[0] is not None
        finally:
            conn.close()
    finally:
        admin = psycopg.connect(dataclasses.replace(pg_env["settings"], pg_db="postgres").dsn,
                                autocommit=True)
        try:
            admin.execute('DROP DATABASE IF EXISTS "%s"' % db)
        finally:
            admin.close()
