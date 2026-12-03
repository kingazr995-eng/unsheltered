"""迁移 015 的结构与触发器测试（Phase B 实施验证）。

对应审批的"必须验证的关键事项"：
- 五张新表 / 外键 / 唯一 / CHECK / 索引 / 视图
- 审核守卫：合法人工审核通过、AI 不能造已审、非法转换拒绝、签名保护
- chunks 不可变、不可删
- extraction_runs ↔ model_calls 1:N（含反向唯一）
- 来源失效可查询且不级联
- 迁移原子性（中途失败不留半成品）
- 历史迁移 checksum 一致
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
MIGRATIONS = os.path.join(ROOT, "migrations")


# ---------------------------------------------------------------- 工具

def fails(conn, sql, params, fragment):
    import psycopg

    with pytest.raises(psycopg.Error) as exc:
        with conn.transaction():
            conn.execute(sql, params)
    message = str(exc.value)
    assert fragment in message, "错误信息里没有「%s」，实际：%s" % (fragment, message[:300])
    return message


def ok(conn, sql, params=()):
    return conn.execute(sql, params)


def make_source(conn, title="测试书", status="active"):
    return ok(conn, """INSERT INTO sources (kind, title, year, page_count, status)
                       VALUES ('book', %s, 2000, 300, %s) RETURNING id""",
              (title, status)).fetchone()[0]


def make_document(conn, source_id, version=1, is_current=True, status="parsed"):
    return ok(conn, """INSERT INTO documents
        (source_id, version, is_current, kind, parser, page_count, status)
        VALUES (%s, %s, %s, 'pdf', 'docling', 300, %s) RETURNING id""",
        (source_id, version, is_current, status)).fetchone()[0]


def make_chunk(conn, document_id, ordinal=0, kind="paragraph", page=10, parent=None):
    return ok(conn, """INSERT INTO chunks
        (document_id, ordinal, parent_chunk_id, kind, heading, body,
         char_start, char_end, page_start, locator)
        VALUES (%s, %s, %s, %s, %s, '正文内容', 0, 4, %s, %s) RETURNING id""",
        (document_id, ordinal, parent, kind, "第一章", page, "p.%d" % page)).fetchone()[0]


def make_call(conn, request_id=None):
    import uuid as _uuid

    rid = request_id or str(_uuid.uuid4())
    ok(conn, """INSERT INTO model_calls (request_id, provider, model, status, actor)
                VALUES (%s, 'deepseek', 'deepseek-flash', 'in_flight', 'test')""", (rid,))
    return rid


def make_run(conn, document_id, status="running"):
    return ok(conn, """INSERT INTO extraction_runs (document_id, status, created_by)
                       VALUES (%s, %s, 'test') RETURNING id""",
              (document_id, status)).fetchone()[0]


def make_unit(conn, source_id, provenance="ai", review_state="ai_extracted", **extra):
    cols = {"kind": "fact", "statement": "一条测试断言", "source_id": source_id,
            "locator": "p.10", "source_quality": "academic_book", "freshness": "long_term",
            "evidence_status": "single_source", "provenance": provenance,
            "review_state": review_state}
    cols.update(extra)
    keys = list(cols)
    return ok(conn, "INSERT INTO knowledge_units (%s) VALUES (%s) RETURNING id" % (
        ", ".join(keys), ", ".join(["%s"] * len(keys))), [cols[k] for k in keys]).fetchone()[0]


# ---------------------------------------------------------------- 结构

def test_five_tables_and_view_exist(conn):
    rows = conn.execute("""SELECT table_name FROM information_schema.tables
        WHERE table_schema='public' AND table_name IN
        ('documents','chunks','extraction_runs','extraction_run_calls','knowledge_evidence')""").fetchall()
    assert len(rows) == 5
    assert conn.execute("""SELECT count(*) FROM information_schema.views
        WHERE table_schema='public' AND table_name='v_affected_knowledge_by_source_status'""").fetchone()[0] == 1


def test_sources_has_status_column(conn):
    assert conn.execute("""SELECT count(*) FROM information_schema.columns
        WHERE table_name='sources' AND column_name='status'""").fetchone()[0] == 1
    fails(conn, "INSERT INTO sources (kind,title,year,page_count,status) "
                "VALUES ('book','x',2000,10,'deleted')", (), "status")


def test_documents_one_current_per_source(conn):
    sid = make_source(conn)
    make_document(conn, sid, version=1, is_current=True)
    fails(conn, """INSERT INTO documents (source_id, version, is_current, kind, parser, page_count, status)
                   VALUES (%s, 2, true, 'pdf', 'docling', 300, 'parsed')""",
          (sid,), "documents_one_current_idx")


def test_documents_version_unique_and_requires_pages(conn):
    sid = make_source(conn)
    make_document(conn, sid, version=1, is_current=False)
    fails(conn, """INSERT INTO documents (source_id, version, is_current, kind, parser, page_count, status)
                   VALUES (%s, 1, true, 'pdf', 'docling', 300, 'parsed')""",
          (sid,), "documents_version_unique")
    fails(conn, """INSERT INTO documents (source_id, version, kind, parser, status)
                   VALUES (%s, 2, 'pdf', 'docling', 'parsed')""",
          (sid,), "documents_parsed_needs_pages")
    fails(conn, """INSERT INTO documents (source_id, version, kind, parser, status)
                   VALUES (%s, 3, 'pdf', 'docling', 'failed')""",
          (sid,), "documents_failed_needs_error")


def test_chunk_constraints(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    cid = make_chunk(conn, did, ordinal=0)

    fails(conn, """INSERT INTO chunks (document_id, ordinal, kind, body, page_start, locator)
                   VALUES (%s, 0, 'chapter', 'x', 10, 'p.10')""", (did,), "chunks_ordinal_unique")
    fails(conn, """INSERT INTO chunks (document_id, ordinal, kind, body, page_start, locator)
                   VALUES (%s, 1, 'chapter', 'x', 10, 'page 12')""", (did,), "locator")
    fails(conn, """INSERT INTO chunks (document_id, ordinal, kind, body, page_start, page_end, locator)
                   VALUES (%s, 2, 'chapter', 'x', 20, 10, 'p.20')""", (did,), "chunks_check")
    fails(conn, """INSERT INTO chunks (document_id, ordinal, kind, body, page_start, locator)
                   VALUES (%s, 3, 'paragraph', 'x', 10, 'p.10')""", (did,), "chunks_paragraph_needs_offset")


def test_chunk_parent_self_reference(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    parent = make_chunk(conn, did, ordinal=0, kind="chapter")
    child = make_chunk(conn, did, ordinal=1, kind="section", parent=parent)
    assert ok(conn, "SELECT parent_chunk_id FROM chunks WHERE id=%s", (child,)).fetchone()[0] == parent


def test_run_state_coupling(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    fails(conn, """INSERT INTO extraction_runs (document_id, status, finished_at, created_by)
                   VALUES (%s, 'running', now(), 't')""", (did,), "runs_terminal_iff_finished")
    fails(conn, """INSERT INTO extraction_runs (document_id, status, error_class, finished_at, created_by)
                   VALUES (%s, 'failed', NULL, now(), 't')""", (did,), "runs_failed_needs_class")
    fails(conn, """INSERT INTO extraction_runs (document_id, status, candidates_emitted,
                   candidates_kept, finished_at, created_by)
                   VALUES (%s, 'partial', 1, 2, now(), 't')""", (did,), "runs_kept_le_emitted")


def test_run_finalize_once(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    rid = make_run(conn, did)
    ok(conn, """UPDATE extraction_runs SET status='succeeded', candidates_emitted=3,
                candidates_kept=2, calls_total=1, calls_succeeded=1, finished_at=now()
                WHERE id=%s""", (rid,))
    fails(conn, "UPDATE extraction_runs SET candidates_kept=1 WHERE id=%s", (rid,), "已是终态")
    fails(conn, """UPDATE extraction_runs SET status='running', finished_at=NULL WHERE id=%s""",
          (rid,), "已是终态")


def test_running_run_cannot_update_counters_incrementally(conn):
    """L1：计数只在收尾时一次性写入；运行中更新必须给出正确的拒绝原因。"""
    sid = make_source(conn)
    did = make_document(conn, sid)
    rid = make_run(conn, did)
    message = fails(conn, "UPDATE extraction_runs SET candidates_emitted=1 WHERE id=%s",
                    (rid,), "增量更新计数")
    assert "终态" not in message, "运行中更新被误报成终态回退：%s" % message
    assert "设计取舍" in message
    # 收尾时一次性写入是允许的
    ok(conn, """UPDATE extraction_runs SET status='succeeded', candidates_emitted=3,
                candidates_kept=2, calls_total=1, calls_succeeded=1, finished_at=now()
                WHERE id=%s""", (rid,))


def test_run_linked_to_many_calls(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    rid = make_run(conn, did)
    call1, call2 = make_call(conn), make_call(conn)
    ok(conn, """INSERT INTO extraction_run_calls
                (extraction_run_id, model_call_request_id, call_order, status, result_unit_count)
                VALUES (%s, %s, 1, 'succeeded', 3)""", (rid, call1))
    ok(conn, """INSERT INTO extraction_run_calls
                (extraction_run_id, model_call_request_id, call_order, status, error_class)
                VALUES (%s, %s, 2, 'failed', 'TRANSIENT')""", (rid, call2))
    assert conn.execute("SELECT count(*) FROM extraction_run_calls WHERE extraction_run_id=%s",
                        (rid,)).fetchone()[0] == 2


def test_one_call_cannot_belong_to_two_runs(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    r1, r2 = make_run(conn, did), make_run(conn, did)
    call = make_call(conn)
    ok(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                call_order, status) VALUES (%s, %s, 1, 'succeeded')""", (r1, call))
    fails(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                   call_order, status) VALUES (%s, %s, 1, 'succeeded')""",
          (r2, call), "run_calls_call_unique")


def test_run_call_order_unique_and_error_needed(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    rid = make_run(conn, did)
    ok(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                call_order, status) VALUES (%s, %s, 1, 'succeeded')""", (rid, make_call(conn)))
    fails(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                   call_order, status) VALUES (%s, %s, 1, 'succeeded')""",
          (rid, make_call(conn)), "run_calls_order_unique")
    fails(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                   call_order, status) VALUES (%s, %s, 2, 'failed')""",
          (rid, make_call(conn)), "run_calls_error_needed")


