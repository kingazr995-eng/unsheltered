"""G2-B-B2-6：只读知识证据简报测试（临时数据库）。"""
from __future__ import annotations

from unsheltered.services import knowledge_brief as kb


def _seed(conn):
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language)
        VALUES ('report','B2 brief source',2024,'en') RETURNING id""").fetchone()[0]
    sfid = conn.execute("""INSERT INTO source_files
        (source_id,sha256,size_bytes,mime,storage_path)
        VALUES (%s,%s,10,'application/pdf','/tmp/b2-brief.pdf') RETURNING id""",
        (sid, "e" * 64)).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,
         page_count,status,language)
        VALUES (%s,%s,%s,1,true,'manual','manual',1,'pending','en') RETURNING id""",
        (sid, sfid, "e" * 64)).fetchone()[0]
    bodies = {
        "c1": "When analyzing the temporal dimension, we find that over time the percentage of videos watched till the end is stable.",
        "c2": "the average number of viewed videos starts at 107.31 videos per day, while after 80 days, it is consistently over 200 videos per day",
        "c3": "TikTok participants are less likely to watch until the end videos from followings",
        "c4": "we recruited 347 participants",
        "c5": "We limit the analysis to the first 120 days",
        "c6": "TikTok users tend to pay more attention to recommended videos from accounts they don't follow than those they do.",
        "c7": "TikTok is limiting the prevalence of videos from following accounts in its recommendations.",
        "c8": "First, we split the viewing histories of all participants into equal periods.",
    }
    chunks = {}
    for i, (key, body) in enumerate(bodies.items()):
        chunks[key] = str(conn.execute("""INSERT INTO chunks
            (document_id,ordinal,kind,body,char_start,char_end,page_start,locator)
            VALUES (%s,%s,'paragraph',%s,0,%s,%s,%s) RETURNING id""",
            (did, i, body, len(body), i + 1, "p.%d" % (i + 1))).fetchone()[0])

    units = [
        ("SRC-FACT-B2S1-01", "fact",
         "论文报告：这项研究招募了 347 名参与者；在分析前 120 天的时间维度上，参与者看完视频的比例保持稳定。",
         "When analyzing the temporal dimension, we find that over time the percentage of videos watched till the end is stable.",
         [("c1", "supports"), ("c4", "context"), ("c5", "context")]),
        ("SRC-FACT-B2S9-01", "fact",
         "论文报告：这项研究招募了 347 名参与者；在分析前 120 天的数据中，人均每日观看视频数从 107.31 开始，80 天后持续超过 200。",
         "the average number of viewed videos starts at 107.31 videos per day, while after 80 days, it is consistently over 200 videos per day",
         [("c2", "supports"), ("c4", "context"), ("c5", "context")]),
        ("SRC-FACT-B2S11-01", "fact",
         "论文发现：这项研究招募了 347 名参与者；在分析前 120 天中，TikTok 参与者对来自已关注账号的视频，比来自非关注账号的视频更不可能看完至结束。",
         "TikTok participants are less likely to watch until the end videos from followings",
         [("c3", "supports"), ("c4", "context"), ("c5", "context"), ("c6", "context")]),
        ("SRC-OPINION-B2S11-02", "opinion",
         "作者解释：TikTok 在推荐中限制了来自已关注账号的视频比例。",
         "TikTok is limiting the prevalence of videos from following accounts in its recommendations.",
         [("c7", "supports")]),
        ("SRC-METHOD-B2S7-01", "method",
         "方法：将每位参与者的观看历史按天切分为等长时间段。",
         "First, we split the viewing histories of all participants into equal periods.",
         [("c8", "supports")]),
    ]
    for code, kind, statement, quote, evs in units:
        loc = "p.%d" % (list(bodies).index(evs[0][0]) + 1)
        uid = conn.execute("""INSERT INTO knowledge_units
            (code,kind,statement,source_id,locator,quote,source_quality,freshness,
             evidence_status,provenance,review_state)
            VALUES (%s,%s,%s,%s,%s,%s,'primary','period','single_source','imported','ai_extracted')
            RETURNING id""", (code, kind, statement, sid, loc, quote)).fetchone()[0]
        for ckey, stance in evs:
            conn.execute("""INSERT INTO knowledge_evidence
                (knowledge_unit_id,chunk_id,stance,locator,quote)
                VALUES (%s,%s,%s,%s,%s)""",
                (uid, chunks[ckey], stance, "p.%d" % (list(bodies).index(ckey) + 1), bodies[ckey]))
    conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,
         evidence_status,provenance,review_state)
        VALUES ('EDGE-NOEV','fact','没有证据的边界记录',%s,'p.1',NULL,'primary','period','single_source','imported','ai_extracted')""",
        (sid,))
    return {"sid": sid, "did": did}


def test_brief_for_follow_accounts(conn):
    _seed(conn)
    b = kb.build_knowledge_brief(conn, query="已关注账号")
    assert b["status"] == "ok"
    assert b["summary"]["unit_count"] == 2
    assert b["summary"]["evidence_total"] == 5
    assert b["summary"]["supports_total"] == 2
    assert b["summary"]["context_total"] == 3
    assert b["summary"]["source_count"] == 1
    assert all(f["review_state"] == "ai_extracted" for f in b["findings"])
    assert all("unreviewed" in f["cautions"] for f in b["findings"])
    for f in b["findings"]:
        for ev in f["evidence"]:
            assert ev["quote"]
            assert ev["locator"].startswith("p.")
            assert ev["page_start"] is not None
            assert ev["source_title"] == "B2 brief source"
    assert any("待人工复核" in x for x in b["limitations"])


def test_brief_for_347_and_boundaries(conn):
    _seed(conn)
    b = kb.build_knowledge_brief(conn, query="347")
    assert b["status"] == "ok"
    assert b["summary"]["unit_count"] == 3
    assert b["summary"]["supports_total"] == 3
    statements = "\n".join(f["statement"] for f in b["findings"])
    assert "招募了 347 名参与者" in statements
    assert "前 120 天" in statements or "分析前 120 天" in statements
    assert "比来自非关注账号的视频" in statements
    assert any("单一来源" in x for x in b["limitations"])


def test_brief_kind_filter(conn):
    _seed(conn)
    b = kb.build_knowledge_brief(conn, kind="method")
    assert b["status"] == "ok"
    assert b["summary"]["unit_count"] == 1
    assert b["findings"][0]["code"] == "SRC-METHOD-B2S7-01"
    assert b["findings"][0]["evidence"][0]["quote"].startswith("First, we split")


def test_brief_not_found_and_invalid(conn):
    _seed(conn)
    assert kb.build_knowledge_brief(conn, query="量子纠缠")["status"] == "not_found"
    assert kb.build_knowledge_brief(conn, code="NOPE")["status"] == "not_found"
    assert kb.build_knowledge_brief(conn)["status"] == "invalid_query"
    assert kb.build_knowledge_brief(conn, kind="bogus")["status"] == "invalid_query"


def test_brief_does_not_hide_evidence_unavailable(conn):
    _seed(conn)
    b = kb.build_knowledge_brief(conn, code="EDGE-NOEV")
    assert b["status"] == "evidence_unavailable"
    assert b["summary"]["problems"] == ["EDGE-NOEV:no_evidence"]
    assert len(b["findings"]) == 1
    assert b["findings"][0]["cautions"] == ["evidence_unavailable"]


def test_brief_is_read_only(conn):
    _seed(conn)
    before = (conn.execute("select count(*) from knowledge_units").fetchone()[0],
              conn.execute("select count(*) from knowledge_evidence").fetchone()[0])
    kb.build_knowledge_brief(conn, query="347")
    after = (conn.execute("select count(*) from knowledge_units").fetchone()[0],
             conn.execute("select count(*) from knowledge_evidence").fetchone()[0])
    assert before == after
