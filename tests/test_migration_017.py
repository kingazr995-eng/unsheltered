"""迁移 017（015 加固）的正负向测试。

覆盖复核实证的三处缺陷：
- M1  AI 知识可绕开 ai_extracted（以 draft 出生再走到 approved）
- TRUNCATE 洞：行级 delete 守卫对 TRUNCATE 无效，CASCADE 可清空整条证据链
- L1  extraction_run_finalize_only 的报错文案与场景不符
"""
from __future__ import annotations

import pytest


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


def make_source(conn, title="加固测试书"):
    return ok(conn, """INSERT INTO sources (kind, title, year, page_count)
                       VALUES ('book', %s, 2000, 100) RETURNING id""", (title,)).fetchone()[0]


def make_document(conn, source_id):
    return ok(conn, """INSERT INTO documents
        (source_id, version, kind, parser, page_count, status)
        VALUES (%s, 1, 'pdf', 'docling', 100, 'parsed') RETURNING id""",
        (source_id,)).fetchone()[0]


def make_chunk(conn, document_id):
    return ok(conn, """INSERT INTO chunks
        (document_id, ordinal, kind, body, char_start, char_end, page_start, locator)
        VALUES (%s, 0, 'paragraph', '正文', 0, 2, 1, 'p.1') RETURNING id""",
        (document_id,)).fetchone()[0]


def make_run(conn, document_id):
    return ok(conn, """INSERT INTO extraction_runs (document_id, status, created_by)
                       VALUES (%s, 'running', 'test') RETURNING id""",
              (document_id,)).fetchone()[0]


def make_call(conn):
    import uuid

    rid = str(uuid.uuid4())
    ok(conn, """INSERT INTO model_calls (request_id, provider, model, status, actor)
                VALUES (%s, 'deepseek', 'deepseek-flash', 'in_flight', 'test')""", (rid,))
    return rid


def make_unit(conn, source_id):
    return ok(conn, """INSERT INTO knowledge_units
        (kind, statement, source_id, locator, source_quality, freshness, evidence_status,
         provenance, review_state)
        VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source','ai','ai_extracted')
        RETURNING id""", (source_id,)).fetchone()[0]


def seed_chain(conn):
    """建立一条完整的文档→片段→批次→调用→证据链。"""
    sid = make_source(conn)
    did = make_document(conn, sid)
    cid = make_chunk(conn, did)
    rid = make_run(conn, did)
    call = make_call(conn)
    ok(conn, """INSERT INTO extraction_run_calls (extraction_run_id, model_call_request_id,
                call_order, status) VALUES (%s, %s, 1, 'succeeded')""", (rid, call))
    uid = make_unit(conn, sid)
    ok(conn, """INSERT INTO knowledge_evidence
                (knowledge_unit_id, chunk_id, stance, locator, quote)
                VALUES (%s, %s, 'supports', 'p.1', '正文内容')""", (uid, cid))
    return sid, did, cid, rid, uid


# ---------------------------------------------------------------- M1

def test_ai_cannot_be_born_as_draft(conn):
    """M1：draft 出生后再走上 approved 的绕过路径必须被堵死。"""
    sid = make_source(conn)
    fails(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                   source_quality, freshness, evidence_status, provenance, review_state)
                   VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                   'ai','draft')""", (sid,), "必须以 ai_extracted 状态创建")


def test_ai_cannot_be_born_as_rejected_or_reviewed(conn):
    sid = make_source(conn)
    for state in ("rejected", "reviewed"):
        fails(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                       source_quality, freshness, evidence_status, provenance, review_state,
                       reviewed_by, reviewed_at)
                       VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                       'ai',%s,'h',now())""", (sid, state), "必须以 ai_extracted 状态创建")


def test_ai_can_be_born_as_ai_extracted(conn):
    sid = make_source(conn)
    assert make_unit(conn, sid)


def test_human_and_imported_may_be_born_as_draft(conn):
    """约束只针对 provenance='ai'，不得误伤人工起草与导入。"""
    sid = make_source(conn)
    for prov in ("human", "imported"):
        ok(conn, """INSERT INTO knowledge_units (kind, statement, source_id, locator,
                   source_quality, freshness, evidence_status, provenance, review_state)
                   VALUES ('fact','x',%s,'p.1','academic_book','long_term','single_source',
                   %s,'draft')""", (sid, prov))