def test_evidence_unique_and_quote_limit(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    cid = make_chunk(conn, did)
    uid = make_unit(conn, sid)
    ok(conn, """INSERT INTO knowledge_evidence (knowledge_unit_id, chunk_id, stance, locator, quote)
                VALUES (%s, %s, 'supports', 'p.10', '引用')""", (uid, cid))
    fails(conn, """INSERT INTO knowledge_evidence (knowledge_unit_id, chunk_id, stance, locator)
                   VALUES (%s, %s, 'supports', 'p.10')""", (uid, cid), "evidence_unique")
    fails(conn, """INSERT INTO knowledge_evidence (knowledge_unit_id, chunk_id, stance, locator, quote)
                   VALUES (%s, %s, 'refutes', 'p.10', %s)""",
          (uid, cid, "字" * 201), "quote")


def test_evidence_locator_syntax(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    cid = make_chunk(conn, did)
    uid = make_unit(conn, sid)
    fails(conn, """INSERT INTO knowledge_evidence (knowledge_unit_id, chunk_id, stance, locator)
                   VALUES (%s, %s, 'supports', 'page 10')""", (uid, cid), "locator")


# ---------------------------------------------------------------- 审核守卫

def test_ai_can_be_created_as_ai_extracted(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    assert ok(conn, "SELECT review_state FROM knowledge_units WHERE id=%s",
              (uid,)).fetchone()[0] == "ai_extracted"


def test_ai_cannot_be_created_approved(conn):
    sid = make_source(conn)
    fails(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                   source_quality, freshness, evidence_status, provenance, review_state,
                   reviewed_by, reviewed_at)
                   VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                   'ai','approved','someone',now())""", (sid,), "AI 生成的知识")


def test_ai_cannot_be_born_as_draft(conn):
    """M1：AI 卡不能以 draft 出生，否则可绕开 ai_extracted 走 draft→reviewed→approved。"""
    sid = make_source(conn)
    fails(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                   source_quality, freshness, evidence_status, provenance, review_state)
                   VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                   'ai','draft')""", (sid,), "必须以 ai_extracted 状态创建")


def test_ai_cannot_be_born_as_rejected(conn):
    sid = make_source(conn)
    fails(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                   source_quality, freshness, evidence_status, provenance, review_state)
                   VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                   'ai','rejected')""", (sid,), "必须以 ai_extracted 状态创建")


def test_human_and_imported_may_be_born_as_draft(conn):
    """约束只针对 provenance='ai'，不能误伤人工起草与导入。"""
    sid = make_source(conn)
    for prov in ("human", "imported"):
        ok(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                   source_quality, freshness, evidence_status, provenance, review_state)
                   VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                   %s,'draft')""", (sid, prov))


