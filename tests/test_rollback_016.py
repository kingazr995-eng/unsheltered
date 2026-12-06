"""016 手工回滚脚本的验证（按最终指令：不得参与正常迁移序列）。

验收点：
1. 001—015 正常执行；
2. 普通 migrate 不扫描/执行/登记 016；
3. 普通 migrate 能继续执行 017；
4. 手工调用回滚脚本能正确回滚 015；
5. 有业务数据时回滚中止；
6. 回滚后结构与 015 之前的基线一致；
7. 不存在 016 被登记为已执行；
8. 回滚操作本身记录到 audit_log。
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import shutil
import tempfile

import pytest

from unsheltered import migrations

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATIONS = migrations.MIGRATIONS_DIR
ROLLBACK = os.path.join(ROOT, "maintenance", "rollback", "016_rollback_015.sql")


def _structure(conn):
    return {
        "tables": conn.execute("""SELECT count(*) FROM information_schema.tables
            WHERE table_schema='public' AND table_type='BASE TABLE'""").fetchone()[0],
        "indexes": conn.execute("SELECT count(*) FROM pg_indexes WHERE schemaname='public'").fetchone()[0],
        "triggers": conn.execute("""SELECT count(*) FROM pg_trigger t
            JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND NOT t.tgisinternal""").fetchone()[0],
    }


def _rollback_body():
    with open(ROLLBACK, encoding="utf-8") as fh:
        lines = [ln for ln in fh.read().splitlines() if not ln.lstrip().startswith("--")]
    return "\n".join(lines).strip()


def _make_db(pg_env, name):
    from dbtest import open_guarded

    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute('DROP DATABASE IF EXISTS "%s"' % name)
    admin.execute('CREATE DATABASE "%s"' % name)
    admin.close()
    return dataclasses.replace(pg_env["settings"], pg_db=name)


def _drop_db(pg_env, name):
    from dbtest import open_guarded

    cleanup = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    try:
        cleanup.execute('DROP DATABASE IF EXISTS "%s"' % name)
    finally:
        cleanup.close()


def _copy_upto(target, upto):
    for name in sorted(os.listdir(MIGRATIONS)):
        if name.endswith(".sql") and name <= upto:
            shutil.copy(os.path.join(MIGRATIONS, name), target)


# ---------------------------------------------------------------- 1/2/3/7

def test_rollback_script_is_not_in_migration_scan_path():
    migration_files = sorted(f for f in os.listdir(MIGRATIONS) if f.endswith(".sql"))
    assert "016_rollback_015.sql" not in migration_files
    assert not any(f.startswith("016") for f in migration_files), \
        "016 不得出现在迁移目录，否则会被扫描/执行/登记"
    assert os.path.exists(ROLLBACK), "回滚脚本不存在：%s" % ROLLBACK


def test_normal_migrate_skips_rollback_and_applies_017(pg_env):
    from dbtest import open_guarded

    settings = _make_db(pg_env, "normal_test")
    try:
        applied = migrations.apply_all(settings, verbose=False)
        assert "016_rollback_015.sql" not in applied
        # 020/023 之后：023 先于 020；024/025 是审核状态扩展；026 是 Evidence DB 闭环
        assert applied[-17:] == [
            "024_review_needs_evidence_enum.sql",
            "025_knowledge_review_guard_needs_evidence.sql",
            "026_evidence_management.sql",
            "027_evidence_integrity.sql",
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
            "040_imported_review_state.sql",
        ]
        assert "023_task_model.sql" in applied
        assert applied.index("023_task_model.sql") < applied.index("020_source_structure.sql")
        assert "015_research_pipeline.sql" in applied

        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            # 7) 不存在 016 被登记
            registered = [r[0] for r in conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version").fetchall()]
            assert not any(v.startswith("016") for v in registered), registered
            assert len(registered) == len(applied)
            # 015 结构仍在
            assert conn.execute("SELECT to_regclass('public.documents')").fetchone()[0] is not None
            # 017 的守卫也已生效
            assert conn.execute("""SELECT count(*) FROM pg_trigger
                                   WHERE tgname LIKE '%no_truncate'""").fetchone()[0] == 28
        finally:
            conn.close()
    finally:
        _drop_db(pg_env, "normal_test")


# ---------------------------------------------------------------- 4/5/6/8

def test_manual_rollback_restores_pre_015_baseline(pg_env):
    from dbtest import open_guarded

    settings = _make_db(pg_env, "manual_test")
    tmpdir = tempfile.mkdtemp(prefix="mig-manual-")
    try:
        _copy_upto(tmpdir, "015_research_pipeline.sql")
        applied = migrations.apply_all(settings, directory=tmpdir, verbose=False)
        assert applied[-1] == "015_research_pipeline.sql" and len(applied) == 15

        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            assert _structure(conn)["tables"] == 36
            before_rows = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]

            # 4) 手工执行回滚脚本
            conn.execute(_rollback_body())

            # 6) 结构与 014 基线一致
            assert _structure(conn) == {"tables": 31, "indexes": 87, "triggers": 37}
            for table in ("documents", "chunks", "extraction_runs",
                          "extraction_run_calls", "knowledge_evidence"):
                assert conn.execute("SELECT to_regclass('public.%s')" % table).fetchone()[0] is None
            assert conn.execute("""SELECT count(*) FROM information_schema.columns
                                   WHERE table_name='sources' AND column_name='status'""").fetchone()[0] == 0

            # 7) 迁移历史未被删改：仍是 15 条，且没有 016
            rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
            assert len(rows) == 15
            assert not any(v[0].startswith("016") for v in rows)

            # 8) 回滚动作本身被记录
            after = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
            assert after == before_rows + 1
            action = conn.execute(
                "SELECT action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0]
            assert action == "rollback_015"
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _drop_db(pg_env, "manual_test")


def test_rollback_aborts_when_business_data_exists(pg_env):
    import psycopg

    from dbtest import open_guarded

    settings = _make_db(pg_env, "abort_test")
    tmpdir = tempfile.mkdtemp(prefix="mig-abort-")
    try:
        _copy_upto(tmpdir, "015_research_pipeline.sql")
        migrations.apply_all(settings, directory=tmpdir, verbose=False)

        conn = open_guarded(settings, pg_env["pgdata"], autocommit=True)
        try:
            sid = conn.execute("""INSERT INTO sources (kind,title,year,page_count)
                                  VALUES ('book','回滚前置校验',2000,10) RETURNING id""").fetchone()[0]
            conn.execute("""INSERT INTO documents (source_id,version,kind,parser,page_count,status)
                            VALUES (%s,1,'pdf','docling',10,'parsed')""", (sid,))

            with pytest.raises(psycopg.Error) as exc:
                conn.execute(_rollback_body())
            assert "禁止回滚" in str(exc.value)
            # 结构未被破坏
            assert conn.execute("SELECT to_regclass('public.documents')").fetchone()[0] is not None
        finally:
            conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _drop_db(pg_env, "abort_test")


def test_015_file_checksum_unchanged(pg_env):
    """回滚脚本不得修改 015（历史迁移）。"""
    with open(os.path.join(MIGRATIONS, "015_research_pipeline.sql"), "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    assert digest == "e98b0790a649ade4fb5cff9664445f41af8297b67f95e9a2d77cff6c9defd2db"