def test_ai_candidate_still_can_be_human_reviewed(conn):
    """堵死绕过路径后，正常的 ai_extracted → reviewed → approved 仍必须可用。"""
    sid, did, cid, rid, uid = seed_chain(conn)
    ok(conn, """UPDATE knowledge_units SET review_state='reviewed',
                reviewed_by='h', reviewed_at=now() WHERE id=%s""", (uid,))
    ok(conn, """UPDATE knowledge_units SET review_state='approved',
                reviewed_by='h', reviewed_at=now() WHERE id=%s""", (uid,))
    assert ok(conn, "SELECT review_state FROM knowledge_units WHERE id=%s",
              (uid,)).fetchone()[0] == "approved"


# ---------------------------------------------------------------- L1

def test_running_run_counter_update_uses_dedicated_message(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    rid = make_run(conn, did)
    message = fails(conn, "UPDATE extraction_runs SET candidates_emitted=1 WHERE id=%s",
                    (rid,), "批次状态只能由 running 一次性推进到终态，运行中不得更新计数")
    assert "不允许把终态改回 running" not in message


def test_terminal_run_message_describes_the_rule(conn):
    sid = make_source(conn)
    did = make_document(conn, sid)
    rid = make_run(conn, did)
    ok(conn, """UPDATE extraction_runs SET status='succeeded', candidates_emitted=1,
                candidates_kept=1, calls_total=1, calls_succeeded=1, finished_at=now()
                WHERE id=%s""", (rid,))
    message = fails(conn, "UPDATE extraction_runs SET candidates_kept=1 WHERE id=%s",
                    (rid,), "已是终态（succeeded），不允许修改")
    assert "批次状态只能由" not in message, "终态报错应保持原语义：%s" % message
    # 收尾时一次性写计数仍然允许
    sid2 = make_source(conn, title="第二本")
    did2 = make_document(conn, sid2)
    rid2 = make_run(conn, did2)
    ok(conn, """UPDATE extraction_runs SET status='partial', candidates_emitted=5,
                candidates_kept=3, calls_total=2, calls_succeeded=1, finished_at=now()
                WHERE id=%s""", (rid2,))


# ---------------------------------------------------------------- TRUNCATE 洞

@pytest.mark.parametrize("table", [
    # 015 新增
    "documents", "chunks", "extraction_runs", "extraction_run_calls", "knowledge_evidence",
    # 007/011 早已有行级 DELETE 守卫、但对 TRUNCATE 裸奔的表
    "sources", "knowledge_units", "conclusions", "conclusion_revisions",
    "model_calls", "model_attempts", "provider_usage", "audit_log",
    "prompt_versions", "validated_outputs", "raw_response_access_log", "budget_reservations",
    # 业务表：只拦 TRUNCATE，不改原有 DELETE 规则
    "selections", "research_reports", "scripts",
])
def test_truncate_is_blocked(conn, table):
    """带 CASCADE 才能越过 PG 自身的 FK 检查，从而真正触发我们的守卫。"""
    seed_chain(conn)
    before = ok(conn, "SELECT count(*) FROM %s" % table).fetchone()[0]
    fails(conn, "TRUNCATE TABLE %s CASCADE" % table, (), "禁止 TRUNCATE")
    after = ok(conn, "SELECT count(*) FROM %s" % table).fetchone()[0]
    assert after == before, "被拒绝的 TRUNCATE 不得删除数据（%s: %s → %s）" % (table, before, after)


def test_cascade_through_unguarded_parent_is_blocked(conn):
    """无守卫的父表被 TRUNCATE CASCADE 时，受保护子表的守卫必须拦住整条级联。"""
    seed_chain(conn)
    before_providers = ok(conn, "SELECT count(*) FROM model_providers").fetchone()[0]
    # model_providers 没有守卫，但它 CASCADE 到 model_calls（有守卫）
    fails(conn, "TRUNCATE TABLE model_providers CASCADE", (), "禁止 TRUNCATE")
    assert ok(conn, "SELECT count(*) FROM model_providers").fetchone()[0] == before_providers
    # hypotheses 无守卫，CASCADE 到 conclusions（有守卫）
    fails(conn, "TRUNCATE TABLE hypotheses CASCADE", (), "禁止 TRUNCATE")


def test_truncate_cascade_cannot_clear_the_chain(conn):
    """复核实证的绕过路径：TRUNCATE documents CASCADE 曾能清空整条链。"""
    seed_chain(conn)
    fails(conn, "TRUNCATE TABLE documents CASCADE", (), "禁止 TRUNCATE")
    for table in ("documents", "chunks", "extraction_runs", "extraction_run_calls",
                  "knowledge_evidence"):
        assert ok(conn, "SELECT count(*) FROM %s" % table).fetchone()[0] == 1, \
            "%s 被 CASCADE 清空了" % table