def test_human_can_approve_ai_candidate(conn):
    """这是本次修正的核心：旧触发器会拦住这一步。"""
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='human-reviewer', reviewed_at=now() WHERE id=%s""", (uid,))
    ok(conn, """UPDATE knowledge_units SET review_state='approved',
                reviewed_by='human-reviewer', reviewed_at=now() WHERE id=%s""", (uid,))
    assert ok(conn, "SELECT review_state FROM knowledge_units WHERE id=%s",
              (uid,)).fetchone()[0] == "approved"


def test_draft_to_approved_directly_is_rejected(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid, provenance="human", review_state="draft")
    fails(conn, """UPDATE knowledge_units SET review_state='approved',
                   reviewed_by='h', reviewed_at=now() WHERE id=%s""",
          (uid,), "非法的审核状态转换")


def test_ai_extracted_to_approved_directly_is_rejected(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    fails(conn, """UPDATE knowledge_units SET review_state='approved',
                   reviewed_by='h', reviewed_at=now() WHERE id=%s""",
          (uid,), "非法的审核状态转换")


def test_entering_reviewed_without_signature_is_rejected(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    fails(conn, "UPDATE knowledge_units SET review_state='reviewed' WHERE id=%s",
          (uid,), "人工签名")


def test_signature_cannot_be_cleared(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='h', reviewed_at=now() WHERE id=%s""", (uid,))
    fails(conn, """UPDATE knowledge_units SET reviewed_by=NULL, reviewed_at=NULL WHERE id=%s""",
          (uid,), "签名不允许被清除")


