"""约束测试：每一条业务规则都必须真的能挡住错数据。

这是 Phase 1 真正的验收。如果这些断言全过，说明"规则"不是写在文档里的愿望，
而是数据库层面的硬约束。
"""
from __future__ import annotations

import uuid

import pytest


# ---------------------------------------------------------------- 工具

def fails(conn, sql, params, fragment):
    """执行一条应该失败的语句，断言失败原因包含指定片段。

    用 savepoint 包住，失败不会污染外层事务。
    """
    import psycopg

    with pytest.raises(psycopg.Error) as exc:
        with conn.transaction():
            conn.execute(sql, params)
    message = str(exc.value)
    assert fragment in message, "错误信息里没有「%s」，实际是：%s" % (fragment, message[:300])
    return message


def make_source(conn, kind="book", title="测试书", year=2000, page_count=300, **extra):
    cols = {"kind": kind, "title": title, "year": year}
    if page_count is not None:
        cols["page_count"] = page_count
    cols.update(extra)
    keys = list(cols)
    placeholders = ", ".join(["%s"] * len(keys))
    sql = "INSERT INTO sources (%s) VALUES (%s) RETURNING id" % (", ".join(keys), placeholders)
    return conn.execute(sql, [cols[k] for k in keys]).fetchone()[0]


def make_unit(conn, source_id, state="approved", kind="theory", locator="p.10", **extra):
    cols = {
        "kind": kind,
        "statement": "一条测试用的知识断言",
        "source_id": source_id,
        "locator": locator,
        "source_quality": "academic_book",
        "freshness": "long_term",
        "evidence_status": "single_source",
        "provenance": "human",
        "review_state": state,
    }
    if state in ("reviewed", "approved"):
        cols["reviewed_by"] = "zhuoma"
        cols["reviewed_at"] = "2026-12-03T10:00:00+08:00"
    cols.update(extra)
    initial = "ai_extracted" if state in ("reviewed", "approved") else state
    cols["review_state"] = initial
    keys = list(cols)
    sql = "INSERT INTO knowledge_units (%s) VALUES (%s) RETURNING id" % (
        ", ".join(keys), ", ".join(["%s"] * len(keys)))
    uid = conn.execute(sql, [cols[k] for k in keys]).fetchone()[0]
    if state in ("reviewed", "approved"):
        tag = uuid.uuid4().hex
        sfid = conn.execute(
            """INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
               VALUES (%s,%s,4,'text/plain','/tmp/test.txt') RETURNING id""",
            (source_id, tag * 2)).fetchone()[0]
        did = conn.execute(
            """INSERT INTO documents (source_id,source_file_id,file_sha256,version,
                                      is_current,kind,parser,page_count,status,language)
               VALUES (%s,%s,%s,1,true,'manual','manual',1,'pending','en') RETURNING id""",
            (source_id, sfid, tag * 2)).fetchone()[0]
        cid = conn.execute(
            """INSERT INTO chunks (document_id,ordinal,kind,body,char_start,char_end,
                                   page_start,page_end,locator)
               VALUES (%s,0,'paragraph','一条测试用的知识断言',0,12,1,1,'p.10') RETURNING id""",
            (did,)).fetchone()[0]
        conn.execute(
            """INSERT INTO knowledge_evidence (knowledge_unit_id,chunk_id,stance,locator,quote)
               VALUES (%s,%s,'supports','p.10','一条测试用的知识断言')""",
            (uid, cid))
        if state == "approved":
            conn.execute(
                """UPDATE knowledge_units SET review_state='reviewed',
                       reviewed_by='zhuoma',
                       reviewed_at='2026-12-03T10:00:00+08:00' WHERE id=%s""",
                (uid,))
        conn.execute(
            """UPDATE knowledge_units SET review_state=%s, reviewed_by='zhuoma',
                   reviewed_at='2026-12-03T10:00:00+08:00' WHERE id=%s""",
            (state, uid))
    return uid


# ---------------------------------------------------------------- 来源与知识卡

def test_book_requires_page_count(conn):
    """没有总页数就无法验证页码越界 —— 数据库直接拒绝。"""
    fails(conn, "INSERT INTO sources (kind, title, year) VALUES ('book', '无页数', 2000)",
          (), "book_needs_page_count")


def test_video_requires_duration(conn):
    fails(conn, "INSERT INTO sources (kind, title, year) VALUES ('video', '无时长', 2020)",
          (), "video_needs_duration")


def test_locator_syntax_is_enforced(conn):
    sid = make_source(conn)
    fails(conn, "INSERT INTO knowledge_units (kind, statement, source_id, locator, "
                "source_quality, freshness, evidence_status, provenance) "
                "VALUES ('theory','坏的定位','%s','page 12','academic_book','long_term',"
                "'single_source','human')" % sid, (), "knowledge_units_locator_check")


