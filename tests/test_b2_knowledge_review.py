"""G2-B-B2-7：知识人工复核工作流测试（临时数据库）。"""
from __future__ import annotations

import json
import uuid

import pytest

from unsheltered.services import knowledge_brief as kb
from unsheltered.services import knowledge_review as kr
from test_b2_knowledge_brief import _seed


def test_needs_evidence_enum_and_confirm_approve(conn):
    _seed(conn)
    row = conn.execute("""select enumlabel from pg_enum e join pg_type t
        on t.oid=e.enumtypid where t.typname='review_state'
        and enumlabel='needs_evidence'""").fetchone()
    assert row is not None
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-FACT-B2S11-01", "approve", "alice")
    r = kr.decide_review(conn, "SRC-FACT-B2S11-01", "confirm", "alice", "核验通过")
    assert r["before"] == "ai_extracted" and r["after"] == "reviewed"
    assert r["evidence_count"] == 4
    r2 = kr.decide_review(conn, "SRC-FACT-B2S11-01", "approve", "bob")
    assert r2["before"] == "reviewed" and r2["after"] == "approved"
    unit = conn.execute("""select review_state,reviewed_by,reviewed_at
                           from knowledge_units where code=%s""",
                        ("SRC-FACT-B2S11-01",)).fetchone()
    assert unit[0] == "approved" and unit[1] == "bob" and unit[2] is not None


def test_reject_requires_reason_and_writes_audit(conn):
    _seed(conn)
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-OPINION-B2S11-02", "reject", "alice")
    r = kr.decide_review(conn, "SRC-OPINION-B2S11-02", "reject", "alice",
                         "证据不足，不采纳")
    assert r["after"] == "rejected"
    row = conn.execute("""select actor,detail from audit_log
                          where action='knowledge.review.decide'
                            and entity_id=%s""",
                       (conn.execute("select id from knowledge_units where code=%s",
                                     ("SRC-OPINION-B2S11-02",)).fetchone()[0],)).fetchone()
    assert row is not None
    detail = row[1]
    for key in ("code", "decision", "before", "after", "reviewer",
                "reason", "evidence_ids", "evidence_count"):
        assert key in detail
    assert detail["decision"] == "reject"
    assert detail["evidence_ids"] and detail["reason"] == "证据不足，不采纳"


def test_need_evidence_and_brief_filters(conn):
    _seed(conn)
    kr.decide_review(conn, "SRC-FACT-B2S11-01", "confirm", "alice", "ok")
    kr.decide_review(conn, "SRC-OPINION-B2S11-02", "reject", "alice", "not enough")
    kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补对照组")
    # draft 保留原有草稿语义：直接构造一个 draft 状态做简报排除验证
    conn.execute("update knowledge_units set review_state='draft' where code=%s",
                 ("SRC-FACT-B2S1-01",))

    b1 = kb.build_knowledge_brief(conn, query="已关注账号")
    assert b1["status"] == "ok"
    assert b1["summary"]["unit_count"] == 1
    assert b1["summary"]["excluded_rejected"] == 1
    assert b1["findings"][0]["review_state"] == "reviewed"

    b2 = kb.build_knowledge_brief(conn, query="347")
    assert b2["status"] == "ok"
    assert b2["summary"]["excluded_draft"] == 1
    assert b2["summary"]["unit_count"] == 2
    states = {f["code"]: f["review_state"] for f in b2["findings"]}
    assert states["SRC-FACT-B2S9-01"] == "needs_evidence"
    assert any("needs_evidence" in f["cautions"] for f in b2["findings"])


def test_evidence_is_unchanged_by_review(conn):
    _seed(conn)
    before = conn.execute("""select e.id,e.chunk_id,e.stance,e.locator,e.quote
        from knowledge_evidence e join knowledge_units u on u.id=e.knowledge_unit_id
        where u.code=%s order by e.id""", ("SRC-FACT-B2S11-01",)).fetchall()
    kr.decide_review(conn, "SRC-FACT-B2S11-01", "confirm", "alice", "ok")
    kr.decide_review(conn, "SRC-FACT-B2S11-01", "need_evidence", "alice", "need data")
    after = conn.execute("""select e.id,e.chunk_id,e.stance,e.locator,e.quote
        from knowledge_evidence e join knowledge_units u on u.id=e.knowledge_unit_id
        where u.code=%s order by e.id""", ("SRC-FACT-B2S11-01",)).fetchall()
    assert before == after


def test_queue_history_and_get(conn):
    _seed(conn)
    pending = kr.list_review_queue(conn)
    assert pending["count"] == conn.execute(
        "select count(*) from knowledge_units where review_state='ai_extracted'").fetchone()[0]
    assert all(r["review_state"] == "ai_extracted" for r in pending["records"])
    kr.decide_review(conn, "SRC-FACT-B2S11-01", "confirm", "alice", "核验通过")
    after = kr.list_review_queue(conn)
    assert after["count"] == pending["count"] - 1
    detail = kr.get_review(conn, "SRC-FACT-B2S11-01")
    assert detail["status"] == "ok"
    assert detail["evidence_count"] == 4
    assert any(h["action"] == "knowledge.review.decide" for h in detail["review_history"])
    history = kr.review_history(conn, "SRC-FACT-B2S11-01")
    assert any(h["detail"].get("decision") == "confirm" for h in history["history"])


