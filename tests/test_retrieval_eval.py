"""Fixed retrieval evaluation: lexical vs vector vs hybrid, actual model."""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path

from unsheltered.services import projects as proj
from unsheltered.services.embeddings import hybrid_search, sync_project_embeddings, vector_search
from unsheltered.services.project_sources import bind_source
from unsheltered.services.search import search_chunks

DATA = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "retrieval_eval.json").read_text(encoding="utf-8"))


def _dcg(rels):
    return sum((2 ** r - 1) / math.log2(i + 2) for i, r in enumerate(rels))


def _ndcg(rels):
    ideal = _dcg(sorted(rels, reverse=True))
    return _dcg(rels) / ideal if ideal else 0.0


def _metrics(ranked_texts, relevant, k=3):
    top = ranked_texts[:k]
    rels = [1 if relevant is not None and t == relevant else 0 for t in top]
    if relevant is None:
        return {"recall@k": 0.0, "precision@k": 1.0 if not top else 0.0,
                "mrr": 0.0, "ndcg@k": 0.0, "top": top}
    recall = 1.0 if relevant in top else 0.0
    precision = sum(rels) / k
    rr = 0.0
    for i, t in enumerate(top, 1):
        if t == relevant:
            rr = 1.0 / i; break
    return {"recall@k": recall, "precision@k": precision, "mrr": rr,
            "ndcg@k": _ndcg(rels), "top": top}


def _seed(conn, tmp_path):
    p = proj.create_project(name="retrieval", research_question="retrieval", root=str(tmp_path))
    texts = []
    for doc in DATA["documents"]:
        digest = hashlib.sha256(doc["id"].encode()).hexdigest()
        sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
                              VALUES ('report',%s,2024,'zh','public') RETURNING id""", (doc["id"],)).fetchone()[0]
        sf = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                             VALUES (%s,%s,10,'text/plain','/tmp/r.txt') RETURNING id""", (sid, digest)).fetchone()[0]
        did = conn.execute("""INSERT INTO documents (source_id,source_file_id,file_sha256,version,is_current,
                              kind,parser,page_count,status,language)
                              VALUES (%s,%s,%s,1,true,'manual','manual',1,'parsed','zh') RETURNING id""",
                           (sid, sf, digest)).fetchone()[0]
        bind_source(conn, p["project_id"], str(sid), actor="test")
        for i, text in enumerate(doc["texts"]):
            conn.execute("""INSERT INTO chunks (document_id,ordinal,kind,body,char_start,char_end,
                            page_start,page_end,locator,ranges,structure_status)
                            VALUES (%s,%s,'paragraph',%s,0,%s,1,1,%s,%s::jsonb,'confirmed')""",
                         (did, i, text, len(text), "p.%d" % (i + 1), json.dumps([[0, len(text)]])))
            texts.append(text)
    return p, texts, str(sid)


def _seed_project_b(conn, tmp_path):
    p = proj.create_project(name="retrieval-b", research_question="b", root=str(tmp_path))
    text = "项目B专属资料：青稞产量在高原地区为900吨。"
    digest = hashlib.sha256(text.encode()).hexdigest()
    sid = conn.execute("""INSERT INTO sources (kind,title,year,language,access)
                          VALUES ('report','B-source',2024,'zh','public') RETURNING id""").fetchone()[0]
    sf = conn.execute("""INSERT INTO source_files (source_id,sha256,size_bytes,mime,storage_path)
                         VALUES (%s,%s,%s,'text/plain','/tmp/b.txt') RETURNING id""",
                      (sid, digest, len(text))).fetchone()[0]
    did = conn.execute("""INSERT INTO documents (source_id,source_file_id,file_sha256,version,is_current,
                          kind,parser,page_count,status,language)
                          VALUES (%s,%s,%s,1,true,'manual','manual',1,'parsed','zh') RETURNING id""",
                       (sid, sf, digest)).fetchone()[0]
    conn.execute("""INSERT INTO chunks (document_id,ordinal,kind,body,char_start,char_end,
                    page_start,page_end,locator,ranges,structure_status)
                    VALUES (%s,0,'paragraph',%s,0,%s,1,1,'p.1',%s::jsonb,'confirmed')""",
                 (did, text, len(text), json.dumps([[0, len(text)]])))
    bind_source(conn, p["project_id"], str(sid), actor="test")
    return p, text, str(sid)