def test_approved_signature_cannot_be_rewritten_in_place(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='h1', reviewed_at=now() WHERE id=%s""", (uid,))
    ok(conn, """UPDATE knowledge_units SET review_state='approved',
                reviewed_by='h1', reviewed_at=now() WHERE id=%s""", (uid,))
    fails(conn, """UPDATE knowledge_units SET reviewed_by='h2' WHERE id=%s""",
          (uid,), "不可直接改写")


def test_re_review_requires_back_to_reviewed(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='h1', reviewed_at=now() WHERE id=%s""", (uid,))
    ok(conn, """UPDATE knowledge_units SET review_state='approved',
                reviewed_by='h1', reviewed_at=now() WHERE id=%s""", (uid,))
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='h2', reviewed_at=now() WHERE id=%s""", (uid,))
    assert ok(conn, "SELECT reviewed_by FROM knowledge_units WHERE id=%s",
              (uid,)).fetchone()[0] == "h2"


def test_rejected_and_returned_transitions(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    ok(conn, "UPDATE knowledge_units SET review_state='rejected' WHERE id=%s", (uid,))
    ok(conn, "UPDATE knowledge_units SET review_state='draft' WHERE id=%s", (uid,))
    fails(conn, """UPDATE knowledge_units SET review_state='approved',
                   reviewed_by='h', reviewed_at=now() WHERE id=%s""",
          (uid,), "非法的审核状态转换")


def test_review_change_is_audited(conn):
    sid = make_source(conn)
    uid = make_unit(conn, sid)
    before = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='h', reviewed_at=now() WHERE id=%s""", (uid,))
    after = conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    assert after == before + 1, "审核状态变化应写入 audit_log"
    action = conn.execute("SELECT action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert action == "review_state_change"


# ---------------------------------------------------------------- 不可变与删除

def test_chunks_are_immutable(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    cid = make_chunk(conn, did)
    fails(conn, "UPDATE chunks SET body='改掉' WHERE id=%s", (cid,), "追加型表")


@pytest.mark.parametrize("table,column", [
    ("chunks", "body"), ("documents", "status"),
    ("extraction_run_calls", "status"), ("knowledge_evidence", "stance"),
])
def test_physical_delete_is_blocked(conn, table, column):
    sid = make_source(conn)
    did = make_document(conn, sid)
    cid = make_chunk(conn, did)
    rid = make_run(conn, did)
    call = make_call(conn)
    ok(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                call_order, status) VALUES (%s, %s, 1, 'succeeded')""", (rid, call))
    uid = make_unit(conn, sid)
    ok(conn, """INSERT INTO knowledge_evidence (knowledge_unit_id, chunk_id, stance, locator)
                VALUES (%s, %s, 'supports', 'p.10')""", (uid, cid))
    fails(conn, "DELETE FROM %s" % table, (), "禁止物理删除")


# ---------------------------------------------------------------- 来源失效

def test_source_withdrawal_is_visible_and_does_not_cascade(conn):
    sid = make_source(conn, status="withdrawn")
    uid = make_unit(conn, sid)
    # 不级联：审核状态不变
    assert ok(conn, "SELECT review_state FROM knowledge_units WHERE id=%s",
              (uid,)).fetchone()[0] == "ai_extracted"
    # 可查询
    rows = ok(conn, """SELECT knowledge_unit_id FROM v_affected_knowledge_by_source_status
                       WHERE knowledge_unit_id=%s""", (uid,)).fetchall()
    assert len(rows) == 1


def test_active_source_not_in_affected_view(conn):
    sid = make_source(conn, status="active")
    uid = make_unit(conn, sid)
    assert ok(conn, """SELECT count(*) FROM v_affected_knowledge_by_source_status
                       WHERE knowledge_unit_id=%s""", (uid,)).fetchone()[0] == 0


# ---------------------------------------------------------------- 迁移完整性

def test_migration_015_recorded_with_matching_checksum(conn):
    row = conn.execute("SELECT version, checksum FROM schema_migrations WHERE version LIKE '015%'").fetchone()
    assert row is not None
    version, checksum = row
    with open(os.path.join(MIGRATIONS, version), "rb") as fh:
        assert hashlib.sha256(fh.read()).hexdigest() == checksum


def test_all_historical_checksums_match_files(conn):
    rows = conn.execute("SELECT version, checksum FROM schema_migrations ORDER BY version").fetchall()
    mismatched = []
    for version, checksum in rows:
        path = os.path.join(MIGRATIONS, version)
        if not os.path.exists(path):
            mismatched.append((version, "文件缺失"))
            continue
        with open(path, "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != checksum:
                mismatched.append((version, "checksum 不符"))
    assert not mismatched, "迁移文件与执行记录不一致：%r" % (mismatched,)


def test_rerun_is_noop(pg_env):
    assert migrations.apply_all(pg_env["settings"], verbose=False) == []


def test_failed_migration_leaves_no_partial_state(pg_env):
    """原子性：坏迁移必须整体回滚，不留下任何半成品对象。"""
    import psycopg

    from dbtest import open_guarded

    admin = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
    admin.execute("DROP DATABASE IF EXISTS atomic_test")
    admin.execute("CREATE DATABASE atomic_test")
    admin.close()

    tmpdir = tempfile.mkdtemp(prefix="mig-atomic-")
    try:
        for name in sorted(os.listdir(MIGRATIONS)):
            if name.endswith(".sql") and name < "015":
                shutil.copy(os.path.join(MIGRATIONS, name), tmpdir)
        with open(os.path.join(tmpdir, "015_broken.sql"), "w", encoding="utf-8") as fh:
            fh.write("CREATE TABLE broken_part (id int);\n")
            fh.write("SELECT * FROM table_that_does_not_exist;\n")

        other = dataclasses.replace(pg_env["settings"], pg_db="atomic_test")
        with pytest.raises(migrations.MigrationError):
            migrations.apply_all(other, directory=tmpdir, verbose=False)

        check = open_guarded(other, pg_env["pgdata"], autocommit=True)
        try:
            assert check.execute("SELECT to_regclass('public.broken_part')").fetchone()[0] is None
            applied = check.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
            assert applied == 14, "失败迁移不得被记录"
        finally:
            check.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        cleanup = open_guarded(pg_env["settings"], pg_env["pgdata"], autocommit=True)
        try:
            cleanup.execute("DROP DATABASE IF EXISTS atomic_test")
        finally:
            cleanup.close()