def test_invalid_transitions_and_missing(conn):
    _seed(conn)
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-NOT-EXIST", "confirm", "alice")
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-FACT-B2S11-01", "reject", "alice")
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-FACT-B2S11-01", "bogus", "alice")
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-FACT-B2S11-01", "confirm", "")


def test_needs_evidence_can_be_reopened_and_confirmed(conn):
    _seed(conn)
    r = kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补充对照组")
    assert r["after"] == "needs_evidence"
    r = kr.decide_review(conn, "SRC-FACT-B2S9-01", "confirm", "alice", "补证后确认")
    assert r["before"] == "needs_evidence" and r["after"] == "reviewed"
    r = kr.decide_review(conn, "SRC-OPINION-B2S11-02", "reject", "alice", "不采纳")
    assert r["after"] == "rejected"
    r = kr.decide_review(conn, "SRC-OPINION-B2S11-02", "need_evidence", "alice", "重新补证")
    assert r["before"] == "rejected" and r["after"] == "needs_evidence"


def test_needs_confirm_requires_nonempty_reason(conn):
    _seed(conn)
    kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补证")
    for reason in (None, "", "   "):
        with pytest.raises(kr.ReviewError):
            kr.decide_review(conn, "SRC-FACT-B2S9-01", "confirm", "alice", reason)
    state = conn.execute("select review_state from knowledge_units where code=%s",
                         ("SRC-FACT-B2S9-01",)).fetchone()[0]
    assert state == "needs_evidence"


def test_evidence_change_initial_and_none(conn):
    _seed(conn)
    first = kr.decide_review(conn, "SRC-FACT-B2S11-01", "confirm", "alice", "首次确认")
    assert first["evidence_change_kind"] == "initial"
    assert first["previous_evidence_ids"] == []
    assert first["evidence_added"] == []
    kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补证")
    second = kr.decide_review(conn, "SRC-FACT-B2S9-01", "confirm", "alice", "解释原证据")
    assert second["evidence_change_kind"] == "none"
    assert second["previous_evidence_ids"] == second["evidence_ids"]
    assert second["evidence_added"] == []


def test_evidence_added_and_ids_from_database(conn):
    _seed(conn)
    kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补证")
    unit_id = conn.execute("select id from knowledge_units where code=%s",
                           ("SRC-FACT-B2S9-01",)).fetchone()[0]
    row = conn.execute("""select c.id,c.body,c.locator from chunks c
                          where c.id not in (select chunk_id from knowledge_evidence
                                             where knowledge_unit_id=%s)
                          order by c.id limit 1""", (unit_id,)).fetchone()
    assert row is not None
    new_ev = conn.execute("""insert into knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote)
        values (%s,%s,'context',%s,%s) returning id""",
        (unit_id, row[0], row[2], row[1][:100])).fetchone()[0]
    r = kr.decide_review(conn, "SRC-FACT-B2S9-01", "confirm", "alice", "新增证据后确认")
    assert r["evidence_change_kind"] == "added"
    assert str(new_ev) in r["evidence_added"]
    current = {str(x[0]) for x in conn.execute(
        "select id from knowledge_evidence where knowledge_unit_id=%s", (unit_id,)).fetchall()}
    assert set(r["evidence_ids"]) == current
    audit = conn.execute("""select detail from audit_log
        where action='knowledge.review.decide' and entity_id=%s
        order by id desc limit 1""", (unit_id,)).fetchone()[0]
    assert audit["evidence_ids"] == r["evidence_ids"]
    assert audit["evidence_change_kind"] == "added"


def test_audit_failure_rolls_back_state_and_audit(conn):
    _seed(conn)
    unit_id = conn.execute("select id from knowledge_units where code=%s",
                           ("SRC-FACT-B2S11-01",)).fetchone()[0]
    before_state = conn.execute("select review_state from knowledge_units where id=%s",
                                (unit_id,)).fetchone()[0]
    before_audit = conn.execute("""select count(*) from audit_log
        where action='knowledge.review.decide' and entity_id=%s""", (unit_id,)).fetchone()[0]
    before_evidence = conn.execute("select count(*) from knowledge_evidence where knowledge_unit_id=%s",
                                   (unit_id,)).fetchone()[0]

    class FailAuditConn:
        def __init__(self, real):
            self.real = real

        def execute(self, sql, params=()):
            if "INSERT INTO audit_log" in sql and "knowledge.review.decide" in sql:
                raise RuntimeError("simulated audit failure")
            return self.real.execute(sql, params)

        def transaction(self):
            return self.real.transaction()

    with pytest.raises(RuntimeError):
        kr.decide_review(FailAuditConn(conn), "SRC-FACT-B2S11-01", "confirm", "alice", "确认")
    assert conn.execute("select review_state from knowledge_units where id=%s",
                        (unit_id,)).fetchone()[0] == before_state
    assert conn.execute("""select count(*) from audit_log
        where action='knowledge.review.decide' and entity_id=%s""", (unit_id,)).fetchone()[0] == before_audit
    assert conn.execute("select count(*) from knowledge_evidence where knowledge_unit_id=%s",
                        (unit_id,)).fetchone()[0] == before_evidence



