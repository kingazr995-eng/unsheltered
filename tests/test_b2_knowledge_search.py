"""G2-B-B2-5：只读知识检索与证据回溯测试（临时数据库）。"""
from __future__ import annotations

import pytest

from unsheltered.services import knowledge_search as ks


def _seed(conn):
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language)
                          VALUES ('report','B2 search source',2024,'en') RETURNING id""").fetchone()[0]
    sfid = conn.execute("""INSERT INTO source_files
        (source_id,sha256,size_bytes,mime,storage_path)
        VALUES (%s,%s,10,'application/pdf','/tmp/b2-search.pdf') RETURNING id""",
        (sid, "c" * 64)).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,
         page_count,status,language)
        VALUES (%s,%s,%s,1,true,'manual','manual',1,'pending','en') RETURNING id""",
        (sid, sfid, "c" * 64)).fetchone()[0]

    bodies = {
        "c1": "When analyzing the temporal dimension, we find that over time the percentage of videos watched till the end is stable.",
        "c2": "the average number of viewed videos starts at 107.31 videos per day, while after 80 days, it is consistently over 200 videos per day",
        "c3": "TikTok participants are less likely to watch until the end videos from followings",
        "c4": "we recruited 347 participants",
        "c5": "We limit the analysis to the first 120 days",
        "c6": "TikTok users tend to pay more attention to recommended videos from accounts they don't follow than those they do.",
        "c7": "Per the EU GDPR, most major digital platforms now provide downloadable personal data packages.",
        "c8": "keeping days when participants are inactive will lead to underestimating the aggregate activity",
        "c9": "First, we split the viewing histories of all participants into equal periods.",
    }
    chunks = {}
    for i, (key, body) in enumerate(bodies.items()):
        chunks[key] = str(conn.execute("""INSERT INTO chunks
            (document_id,ordinal,kind,body,char_start,char_end,page_start,locator)
            VALUES (%s,%s,'paragraph',%s,0,%s,%s,%s) RETURNING id""",
            (did, i, body, len(body), i + 1, "p.%d" % (i + 1))).fetchone()[0])

    units = {
        "S1": ("SRC-FACT-B2S1-01", "fact",
               "论文报告：这项研究招募了 347 名参与者；在分析前 120 天的时间维度上，参与者看完视频的比例保持稳定。",
               "When analyzing the temporal dimension, we find that over time the percentage of videos watched till the end is stable.",
               [("c1", "supports"), ("c4", "context"), ("c5", "context")]),
        "S9": ("SRC-FACT-B2S9-01", "fact",
               "论文报告：这项研究招募了 347 名参与者；在分析前 120 天的数据中，人均每日观看视频数从 107.31 开始，80 天后持续超过 200。",
               "the average number of viewed videos starts at 107.31 videos per day, while after 80 days, it is consistently over 200 videos per day",
               [("c2", "supports"), ("c4", "context"), ("c5", "context")]),
        "S11a": ("SRC-FACT-B2S11-01", "fact",
                 "论文发现：这项研究招募了 347 名参与者；在分析前 120 天中，TikTok 参与者对来自已关注账号的视频，比来自非关注账号的视频更不可能看完至结束。",
                 "TikTok participants are less likely to watch until the end videos from followings",
                 [("c3", "supports"), ("c4", "context"), ("c5", "context"), ("c6", "context")]),
        "S2": ("SRC-FACT-B2S2-01", "fact",
               "论文指出：在欧盟 GDPR 下，多数大型数字平台向用户提供可下载的个人数据包。",
               "Per the EU GDPR, most major digital platforms now provide downloadable personal data packages.",
               [("c7", "supports")]),
        "S8": ("SRC-OPINION-B2S8-01", "opinion",
               "作者认为：保留参与者不活跃的日期会低估总体活跃度（方法学判断）。",
               "keeping days when participants are inactive will lead to underestimating the aggregate activity",
               [("c8", "supports")]),
        "S7": ("SRC-METHOD-B2S7-01", "method",
               "方法：将每位参与者的观看历史按天切分为等长时间段。",
               "First, we split the viewing histories of all participants into equal periods.",
               [("c9", "supports")]),
    }
    ids = {}
    for key, (code, kind, statement, quote, evs) in units.items():
        primary_loc = "p.%d" % (list(bodies).index(evs[0][0]) + 1)
        uid = conn.execute("""INSERT INTO knowledge_units
            (code,kind,statement,source_id,locator,quote,source_quality,freshness,
             evidence_status,provenance,review_state)
            VALUES (%s,%s,%s,%s,%s,%s,'primary','period','single_source','imported','ai_extracted')
            RETURNING id""", (code, kind, statement, sid, primary_loc, quote)).fetchone()[0]
        ids[code] = str(uid)
        for ckey, stance in evs:
            conn.execute("""INSERT INTO knowledge_evidence
                (knowledge_unit_id,chunk_id,stance,locator,quote)
                VALUES (%s,%s,%s,%s,%s)""",
                (uid, chunks[ckey], stance, "p.%d" % (list(bodies).index(ckey) + 1), bodies[ckey]))
    # 用于 evidence_unavailable 的边界记录：unit 存在但没有 evidence
    conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,
         evidence_status,provenance,review_state)
        VALUES ('EDGE-NOEV','fact','没有证据的边界记录',%s,'p.1',NULL,'primary','period','single_source','imported','ai_extracted')""",
        (sid,))
    # 用于 evidence_unavailable 的边界记录：证据无法匹配 chunk 正文/locator
    bad_uid = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,
         evidence_status,provenance,review_state)
        VALUES ('EDGE-BADQ','fact','证据损坏的边界记录',%s,'p.1','wrong quote','primary','period','single_source','imported','ai_extracted') RETURNING id""",
        (sid,)).fetchone()[0]
    conn.execute("""INSERT INTO knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote)
        VALUES (%s,%s,'supports','p.99','wrong quote')""", (bad_uid, chunks["c1"]))
    return {"sid": sid, "did": did, "chunks": chunks, "ids": ids}