def test_quote_longer_than_200_is_rejected(conn):
    sid = make_source(conn)
    long_quote = "字" * 201
    fails(conn, "INSERT INTO knowledge_units (kind, statement, source_id, locator, quote, "
                "source_quality, freshness, evidence_status, provenance) "
                "VALUES ('theory','长摘录','%s','p.5','%s','academic_book','long_term',"
                "'single_source','human')" % (sid, long_quote), (), "quote")


def test_approved_without_reviewer_is_rejected(conn):
    """原则 6：审核通过必须有审核人和时间，不能只有状态。"""
    sid = make_source(conn)
    fails(conn, "INSERT INTO knowledge_units (kind, statement, source_id, locator, "
                "source_quality, freshness, evidence_status, provenance, review_state) "
                "VALUES ('theory','缺审核人','%s','p.5','academic_book','long_term',"
                "'single_source','human','approved')" % sid, (), "人工签名")


def test_unknown_discipline_code_is_rejected(conn):
    """学科代码必须在词表里。写错一个代码就再也搜不到这张卡。"""
    sid = make_source(conn)
    fails(conn, "INSERT INTO knowledge_units (kind, statement, source_id, locator, discipline, "
                "source_quality, freshness, evidence_status, provenance) "
                "VALUES ('theory','错学科','%s','p.5','{99.99}','academic_book','long_term',"
                "'single_source','human')" % sid, (), "学科代码不在词表")


# ---------------------------------------------------------------- 删除保护

def test_hard_delete_of_source_is_blocked(conn):
    """原则 9：原始资料不允许物理删除。"""
    sid = make_source(conn, title="不许删")
    fails(conn, "DELETE FROM sources WHERE id = %s", (sid,), "禁止物理删除")


def test_hard_delete_of_conclusion_is_blocked(conn):
    cid = conn.execute(
        "INSERT INTO conclusions (statement) VALUES ('一条结论') RETURNING id").fetchone()[0]
    fails(conn, "DELETE FROM conclusions WHERE id = %s", (cid,), "禁止物理删除")


def test_conclusion_revision_is_immutable(conn):
    cid = conn.execute(
        "INSERT INTO conclusions (statement) VALUES ('一条结论') RETURNING id").fetchone()[0]
    conn.execute(
        "INSERT INTO conclusion_revisions (conclusion_id, revision_no, statement, confidence, "
        "reason, changed_by) VALUES (%s, 1, '原始版本', 'medium', '初始', 'zhuoma')", (cid,))
    fails(conn, "UPDATE conclusion_revisions SET statement = '偷改' WHERE conclusion_id = %s",
          (cid,), "追加型表")


# ---------------------------------------------------------------- 断言与证据

def test_fact_claim_requires_evidence_unit(conn):
    sid = make_source(conn)
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict) VALUES (%s,'结论') RETURNING id",
        (sel,)).fetchone()[0]
    fails(conn, "INSERT INTO claims (report_id, statement, claim_level) "
                "VALUES (%s,'没有证据的事实','fact')", (rep,), "fact_needs_unit")


def test_fact_claim_rejects_unapproved_unit(conn):
    """未审核的卡片不能支撑事实级断言。"""
    sid = make_source(conn)
    unit = make_unit(conn, sid, state="draft")
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict) VALUES (%s,'结论') RETURNING id",
        (sel,)).fetchone()[0]
    fails(conn, "INSERT INTO claims (report_id, statement, claim_level, unit_id) "
                "VALUES (%s,'用未审核卡','fact',%s)", (rep, unit), "尚未审核")


def test_fact_claim_accepts_approved_unit(conn):
    sid = make_source(conn)
    unit = make_unit(conn, sid, state="approved")
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict) VALUES (%s,'结论') RETURNING id",
        (sel,)).fetchone()[0]
    conn.execute("INSERT INTO claims (report_id, statement, claim_level, unit_id) "
                 "VALUES (%s,'有证据','fact',%s)", (rep, unit))
    assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == 1


def test_opinion_claim_may_have_no_unit(conn):
    """观点不需要证据卡 —— 但脚本里必须标〔观点〕。"""
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict) VALUES (%s,'结论') RETURNING id",
        (sel,)).fetchone()[0]
    conn.execute("INSERT INTO claims (report_id, statement, claim_level) "
                 "VALUES (%s,'我认为','opinion')", (rep,))
    assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == 1


# ---------------------------------------------------------------- 选题门禁

def test_selection_requires_counter_hypothesis(conn):
    """写不出反方的选题不许开工。"""
    fails(conn, "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
                "VALUES ('选题','为什么？','假设','   ')", (), "counter_hypothesis")


def test_topic_requires_question_mark(conn):
    fails(conn, "INSERT INTO topics (title, question) VALUES ('主题','这不是问句')",
          (), "question")