def test_fixed_retrieval_comparison(conn, tmp_path):
    p, texts, seed_sid = _seed(conn, tmp_path)
    # duplicate Chunk in the same project
    conn.execute("""INSERT INTO chunks (document_id,ordinal,kind,body,char_start,char_end,
                    page_start,page_end,locator,ranges,structure_status)
                    SELECT document_id, 99, 'paragraph', body, char_start, char_end,
                           1,1,'p.1',ranges,'confirmed'
                    FROM chunks WHERE document_id=(SELECT id FROM documents
                        WHERE source_id=(SELECT id FROM sources WHERE title='D1') LIMIT 1)
                    LIMIT 1""")
    sync = sync_project_embeddings(conn, p["project_id"], limit=30, batch_size=8)
    assert sync["created"] >= 8
    # model/revision leakage control
    first = conn.execute("""SELECT chunk_id,project_id,embedding FROM chunk_embeddings
                            WHERE project_id=%s LIMIT 1""", (p["project_id"],)).fetchone()
    conn.execute("""INSERT INTO chunk_embeddings
        (chunk_id,project_id,model,model_revision,dim,content_sha256,embedding,status)
        VALUES (%s,%s,'other/model','rev-other',1024,%s,%s::vector,'current')""",
        (first[0], first[1], "e" * 64, first[2]))
    p2, p2_text, p2_sid = _seed_project_b(conn, tmp_path / "b")
    sync_project_embeddings(conn, p2["project_id"], limit=5)
    out = {"marker": "SYNTHETIC", "cases": [], "methods": {}}
    timings = {"lexical": [], "vector": [], "hybrid": []}
    for q in DATA["queries"]:
        relevant = q["relevant_text"]
        t = time.perf_counter()
        lex = [x["quote"] for x in search_chunks(conn, q["query"], limit=10)]
        timings["lexical"].append((time.perf_counter() - t) * 1000)
        t = time.perf_counter()
        vec = [x["text"] for x in vector_search(conn, p["project_id"], q["query"], top_k=10)]
        timings["vector"].append((time.perf_counter() - t) * 1000)
        t = time.perf_counter()
        hy = [x.get("text") or "" for x in hybrid_search(conn, p["project_id"], q["query"], top_k=10)]
        timings["hybrid"].append((time.perf_counter() - t) * 1000)
        case = {"id": q["id"], "query": q["query"], "scenario": q["scenario"],
                "expected_none": relevant is None,
                "lexical": _metrics(lex, relevant),
                "vector": _metrics(vec, relevant),
                "hybrid": _metrics(hy, relevant)}
        out["cases"].append(case)
    for method in ("lexical", "vector", "hybrid"):
        vals = [c[method] for c in out["cases"]]
        out["methods"][method] = {
            "recall@3": sum(v["recall@k"] for v in vals) / len(vals),
            "precision@3": sum(v["precision@k"] for v in vals) / len(vals),
            "mrr": sum(v["mrr"] for v in vals) / len(vals),
            "ndcg@3": sum(v["ndcg@k"] for v in vals) / len(vals),
            "latency_ms_mean": sum(timings[method]) / len(timings[method]),
        }
    failures = []
    for c in out["cases"]:
        for method in ("lexical", "vector", "hybrid"):
            if c["expected_none"]:
                if c[method]["top"]:
                    failures.append({"id": c["id"], "method": method, "type": "false_hit",
                                     "top": c[method]["top"]})
            elif c[method]["recall@k"] == 0.0:
                failures.append({"id": c["id"], "method": method, "type": "miss",
                                 "top": c[method]["top"]})
    dup = vector_search(conn, p["project_id"], "苹果产量", top_k=50)
    dup_bodies = [x["text"] for x in dup if x["text"] == DATA["documents"][0]["texts"][0]]
    out["duplicate"] = {"top": dup_bodies, "duplicate_count": len(dup_bodies),
                        "recall": 1.0 if dup_bodies else 0.0}
    out["model_variants"] = {"leak_count": sum(1 for x in vector_search(
        conn, p["project_id"], "苹果产量", top_k=20)
        if x["model"] != "intfloat/multilingual-e5-large")}
    cross = vector_search(conn, p["project_id"], p2_text, top_k=10)
    out["isolation"] = {"cross_project_hits": sum(1 for x in cross if x["text"] == p2_text),
                        "own_project_query_hits": sum(1 for x in vector_search(
                            conn, p2["project_id"], p2_text, top_k=3) if x["text"] == p2_text)}
    out["failures"] = failures
    print("RETRIEVAL_RESULTS " + json.dumps(out, ensure_ascii=False))
    assert out["methods"]["vector"]["latency_ms_mean"] > 0
    assert len(out["cases"]) == 40
    assert all(c["scenario"] for c in out["cases"])
    assert out["model_variants"]["leak_count"] == 0
    assert out["isolation"]["cross_project_hits"] == 0
    assert out["isolation"]["own_project_query_hits"] >= 1
    assert out["duplicate"]["duplicate_count"] >= 1
