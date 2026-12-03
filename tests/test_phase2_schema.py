"""Phase 2 数据库层的约束测试（迁移 011 / 012）。

测试哲学与 Phase 1 一致：**负向用例比正向更重要**。
每条规则都必须证明"错的东西进不来"，而不是"对的东西能进来"。
"""
from __future__ import annotations

import hashlib
import threading
import uuid

import pytest

HEX64 = "a" * 64


# ---------------------------------------------------------------- 工具

def fails(conn, sql, params, fragment):
    import psycopg

    with pytest.raises(psycopg.Error) as exc:
        with conn.transaction():
            conn.execute(sql, params)
    message = str(exc.value)
    assert fragment in message, "错误信息里没有「%s」，实际是：%s" % (fragment, message[:300])
    return message


def ok(conn, sql, params=()):
    return conn.execute(sql, params)


def make_source(conn, title="测试书"):
    return ok(conn, "INSERT INTO sources (kind, title, year, page_count) "
                    "VALUES ('book', %s, 2000, 300) RETURNING id", (title,)).fetchone()[0]


def new_request_id():
    return str(uuid.uuid4())


def insert_call(conn, **kw):
    base = {
        "request_id": new_request_id(),
        "provider": "deepseek",
        "model": "deepseek-flash",
        "status": "in_flight",
        "actor": "test",
    }
    base.update(kw)
    cols = list(base)
    sql = "INSERT INTO model_calls (%s) VALUES (%s) RETURNING request_id" % (
        ", ".join(cols), ", ".join(["%s"] * len(cols)))
    return ok(conn, sql, [base[c] for c in cols]).fetchone()[0]


def finalize(conn, request_id, status="success", **kw):
    cols = {"status": status, "finished_at": "2026-12-03T12:00:00+08:00"}
    if status == "success":
        cols.setdefault("cost_estimated", 0.001)
        cols.setdefault("cost_currency", "USD")
    cols.update(kw)
    assignments = ", ".join("%s = %%s" % c for c in cols)
    ok(conn, "UPDATE model_calls SET %s WHERE request_id = %%s" % assignments,
       list(cols.values()) + [request_id])


# ---------------------------------------------------------------- 迁移是否落地

