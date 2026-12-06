"""Evidence span classification/repair added for productization closeout."""
from __future__ import annotations

from unsheltered.services import projects as proj
from unsheltered.services.evidence_integrity import classify_evidence, repair_spans
from unsheltered.services.project_sources import bind_source
from test_b2_knowledge_brief import _seed


def _project(tmp_path):
    return proj.create_project(name="ev-int", research_question="evidence", root=str(tmp_path))


def test_classify_and_repair_quote_only(conn, tmp_path):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    body = "2024年甲县苹果产量为1200吨。"
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language)
                          VALUES ('report','span-source',2024,'zh') RETURNING id""").fetchone()[0]
    sf = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                         VALUES (%s,%s,%s,'text/plain','/tmp/span.txt') RETURNING id""",
                      (sid, "a"*64, len(body))).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
        VALUES (%s,%s,%s,1,true,'manual','manual',1,'parsed','zh') RETURNING id""",
        (sid, sf, "a"*64)).fetchone()[0]
    cid = conn.execute("""INSERT INTO chunks
        (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
        VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb) RETURNING id""",
        (did, body, len(body), f"[[0,{len(body)}]]")).fetchone()[0]
    uid = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,evidence_status,provenance)
        VALUES ('SPAN-1','fact',%s,%s,'p.1',%s,'primary','period','single_source','human') RETURNING id""",
        (body, sid, body)).fetchone()[0]
    conn.execute("""INSERT INTO knowledge_evidence (knowledge_unit_id,chunk_id,stance,locator,quote)
                    VALUES (%s,%s,'supports','p.1',%s)""", (uid, cid, body))
    bind_source(conn, p["project_id"], str(sid), actor="test")
    before = classify_evidence(conn, p["project_id"])
    assert before["total"] >= 1 and before["counts"]["precise"] == 0
    assert before["counts"]["quote_only"] >= 1
    dry = repair_spans(conn, p["project_id"], dry_run=True)
    candidates = [x for x in dry["would_ids"]]
    assert candidates
    out = repair_spans(conn, p["project_id"], dry_run=False)
    assert out["repaired"] >= 1
    after = classify_evidence(conn, p["project_id"])
    assert after["counts"]["precise"] >= before["counts"]["precise"] + 1
    assert repair_spans(conn, p["project_id"], dry_run=False)["repaired"] == 0


def test_unverifiable_and_stale_are_not_repaired(conn, tmp_path):
    seed = _seed(conn)
    p = _project(tmp_path)
    bind_source(conn, p["project_id"], str(seed["sid"]), actor="test")
    chunk = conn.execute("SELECT id FROM chunks WHERE document_id=%s LIMIT 1",
                         (seed["did"],)).fetchone()[0]
    unit_id = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,
         evidence_status,provenance)
        VALUES ('BAD-SPAN','fact','bad span',%s,'p.1','THIS QUOTE DOES NOT EXIST',
                'primary','period','single_source','human') RETURNING id""",
        (seed["sid"],)).fetchone()[0]
    conn.execute("""INSERT INTO knowledge_evidence (knowledge_unit_id,chunk_id,stance,locator,quote)
                    VALUES (%s,%s,'supports','p.1','THIS QUOTE DOES NOT EXIST')""",
                 (unit_id, chunk))
    bad = conn.execute("SELECT id FROM knowledge_evidence WHERE quote='THIS QUOTE DOES NOT EXIST'").fetchone()[0]
    item = [x for x in classify_evidence(conn, p["project_id"])["items"] if x["evidence_id"] == str(bad)][0]
    assert item["class"] == "unverifiable_quote"
    out = repair_spans(conn, p["project_id"], dry_run=False)
    assert str(bad) not in out["would_ids"]
    conn.execute("UPDATE documents SET is_current=false WHERE id=%s", (seed["did"],))
    item2 = [x for x in classify_evidence(conn, p["project_id"])["items"] if x["evidence_id"] == str(bad)][0]
    assert item2["class"] == "stale_document"
    assert repair_spans(conn, p["project_id"], dry_run=False)["repaired"] == 0
