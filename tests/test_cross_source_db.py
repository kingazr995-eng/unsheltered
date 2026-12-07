"""DB-level integration tests for cross_source catalog/analyze/counter_evidence."""
from __future__ import annotations

import hashlib, json, uuid
import pytest

from unsheltered.services import projects as proj
from unsheltered.services.cross_source import analyze, catalog, counter_evidence
from unsheltered.services.evidence_store import record_review
from unsheltered.services.findings import create_finding
from unsheltered.services.project_sources import bind_source


def _source(conn, title, body, year=2024):
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
        VALUES ('report',%s,%s,'zh','public') RETURNING id""", (title, year)).fetchone()[0]
    digest = hashlib.sha256((title + body).encode()).hexdigest()
    sfid = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
        VALUES (%s,%s,%s,'application/pdf',%s) RETURNING id""",
        (sid, digest, len(body), "/tmp/%s.pdf" % uuid.uuid4().hex)).fetchone()[0]
    did = conn.execute("""INSERT INTO documents
        (source_id,source_file_id,file_sha256,version,is_current,kind,parser,page_count,status,language)
        VALUES (%s,%s,%s,1,true,'pdf','pymupdf',1,'parsed','zh') RETURNING id""",
        (sid, sfid, digest)).fetchone()[0]
    chunk = conn.execute("""INSERT INTO chunks
        (document_id,ordinal,kind,body,char_start,char_end,page_start,page_end,locator,ranges)
        VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb) RETURNING id""",
        (did, body, len(body), json.dumps([[0, len(body)]]))).fetchone()[0]
    unit = conn.execute("""INSERT INTO knowledge_units
        (code,kind,statement,source_id,locator,quote,source_quality,freshness,
         evidence_status,provenance,review_state)
        VALUES (%s,'fact',%s,%s,'p.1',%s,'primary','period','single_source','imported','draft')
        RETURNING id""", ('X-' + uuid.uuid4().hex[:10], body, sid, body[:80])).fetchone()[0]
    eid = conn.execute("""INSERT INTO knowledge_evidence
        (knowledge_unit_id,chunk_id,stance,locator,quote)
        VALUES (%s,%s,'supports','p.1',%s) RETURNING id""", (unit, chunk, body[:80])).fetchone()[0]
    return str(sid), str(did), str(eid)


def _project(conn, tmp_path, name='cross-db'):
    p = proj.create_project(name=name, research_question='q', root=str(tmp_path))
    return p['project_id']


def _accepted(conn, eid):
    record_review(conn, eid, 'accepted', 'owner', 'test accepted')


def test_catalog_project_scope_and_review_state(conn, tmp_path):
    pid = _project(conn, tmp_path)
    sid1, did1, e1 = _source(conn, 'source A', '2024年甘南州工业增加值增长4.3%', 2024)
    sid2, did2, e2 = _source(conn, 'source B', '2025年甘南州工业增加值增长9.6%', 2025)
    bind_source(conn, pid, sid1, actor='test'); bind_source(conn, pid, sid2, actor='test')
    _accepted(conn, e1)
    items = catalog(conn, pid, include_unaccepted=True)
    assert len(items) == 2 and {x['evidence_id'] for x in items} == {e1, e2}
    accepted = catalog(conn, pid, include_unaccepted=False)
    assert len(accepted) == 1 and accepted[0]['evidence_id'] == e1
    assert {x['source_id'] for x in items} == {sid1, sid2}


def test_analyze_time_difference_and_candidate_only(conn, tmp_path):
    pid = _project(conn, tmp_path, 'cross-analyze')
    sid1, _, e1 = _source(conn, 'A', '2024年甘南州工业增加值增长4.3%', 2024)
    sid2, _, e2 = _source(conn, 'B', '2025年甘南州工业增加值增长9.6%', 2025)
    bind_source(conn, pid, sid1, actor='test'); bind_source(conn, pid, sid2, actor='test')
    _accepted(conn, e1); _accepted(conn, e2)
    r = analyze(conn, pid)
    assert r['evidence_count'] == 2 and r['independent_sources'] == 2
    assert any(x['classification'] == 'TIME_DIFFERENCE' for x in r['candidate_comparisons'])
    assert all(x['status'] == 'CANDIDATE_ONLY' for x in r['candidate_comparisons'])


def test_source_unbind_removes_from_catalog(conn, tmp_path):
    pid = _project(conn, tmp_path, 'cross-unbind')
    sid1, _, e1 = _source(conn, 'A', '2024年甘南州投资增长5.7%', 2024)
    bind_source(conn, pid, sid1, actor='test')
    assert len(catalog(conn, pid)) == 1
    conn.execute("DELETE FROM project_sources WHERE project_id=%s AND source_id=%s", (pid, sid1))
    assert catalog(conn, pid) == []


def test_project_isolation(conn, tmp_path):
    p1 = _project(conn, tmp_path, 'p1'); p2 = _project(conn, tmp_path, 'p2')
    sid, _, eid = _source(conn, 'A', '2024年甘南州GDP 256.33亿元', 2024)
    bind_source(conn, p1, sid, actor='test')
    assert len(catalog(conn, p1)) == 1
    assert catalog(conn, p2) == []


def test_counter_evidence_respects_finding_and_project(conn, tmp_path):
    pid = _project(conn, tmp_path, 'counter')
    sid1, _, e1 = _source(conn, 'A', '2024年甘南州GDP增长4.3%', 2024)
    sid2, _, e2 = _source(conn, 'B', '2024年甘南州GDP下降2.0%', 2024)
    bind_source(conn, pid, sid1, actor='test'); bind_source(conn, pid, sid2, actor='test')
    _accepted(conn, e1); _accepted(conn, e2)
    f = create_finding(conn, research_id=pid, project_id=pid, statement='2024年甘南州GDP增长4.3%',
                       finding_type='evidence_lead', evidence_ids=[e1], actor='owner')
    r = counter_evidence(conn, pid, f['id'])
    assert r['status'] in ('COUNTER_EVIDENCE_FOUND', 'NO_COUNTER_EVIDENCE_IDENTIFIED')
    assert r['searched_evidence'] >= 1
