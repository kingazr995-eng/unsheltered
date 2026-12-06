"""检索的项目边界：search_all 传入 source_ids 时不得返回其他项目的资料。"""
from __future__ import annotations

import hashlib
import json

from unsheltered.services.search import search_all


def _source(conn, title, text):
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
                          VALUES ('report',%s,2024,'zh','public') RETURNING id""",
                       (title,)).fetchone()[0]
    digest = hashlib.sha256(text.encode()).hexdigest()
    sf = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                         VALUES (%s,%s,%s,'text/plain','/tmp/scope.txt') RETURNING id""",
                      (sid, digest, len(text))).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
        VALUES (%s,%s,%s,1,true,'manual','manual',1,'parsed','zh') RETURNING id""",
        (sid, sf, digest)).fetchone()[0]
    conn.execute("""INSERT INTO chunks (document_id,ordinal,kind,body,char_start,char_end,
                    page_start,page_end,locator,ranges)
                    VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb)""",
                 (did, text, len(text), json.dumps([[0, len(text)]])))
    conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,evidence_status,provenance)
        VALUES (%s,'fact',%s,%s,'p.1',%s,'primary','period','single_source','human')""",
        ("SCOPE-" + digest[:10], text, sid, text))
    return str(sid)


def test_search_all_respects_source_scope(conn):
    sid_a = _source(conn, "项目 A 来源", "项目A专属：苹果产量为1200吨。")
    sid_b = _source(conn, "项目 B 来源", "项目B专属：苹果价格在2024年上涨。")
    scoped = search_all(conn, "苹果", limit=20, source_ids=[sid_a])
    assert scoped["chunks"], "项目 A 内应检索到自己的 chunk"
    assert all(c["source_id"] == sid_a for c in scoped["chunks"])
    assert all(r.get("code") != "SCOPE-" + hashlib.sha256(
        "项目B专属：苹果价格在2024年上涨。".encode()).hexdigest()[:10]
        for r in scoped["knowledge"])
    # 不传 scope 时保留旧的全局检索行为（管理员页面用）
    all_hits = search_all(conn, "苹果", limit=50)
    assert {c["source_id"] for c in all_hits["chunks"]} >= {sid_a, sid_b}