# ---------------------------------------------------------------- 脚本门禁

def test_script_blocked_until_report_approved(conn):
    """研究报告没有 approved_by，脚本插不进去。"""
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict) VALUES (%s,'结论') RETURNING id",
        (sel,)).fetchone()[0]
    fails(conn, "INSERT INTO scripts (report_id, title, duration_seconds) "
                "VALUES (%s,'脚本',300)", (rep,), "尚未通过人工审核")


def test_script_allowed_after_approval(conn):
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict, approved_by, approved_at) "
        "VALUES (%s,'结论','卓玛','2026-12-03T10:00:00+08:00') RETURNING id",
        (sel,)).fetchone()[0]
    conn.execute("INSERT INTO scripts (report_id, title, duration_seconds) "
                 "VALUES (%s,'脚本',300)", (rep,))
    assert conn.execute("SELECT count(*) FROM scripts").fetchone()[0] == 1


def test_reviewed_script_needs_claim_marks(conn):
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict, approved_by, approved_at) "
        "VALUES (%s,'结论','卓玛','2026-12-03T10:00:00+08:00') RETURNING id",
        (sel,)).fetchone()[0]
    fails(conn, "INSERT INTO scripts (report_id, title, duration_seconds, status, body) "
                "VALUES (%s,'脚本',300,'reviewed','没有标记的正文')", (rep,),
          "reviewed_script_has_claim_marks")


# ---------------------------------------------------------------- 素材授权

def test_research_only_asset_cannot_be_used(conn):
    """第 5 类素材进剪辑池是不可逆的错误，数据库直接拦。"""
    aid = conn.execute(
        "INSERT INTO assets (title, kind) VALUES ('纪录片片段','footage') RETURNING id"
    ).fetchone()[0]
    conn.execute("INSERT INTO rights_records (asset_id, license) VALUES (%s,'research_only')",
                 (aid,))
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict, approved_by, approved_at) "
        "VALUES (%s,'结论','卓玛','2026-12-03T10:00:00+08:00') RETURNING id",
        (sel,)).fetchone()[0]
    scr = conn.execute("INSERT INTO scripts (report_id, title, duration_seconds) "
                       "VALUES (%s,'脚本',300) RETURNING id", (rep,)).fetchone()[0]
    fails(conn, "INSERT INTO asset_usages (asset_id, script_id) VALUES (%s,%s)", (aid, scr),
          "第 5 类")


def test_asset_without_rights_record_cannot_be_used(conn):
    aid = conn.execute(
        "INSERT INTO assets (title, kind) VALUES ('没有授权记录的图','photo') RETURNING id"
    ).fetchone()[0]
    sel = conn.execute(
        "INSERT INTO selections (title, question, hypothesis, counter_hypothesis) "
        "VALUES ('选题','为什么？','假设','反方') RETURNING id").fetchone()[0]
    rep = conn.execute(
        "INSERT INTO research_reports (selection_id, verdict, approved_by, approved_at) "
        "VALUES (%s,'结论','卓玛','2026-12-03T10:00:00+08:00') RETURNING id",
        (sel,)).fetchone()[0]
    scr = conn.execute("INSERT INTO scripts (report_id, title, duration_seconds) "
                       "VALUES (%s,'脚本',300) RETURNING id", (rep,)).fetchone()[0]
    fails(conn, "INSERT INTO asset_usages (asset_id, script_id) VALUES (%s,%s)", (aid, scr),
          "没有授权记录")


def test_licensed_asset_requires_proof(conn):
    aid = conn.execute(
        "INSERT INTO assets (title, kind) VALUES ('授权图','photo') RETURNING id").fetchone()[0]
    fails(conn, "INSERT INTO rights_records (asset_id, license) VALUES (%s,'licensed')",
          (aid,), "proof_required_for_licensed")


# ---------------------------------------------------------------- 观察与假设

def test_hypothesis_requires_counter_statement(conn):
    fails(conn, "INSERT INTO hypotheses (title, statement, counter_statement) "
                "VALUES ('假设','我认为是这样','')", (), "counter_statement")


def test_observation_requires_place(conn):
    fails(conn, "INSERT INTO observations (title, seen_at, place, how, statement) "
                "VALUES ('观察','2026-12-03','  ','seen','看到')", (), "place")


def test_conclusion_soft_delete_keeps_history(conn):
    """软删除可用，硬删除被拒 —— 这是原则 9 的落地方式。"""
    cid = conn.execute(
        "INSERT INTO conclusions (statement) VALUES ('结论 A') RETURNING id").fetchone()[0]
    conn.execute("UPDATE conclusions SET deleted_at = now() WHERE id = %s", (cid,))
    still_there = conn.execute(
        "SELECT count(*) FROM conclusions WHERE id = %s", (cid,)).fetchone()[0]
    assert still_there == 1