def _current_evidence_ids(conn, code):
    return [str(r[0]) for r in conn.execute(
        """select e.id from knowledge_evidence e join knowledge_units u
           on u.id=e.knowledge_unit_id where u.code=%s order by e.id""", (code,)).fetchall()]


def test_empty_history_snapshot_is_none_or_added(conn):
    _seed(conn)
    # 历史存在但快照为空；当前仍为空 → none
    kr.decide_review(conn, "EDGE-NOEV", "need_evidence", "alice", "先补证")
    r = kr.decide_review(conn, "EDGE-NOEV", "confirm", "alice", "解释无新增证据")
    assert r["evidence_change_kind"] == "none"
    assert r["previous_evidence_ids"] == [] and r["evidence_ids"] == []

    # 历史存在且快照为空；当前新增 evidence → added
    kr.decide_review(conn, "EDGE-NOEV", "need_evidence", "alice", "再次补证")
    unit_id = conn.execute("select id from knowledge_units where code=%s",
                           ("EDGE-NOEV",)).fetchone()[0]
    row = conn.execute("select id,body,locator from chunks order by id limit 1").fetchone()
    conn.execute("""insert into knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote)
        values (%s,%s,'context',%s,%s)""", (unit_id, row[0], row[2], row[1][:60]))
    r = kr.decide_review(conn, "EDGE-NOEV", "confirm", "alice", "新增证据")
    assert r["evidence_change_kind"] == "added"
    assert len(r["evidence_ids"]) == 1 and r["previous_evidence_ids"] == []
    assert r["evidence_added"] == r["evidence_ids"]


def test_history_with_missing_evidence_rejected(conn):
    _seed(conn)
    kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补证")
    unit_id = conn.execute("select id from knowledge_units where code=%s",
                           ("SRC-FACT-B2S9-01",)).fetchone()[0]
    current = _current_evidence_ids(conn, "SRC-FACT-B2S9-01")
    # 伪造一条更新的历史快照 {A, B}，当前集合 {B, C, D}：同时缺失 A/新增 C,D
    fake = [str(uuid.uuid4()), current[0]]
    conn.execute("""insert into audit_log (at,actor,action,entity,entity_id,detail)
        values (now()+interval '1 second','alice','knowledge.review.decide',
                'knowledge_units',%s,%s)""",
        (unit_id, json.dumps({"code": "SRC-FACT-B2S9-01", "decision": "need_evidence",
                              "evidence_ids": fake})))
    before_state = conn.execute("select review_state from knowledge_units where id=%s",
                                (unit_id,)).fetchone()[0]
    before_count = conn.execute("""select count(*) from audit_log
        where action='knowledge.review.decide' and entity_id=%s""", (unit_id,)).fetchone()[0]
    with pytest.raises(kr.ReviewError):
        kr.decide_review(conn, "SRC-FACT-B2S9-01", "confirm", "alice", "不允许缺证据")
    assert conn.execute("select review_state from knowledge_units where id=%s",
                        (unit_id,)).fetchone()[0] == before_state
    assert conn.execute("""select count(*) from audit_log
        where action='knowledge.review.decide' and entity_id=%s""", (unit_id,)).fetchone()[0] == before_count


def test_history_strict_superset_added(conn):
    _seed(conn)
    kr.decide_review(conn, "SRC-FACT-B2S9-01", "need_evidence", "alice", "补证")
    unit_id = conn.execute("select id from knowledge_units where code=%s",
                           ("SRC-FACT-B2S9-01",)).fetchone()[0]
    current = _current_evidence_ids(conn, "SRC-FACT-B2S9-01")
    fake_previous = current[:2]
    conn.execute("""insert into audit_log (at,actor,action,entity,entity_id,detail)
        values (now()+interval '1 second','alice','knowledge.review.decide',
                'knowledge_units',%s,%s)""",
        (unit_id, json.dumps({"code": "SRC-FACT-B2S9-01", "decision": "need_evidence",
                              "evidence_ids": fake_previous})))
    r = kr.decide_review(conn, "SRC-FACT-B2S9-01", "confirm", "alice", "严格超集")
    assert r["evidence_change_kind"] == "added"
    assert r["previous_evidence_ids"] == sorted(fake_previous)
    assert set(r["evidence_added"]) == set(current) - set(fake_previous)