def test_search_exact_code(conn):
    data = _seed(conn)
    r = ks.search_knowledge(conn, code="SRC-FACT-B2S11-01")
    assert r["status"] == "ok"
    assert r["count"] == 1
    assert r["records"][0]["evidence_count"] == 4
    assert r["records"][0]["supports_count"] == 1
    assert r["records"][0]["context_count"] == 3


def test_search_fact_opinion_method(conn):
    _seed(conn)
    for kind in ("fact", "opinion", "method"):
        r = ks.search_knowledge(conn, kind=kind)
        assert r["status"] == "ok"
        expected = conn.execute(
            "select count(*) from knowledge_units where kind=%s and deleted_at is null",
            (kind,)).fetchone()[0]
        assert r["count"] == expected
        assert all(x["kind"] == kind for x in r["records"])


def test_search_keywords_and_combination(conn):
    _seed(conn)
    r = ks.search_knowledge(conn, query="GDPR")
    assert r["count"] == 1 and r["records"][0]["code"] == "SRC-FACT-B2S2-01"
    r = ks.search_knowledge(conn, query="观看历史")
    assert r["count"] == 1 and r["records"][0]["code"] == "SRC-METHOD-B2S7-01"
    r = ks.search_knowledge(conn, query="已关注账号")
    assert r["count"] == 1 and r["records"][0]["code"] == "SRC-FACT-B2S11-01"
    r = ks.search_knowledge(conn, kind="fact", query="347")
    assert r["status"] == "ok"
    assert r["count"] >= 1
    assert all(x["kind"] == "fact" for x in r["records"])


def test_get_full_evidence_s1(conn):
    _seed(conn)
    r = ks.get_knowledge(conn, "SRC-FACT-B2S1-01")
    assert r["status"] == "ok"
    assert r["evidence_count"] == 3
    assert r["supports_count"] == 1 and r["context_count"] == 2
    assert {e["stance"] for e in r["evidence"]} == {"supports", "context"}
    for e in r["evidence"]:
        assert e["chunk"] is not None
        assert e["document"] is not None
        assert e["source"] is not None
        assert e["quote"] in e["chunk"]["body"]
        assert e["locator"] == e["chunk"]["locator"]
        assert e["source"]["id"] == r["unit"]["source_id"]


def test_get_full_evidence_s9_s11a(conn):
    _seed(conn)
    for code, n in (("SRC-FACT-B2S9-01", 3), ("SRC-FACT-B2S11-01", 4)):
        r = ks.get_knowledge(conn, code)
        assert r["status"] == "ok"
        assert r["evidence_count"] == n
        assert len(r["evidence"]) == n
        assert all(e["quote"] in e["chunk"]["body"] for e in r["evidence"])
        assert all(e["locator"] == e["chunk"]["locator"] for e in r["evidence"])


def test_not_found_and_invalid(conn):
    _seed(conn)
    assert ks.search_knowledge(conn, code="NOPE") == {"status": "not_found", "count": 0, "records": []}
    assert ks.search_knowledge(conn, query="no-such-topic") == {"status": "not_found", "count": 0, "records": []}
    assert ks.get_knowledge(conn, "NOPE")["status"] == "not_found"
    assert ks.search_knowledge(conn)["status"] == "invalid_query"
    assert ks.search_knowledge(conn, query="   ")["status"] == "invalid_query"
    assert ks.search_knowledge(conn, kind="bogus")["status"] == "invalid_query"
    assert ks.search_knowledge(conn, limit=0)["status"] == "invalid_query"
    assert ks.search_knowledge(conn, limit=101)["status"] == "invalid_query"
    assert ks.get_knowledge(conn, "  ")["status"] == "invalid_query"


def test_evidence_unavailable(conn):
    _seed(conn)
    r = ks.get_knowledge(conn, "EDGE-NOEV")
    assert r["status"] == "evidence_unavailable"
    assert r["problems"] == ["no_evidence"]
    bad = ks.get_knowledge(conn, "EDGE-BADQ")
    assert bad["status"] == "evidence_unavailable"
    assert any(p.startswith("quote_not_in_chunk:") for p in bad["problems"])
    assert any(p.startswith("locator_mismatch:") for p in bad["problems"])


def test_search_is_read_only(conn):
    _seed(conn)
    before = tuple(conn.execute("select count(*) from knowledge_units").fetchone()
                  + conn.execute("select count(*) from knowledge_evidence").fetchone())
    ks.search_knowledge(conn, kind="fact")
    ks.get_knowledge(conn, "SRC-FACT-B2S11-01")
    after = tuple(conn.execute("select count(*) from knowledge_units").fetchone()
                  + conn.execute("select count(*) from knowledge_evidence").fetchone())
    assert before == after
