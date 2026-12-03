"""回滚脚本（rollbacks/016_rollback_015.sql）的可执行性验证。

M2 复核意见：之前的"回滚方案"只是文档里的方案，仓库里没有工件。
本测试在**独立临时数据库**里真的执行那个工件，验证它能把 015 干净地撤掉，
并且能重新应用。

注意：测试跑在自建库（rollback_test）里，不触碰会话主测试库与持久库。
"""
from __future__ import annotations

import dataclasses
import os

import pytest

from unsheltered import migrations

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROLLBACK = os.path.join(ROOT, "rollbacks", "016_rollback_015.sql")


def split_statements(sql: str):
    """去掉 -- 注释行后按分号切分（本文件里没有含分号的字符串字面量）。"""
    lines = [ln for ln in sql.splitlines() if not ln.lstrip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def run_rollback(conn):
    with open(ROLLBACK, encoding="utf-8") as fh:
        for statement in split_statements(fh.read()):
            conn.execute(statement)


@pytest.fixture
def rollback_db(pg_env):
    """建一个专用库，跑完全部迁移，测试结束后删除。"""
    from dbtest import open_guarded

    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute("DROP DATABASE IF EXISTS rollback_test")
    admin.execute("CREATE DATABASE rollback_test")
    admin.close()

    other = dataclasses.replace(pg_env["settings"], pg_db="rollback_test")
    migrations.apply_all(other, verbose=False)

    conn = open_guarded(other, pg_env["pgdata"], autocommit=True)
    try:
        yield conn, other
    finally:
        conn.close()
        cleanup = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
        try:
            cleanup.execute("DROP DATABASE IF EXISTS rollback_test")
        finally:
            cleanup.close()


def test_rollback_artifact_exists_and_is_not_a_migration():
    assert os.path.exists(ROLLBACK), "回滚工件不存在：%s" % ROLLBACK
    migration_files = sorted(f for f in os.listdir(migrations.MIGRATIONS_DIR) if f.endswith(".sql"))
    assert "016_rollback_015.sql" not in migration_files
    assert not any(f.startswith("015_rollback") for f in migration_files), \
        "回滚脚本不能放在 migrations/，否则会被自动执行"
    assert migrations.MIGRATIONS_DIR.rstrip("/").endswith("migrations")


def test_rollback_restores_014_schema(rollback_db):
    conn, _ = rollback_db
    assert conn.execute("SELECT to_regclass('public.documents')").fetchone()[0] is not None

    run_rollback(conn)

    for table in ("documents", "chunks", "extraction_runs", "extraction_run_calls",
                  "knowledge_evidence"):
        assert conn.execute("SELECT to_regclass('public.%s')" % table).fetchone()[0] is None, \
            "%s 没有被回滚掉" % table
    assert conn.execute("""SELECT count(*) FROM information_schema.views
                           WHERE table_name='v_affected_knowledge_by_source_status'""").fetchone()[0] == 0
    assert conn.execute("""SELECT count(*) FROM information_schema.columns
                           WHERE table_name='sources' AND column_name='status'""").fetchone()[0] == 0
    # 两个新函数必须被删掉（M2 指出的遗漏）
    assert conn.execute("""SELECT count(*) FROM pg_proc
                           WHERE proname IN ('guard_knowledge_review','extraction_run_finalize_only')""").fetchone()[0] == 0
    # 旧触发器恢复，新触发器消失
    assert conn.execute("""SELECT count(*) FROM pg_trigger WHERE tgname='knowledge_units_ai_approval_guard'""").fetchone()[0] == 1
    assert conn.execute("""SELECT count(*) FROM pg_trigger WHERE tgname='knowledge_units_review_guard'""").fetchone()[0] == 0
    # 迁移记录被删除（015 与 017 都要删，否则无法重应用）
    assert conn.execute("""SELECT count(*) FROM schema_migrations
                           WHERE version IN ('015_research_pipeline.sql',
                                             '017_research_pipeline_hardening.sql')""").fetchone()[0] == 0

    # 结构必须回到 014 的规模：31 表 / 87 索引 / 37 触发器
    counts = {
        "tables": conn.execute("""SELECT count(*) FROM information_schema.tables
            WHERE table_schema='public' AND table_type='BASE TABLE'""").fetchone()[0],
        "indexes": conn.execute("SELECT count(*) FROM pg_indexes WHERE schemaname='public'").fetchone()[0],
        "triggers": conn.execute("""SELECT count(*) FROM pg_trigger t
            JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND NOT t.tgisinternal""").fetchone()[0],
    }
    assert counts == {"tables": 31, "indexes": 87, "triggers": 37}, counts

    # checksum 链完整：剩余 14 个迁移与文件逐条一致
    import hashlib

    rows = conn.execute("SELECT version, checksum FROM schema_migrations ORDER BY version").fetchall()
    assert len(rows) == 14
    for version, checksum in rows:
        with open(os.path.join(migrations.MIGRATIONS_DIR, version), "rb") as fh:
            assert hashlib.sha256(fh.read()).hexdigest() == checksum, version


def test_rollback_reintroduces_old_guard_bug(rollback_db):
    """文档里警告的行为：回滚后人工无法审核 AI 卡片。这是回滚的代价，必须被验证。"""
    import psycopg

    conn, _ = rollback_db
    run_rollback(conn)

    sid = conn.execute("""INSERT INTO sources (kind,title,year,page_count)
                          VALUES ('book','回滚验证书',2000,10) RETURNING id""").fetchone()[0]
    uid = conn.execute("""INSERT INTO knowledge_units
        (kind,statement,source_id,locator,source_quality,freshness,evidence_status,
         provenance,review_state)
        VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source','ai','ai_extracted')
        RETURNING id""", (sid,)).fetchone()[0]

    with pytest.raises(psycopg.Error) as exc:
        conn.execute("""UPDATE knowledge_units SET review_state='approved',
                        reviewed_by='human', reviewed_at=now() WHERE id=%s""", (uid,))
    assert "AI 生成的知识" in str(exc.value)


def test_migration_can_be_reapplied_after_rollback(rollback_db):
    """回滚删除迁移记录后，015 必须能被重新应用（可逆性）。"""
    conn, other = rollback_db
    run_rollback(conn)
    applied = migrations.apply_all(other, verbose=False)
    assert applied == ["015_research_pipeline.sql", "017_research_pipeline_hardening.sql"]
    assert conn.execute("SELECT to_regclass('public.documents')").fetchone()[0] is not None