def test_phase2_tables_exist(conn):
    rows = conn.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='public'
          AND table_name IN ('model_providers','model_prices','prompt_keys','prompt_versions',
                             'model_calls','model_attempts','validated_outputs',
                             'raw_response_access_log','budget_periods','budget_reservations')
    """).fetchall()
    assert len(rows) == 10


def test_price_seed_has_six_rows(conn):
    rows = conn.execute("""
        SELECT token_type, time_band, price_per_million
        FROM model_prices WHERE provider='deepseek' AND model='deepseek-flash'
        ORDER BY token_type, time_band
    """).fetchall()
    assert len(rows) == 6, "价格表必须是 3 种 token 类型 × 2 个时段"
    prices = {(t, b): float(p) for t, b, p in rows}
    assert prices[("cache_hit_input", "peak")] == 0.006
    assert prices[("cache_hit_input", "off_peak")] == 0.003
    assert prices[("cache_miss_input", "peak")] == 0.300
    assert prices[("cache_miss_input", "off_peak")] == 0.150
    assert prices[("output", "peak")] == 1.200
    assert prices[("output", "off_peak")] == 0.600


# ---------------------------------------------------------------- 价格表约束

def test_price_requires_source_and_version(conn):
    fails(conn, """INSERT INTO model_prices
        (provider, model, token_type, time_band, price_per_million, currency,
         effective_from, price_version, source_url)
        VALUES ('deepseek','deepseek-flash','output','peak',9.9,'USD',DATE '2027-01-01','', '')
        """, (), "price_version")


def test_price_rejects_inverted_period(conn):
    fails(conn, """INSERT INTO model_prices
        (provider, model, token_type, time_band, price_per_million, currency,
         effective_from, effective_to, price_version, source_url)
        VALUES ('deepseek','deepseek-flash','output','peak',9.9,'USD',
                DATE '2027-01-01', DATE '2026-01-01','v2','https://example.com')
        """, (), "price_period_valid")


def test_price_rejects_duplicate_version(conn):
    fails(conn, """INSERT INTO model_prices
        (provider, model, token_type, time_band, price_per_million, currency,
         effective_from, price_version, source_url)
        VALUES ('deepseek','deepseek-flash','output','peak',1.2,'USD',
                DATE '2026-12-01','2026-12-official-docs','https://example.com')
        """, (), "price_unique")


# ---------------------------------------------------------------- 调用账本

def test_in_flight_row_can_be_created_before_request(conn):
    """发请求前必须先落库（第 3 条审批要求）。"""
    rid = insert_call(conn)
    row = conn.execute("SELECT status, finished_at FROM model_calls WHERE request_id=%s",
                       (rid,)).fetchone()
    assert row[0] == "in_flight"
    assert row[1] is None


def test_finalize_once_then_immutable(conn):
    rid = insert_call(conn)
    finalize(conn, rid)
    fails(conn, "UPDATE model_calls SET latency_ms = 100 WHERE request_id = %s", (rid,),
          "已是终态")


def test_cannot_revert_to_in_flight(conn):
    rid = insert_call(conn)
    finalize(conn, rid)
    fails(conn, "UPDATE model_calls SET status='in_flight', finished_at=NULL WHERE request_id=%s",
          (rid,), "已是终态")


def test_cannot_delete_call(conn):
    rid = insert_call(conn)
    fails(conn, "DELETE FROM model_calls WHERE request_id = %s", (rid,), "禁止删除")


def test_identity_fields_cannot_change_on_finalize(conn):
    rid = insert_call(conn)
    fails(conn, "UPDATE model_calls SET status='success', finished_at=now(), "
                "cost_estimated=0.01, model='other-model' WHERE request_id=%s",
          (rid,), "身份字段")


def test_success_requires_cost(conn):
    rid = insert_call(conn)
    fails(conn, "UPDATE model_calls SET status='success', finished_at=now() WHERE request_id=%s",
          (rid,), "cost_only_on_success")


def test_failure_must_not_carry_cost(conn):
    """失败/拦截不允许有花费 —— 禁止编造金额。"""
    rid = insert_call(conn)
    fails(conn, "UPDATE model_calls SET status='failed', finished_at=now(), "
                "cost_estimated=0.5 WHERE request_id=%s", (rid,), "cost_null_when_not_success")


def test_outcome_unknown_requires_reason(conn):
    """崩溃/网络中断必须标 outcome_unknown 并说明原因，不得伪装成 failed。"""
    rid = insert_call(conn)
    fails(conn, "UPDATE model_calls SET status='outcome_unknown', finished_at=now() "
                "WHERE request_id=%s", (rid,), "unknown_needs_reason")

    ok(conn, "UPDATE model_calls SET status='outcome_unknown', finished_at=now(), "
             "error_class='read_timeout' WHERE request_id=%s", (rid,))
    assert conn.execute("SELECT status FROM model_calls WHERE request_id=%s",
                        (rid,)).fetchone()[0] == "outcome_unknown"


def test_in_flight_cannot_have_finished_at(conn):
    fails(conn, "INSERT INTO model_calls (request_id, provider, model, status, actor, finished_at) "
                "VALUES (%s,'deepseek','deepseek-flash','in_flight','test',now())",
          (new_request_id(),), "in_flight_has_no_finish")


def test_cost_basis_only_allows_estimate(conn):
    """费用只能是估算：出现 actual 之类的口径直接拒绝。"""
    fails(conn, "INSERT INTO model_calls (request_id, provider, model, status, actor, cost_basis) "
                "VALUES (%s,'deepseek','deepseek-flash','in_flight','test','actual')",
          (new_request_id(),), "cost_basis")


def test_idempotency_key_is_unique_within_scope(conn):
    """Batch 2-A 起唯一性是 (作用域, 键)，不再是全局字符串。"""
    fp = "a" * 64
    insert_call(conn, idempotency_key="same-key", idempotency_scope="actor#scope",
                request_fingerprint=fp)
    fails(conn, """INSERT INTO model_calls (request_id, provider, model, status, actor,
                    idempotency_key, idempotency_scope, request_fingerprint)
                    VALUES (%s,'deepseek','deepseek-flash','in_flight','test',
                    'same-key','actor#scope',%s)""",
          (new_request_id(), fp), "idempotency_scoped_unique")
    # 不同作用域可以复用同一个键
    ok(conn, """INSERT INTO model_calls (request_id, provider, model, status, actor,
              idempotency_key, idempotency_scope, request_fingerprint)
              VALUES (%s,'deepseek','deepseek-flash','in_flight','test',
              'same-key','other#scope',%s)""", (new_request_id(), fp))


def test_idempotency_fields_must_be_together(conn):
    """键、作用域、指纹必须同时存在或同时为空。"""
    fails(conn, "INSERT INTO model_calls (request_id, provider, model, status, actor, idempotency_key) "
                "VALUES (%s,'deepseek','deepseek-flash','in_flight','test','only-key')",
          (new_request_id(),), "idempotency_fields_together")


# ---------------------------------------------------------------- 物理尝试

def test_attempts_are_append_only(conn):
    rid = insert_call(conn)
    ok(conn, "INSERT INTO model_attempts (request_id, attempt_no, status, http_status) "
             "VALUES (%s, 1, 'failed', 503)", (rid,))
    fails(conn, "UPDATE model_attempts SET status='success' WHERE request_id=%s", (rid,),
          "追加型表")
    fails(conn, "DELETE FROM model_attempts WHERE request_id=%s", (rid,), "禁止物理删除")


def test_unknown_attempt_requires_reason(conn):
    rid = insert_call(conn)
    fails(conn, "INSERT INTO model_attempts (request_id, attempt_no, status) "
                "VALUES (%s, 1, 'unknown')", (rid,), "unknown_attempt_needs_reason")


def test_attempt_number_is_unique(conn):
    rid = insert_call(conn)
    ok(conn, "INSERT INTO model_attempts (request_id, attempt_no, status) VALUES (%s,1,'success')",
       (rid,))
    fails(conn, "INSERT INTO model_attempts (request_id, attempt_no, status) VALUES (%s,1,'failed')",
          (rid,), "attempt_unique")


# ---------------------------------------------------------------- Prompt Registry

def _prompt_key(conn, key="researcher.extract"):
    ok(conn, "INSERT INTO prompt_keys (key, owner_role, description) VALUES (%s,'researcher','x')",
       (key,))
    return key


def _prompt_version(conn, key, version=1, status="draft", params=None):
    body = "第 %d 版正文" % version
    return ok(conn, """INSERT INTO prompt_versions
        (prompt_key, version, body, body_sha256, variables, params, status, changelog, created_by)
        VALUES (%s,%s,%s,%s,'["question"]'::jsonb,%s::jsonb,%s,'初始版本','zhuoma')
        RETURNING id""",
              (key, version, body, hashlib.sha256(body.encode()).hexdigest(),
               "{}" if params is None else str(params).replace("'", '"'), status)).fetchone()[0]


def test_prompt_body_is_immutable(conn):
    key = _prompt_key(conn)
    vid = _prompt_version(conn, key)
    fails(conn, "UPDATE prompt_versions SET body='偷偷改掉' WHERE id=%s", (vid,),
          "不可修改")
    fails(conn, "DELETE FROM prompt_versions WHERE id=%s", (vid,), "禁止删除")


def test_prompt_status_can_transition(conn):
    key = _prompt_key(conn)
    vid = _prompt_version(conn, key)
    ok(conn, "UPDATE prompt_versions SET status='active', activated_at=now() WHERE id=%s", (vid,))
    ok(conn, "UPDATE prompt_versions SET status='retired', retired_at=now() WHERE id=%s", (vid,))
    assert conn.execute("SELECT status FROM prompt_versions WHERE id=%s",
                        (vid,)).fetchone()[0] == "retired"


def test_only_one_active_prompt_per_key(conn):
    key = _prompt_key(conn)
    _prompt_version(conn, key, version=1, status="active")
    fails(conn, """INSERT INTO prompt_versions
        (prompt_key, version, body, body_sha256, status, changelog, created_by)
        VALUES (%s, 2, '第二版', %s, 'active', '改了', 'zhuoma')""",
          (key, HEX64), "prompt_one_active_idx")


def test_prompt_rejects_global_thinking_param(conn):
    """决策 6：thinking 按 prompt 配置 —— 但必须显式写在 params 里，
    而当前约束禁止 params 出现 thinking 之外的语义？
    这里断言的是：与决策冲突的默认值写法被拒绝。"""
    key = _prompt_key(conn)
    fails(conn, """INSERT INTO prompt_versions
        (prompt_key, version, body, body_sha256, params, status, changelog, created_by)
        VALUES (%s, 1, '正文', %s, '{"thinking": true}'::jsonb, 'draft', 'x', 'zhuoma')""",
          (key, HEX64), "params_no_thinking_default")


def test_prompt_requires_changelog(conn):
    key = _prompt_key(conn)
    fails(conn, """INSERT INTO prompt_versions
        (prompt_key, version, body, body_sha256, status, changelog, created_by)
        VALUES (%s, 1, '正文', %s, 'draft', '  ', 'zhuoma')""", (key, HEX64), "changelog")


def test_prompt_sha256_format_is_enforced(conn):
    key = _prompt_key(conn)
    fails(conn, """INSERT INTO prompt_versions
        (prompt_key, version, body, body_sha256, status, changelog, created_by)
        VALUES (%s, 1, '正文', 'not-a-hash', 'draft', 'x', 'zhuoma')""", (key,), "body_sha256")


# ---------------------------------------------------------------- 校验结果与原文加密

def _validated(conn, status="quarantine", **kw):
    rid = insert_call(conn)
    finalize(conn, rid) if status != "quarantine" else None
    cols = {
        "request_id": rid,
        "validator_key": "knowledge_extraction",
        "validator_version": "1",
        "status": status,
        "schema_ok": True,
        "violations": "[]",
    }
    cols.update(kw)
    names = list(cols)
    row = ok(conn, "INSERT INTO validated_outputs (%s) VALUES (%s) RETURNING id" % (
        ", ".join(names), ", ".join(["%s"] * len(names))), [cols[n] for n in names]).fetchone()[0]
    return rid, row


def test_raw_response_parts_must_be_complete(conn):
    rid = insert_call(conn)
    fails(conn, """INSERT INTO validated_outputs
        (request_id, validator_key, validator_version, status, schema_ok, raw_ciphertext)
        VALUES (%s,'k','1','quarantine',true,'\\x00'::bytea)""", (rid,), "raw_parts_together")


def test_purge_is_the_only_allowed_update(conn):
    """只允许「清除密文」这一种更新；其他字段一律锁死。"""
    rid, vid = _validated(conn)

    fails(conn, "UPDATE validated_outputs SET status='accepted' WHERE id=%s", (vid,),
          "只允许")
    fails(conn, "UPDATE validated_outputs SET normalized='{}'::jsonb WHERE id=%s", (vid,),
          "只允许")

    ok(conn, "UPDATE validated_outputs SET raw_ciphertext=NULL, raw_nonce=NULL, "
             "raw_purged_at=now() WHERE id=%s", (vid,))
    assert conn.execute("SELECT raw_purged_at IS NOT NULL FROM validated_outputs WHERE id=%s",
                        (vid,)).fetchone()[0] is True


def test_validated_outputs_cannot_be_deleted(conn):
    _, vid = _validated(conn)
    fails(conn, "DELETE FROM validated_outputs WHERE id=%s", (vid,), "禁止删除")


def test_rejected_requires_violations(conn):
    rid = insert_call(conn)
    fails(conn, """INSERT INTO validated_outputs
        (request_id, validator_key, validator_version, status, schema_ok, violations)
        VALUES (%s,'k','1','rejected',false,'[]'::jsonb)""", (rid,), "rejected_needs_violation")


def test_purge_expired_raw_writes_access_log(conn):
    rid = insert_call(conn)
    ok(conn, """INSERT INTO validated_outputs
        (request_id, validator_key, validator_version, status, schema_ok,
         raw_ciphertext, raw_nonce, raw_key_id, raw_expires_at)
        VALUES (%s,'k','1','quarantine',true,'\\x0102'::bytea,
                '\\x000000000000000000000000'::bytea,'k1', now() - interval '1 day')""", (rid,))

    purged = conn.execute("SELECT purge_expired_raw('test')").fetchone()[0]
    assert purged >= 1
    row = conn.execute("SELECT raw_ciphertext IS NULL, raw_purged_at IS NOT NULL "
                       "FROM validated_outputs WHERE request_id=%s", (rid,)).fetchone()
    assert row == (True, True)
    logged = conn.execute("SELECT count(*) FROM raw_response_access_log "
                          "WHERE request_id=%s AND action='purge'", (rid,)).fetchone()[0]
    assert logged == 1


# ---------------------------------------------------------------- 预算

def _budget_rows(conn, scope="default"):
    return conn.execute("""SELECT period_kind, cap_usd, reserved_usd, spent_usd
                           FROM budget_periods WHERE scope=%s ORDER BY period_kind""",
                        (scope,)).fetchall()


def test_reserve_settle_flow(conn):
    day, month = "2026-12-03", "2026-12-01"
    res = conn.execute("SELECT * FROM reserve_budget('default', %s::date, %s::date, 10, 100, 1.5)",
                       (day, month)).fetchone()
    day_res, month_res = res
    rows = dict((r[0], r) for r in _budget_rows(conn))
    assert float(rows["day"][2]) == 1.5      # reserved
    assert float(rows["day"][3]) == 0.0      # spent

    conn.execute("SELECT settle_budget(%s, 1.2)", (day_res,))
    conn.execute("SELECT settle_budget(%s, 1.2)", (month_res,))
    rows = dict((r[0], r) for r in _budget_rows(conn))
    assert float(rows["day"][2]) == 0.0      # 预留释放
    assert float(rows["day"][3]) == 1.2      # 实际花费（估算）


def test_reserve_blocks_when_over_cap(conn):
    conn.execute("SELECT * FROM reserve_budget('default', DATE '2026-12-04', DATE '2026-12-01', "
                 "10, 100, 9)")
    fails(conn, "SELECT * FROM reserve_budget('default', DATE '2026-12-04', DATE '2026-12-01', "
                "10, 100, 5)", (), "budget_exceeded")


def test_double_settle_is_rejected(conn):
    res = conn.execute("SELECT * FROM reserve_budget('default', DATE '2026-12-05', "
                       "DATE '2026-12-01', 10, 100, 1)").fetchone()
    conn.execute("SELECT settle_budget(%s, 1.0)", (res[0],))
    fails(conn, "SELECT settle_budget(%s, 1.0)", (res[0],), "不能重复结算")


def test_release_returns_the_money(conn):
    res = conn.execute("SELECT * FROM reserve_budget('default', DATE '2026-12-06', "
                       "DATE '2026-12-01', 10, 100, 3)").fetchone()
    conn.execute("SELECT release_budget(%s)", (res[0],))
    conn.execute("SELECT release_budget(%s)", (res[1],))
    rows = dict((r[0], r) for r in _budget_rows(conn))
    assert float(rows["day"][2]) == 0.0
    assert float(rows["day"][3]) == 0.0
    fails(conn, "SELECT settle_budget(%s, 1)", (res[0],), "不能重复结算")


def test_concurrent_reserve_only_one_wins(pg_env):
    """并发安全的预算预留：两个连接抢同一个上限，只能成一个。

    这一条是审批要求 4 的直接验证 —— 用真实的多连接并发，不是模拟。
    """
    import psycopg

    settings = pg_env["settings"]
    # 每次用独立 scope：预留记录本身禁止删除（这条约束是对的），所以不复用
    scope = "concurrency-%s" % uuid.uuid4().hex[:8]
    day, month = "2026-12-07", "2026-12-01"
    outcomes = []
    barrier = threading.Barrier(2)

    def worker():
        from dbtest import open_guarded
        conn = open_guarded(settings, pg_env["pgdata"], autocommit=False)
        try:
            barrier.wait(timeout=5)
            try:
                with conn.transaction():
                    conn.execute("SELECT * FROM reserve_budget(%s, %s::date, %s::date, 10, 100, 6)",
                                 (scope, day, month))
                outcomes.append("ok")
            except psycopg.Error as exc:
                outcomes.append("rejected" if "budget_exceeded" in str(exc) else "error")
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert sorted(outcomes) == ["ok", "rejected"], "并发预留结果：%s" % outcomes
    # 不清理：budget_reservations 禁止删除（见 migration 011），
    # 每个 scope 独立，留着也不影响其它用例


# ---------------------------------------------------------------- AI 永不自动审核

def test_ai_knowledge_cannot_be_approved(conn):
    sid = make_source(conn)
    fails(conn, """INSERT INTO knowledge_units
        (kind, statement, source_id, locator, source_quality, freshness, evidence_status,
         provenance, review_state, reviewed_by, reviewed_at)
        VALUES ('theory','AI 抽取的卡',%s,'p.10','academic_book','long_term',
                'single_source','ai','approved','zhuoma', now())""",
          # 015 起文案变更：AI 知识不能"以已审核状态创建"
          (sid,), "AI 生成的知识")


def test_ai_knowledge_can_be_draft(conn):
    sid = make_source(conn)
    ok(conn, """INSERT INTO knowledge_units
        (kind, statement, source_id, locator, source_quality, freshness, evidence_status,
         provenance, review_state)
        VALUES ('theory','AI 抽取待审',%s,'p.11','academic_book','long_term',
                'single_source','ai','ai_extracted')""", (sid,))
    assert conn.execute("SELECT count(*) FROM knowledge_units WHERE provenance='ai'"
                        ).fetchone()[0] == 1
