#!/usr/bin/env python3
"""Deterministic audit of AI extraction candidates; never promotes Evidence."""
from __future__ import annotations
import json, sys, psycopg
from unsheltered import config

def main():
    s=config.load_settings()
    c=psycopg.connect(s.dsn, autocommit=True, options='-c default_transaction_read_only=on')
    try:
        rows=c.execute("""
          SELECT ec.id,ec.candidate_key,ec.quote,ec.statement,ec.validation_status,
                 ec.document_id,ec.source_id,ec.chunk_id,c.body,c.locator,c.page_start,c.page_end
          FROM extraction_candidates ec JOIN chunks c ON c.id=ec.chunk_id
          WHERE ec.extraction_run_id=%s ORDER BY ec.created_at""",
          ('882089fe-5197-41e5-bf0a-6da2bf072d36',)).fetchall()
        out=[]; seen={}
        for r in rows:
            q=r[2] or ''; body=r[8] or ''
            quote_ok=bool(q) and q in body
            dup=seen.get((r[4],q,r[6]))
            if dup is None: seen[(r[4],q,r[6])]=r[0]
            out.append({"candidate_id":str(r[0]),"candidate_key":r[1],"quote":q,
                        "statement":r[3],"source_id":str(r[6]),"document_id":str(r[5]),
                        "chunk_id":str(r[7]),"chunk_locator":r[9],"page_start":r[10],
                        "page_end":r[11],"quote_in_chunk":quote_ok,
                        "duplicate_of":str(dup) if dup and dup!=r[0] else None,
                        "recommended_decision":"ACCEPT_RECOMMENDED" if quote_ok and not dup else
                                                 ("DUPLICATE" if dup else "REJECT_RECOMMENDED"),
                        "reason":"deterministic quote/chunk check only; human semantic review still required"})
        print(json.dumps({"run_id":"882089fe-5197-41e5-bf0a-6da2bf072d36","count":len(out),
                          "quote_verified":sum(x["quote_in_chunk"] for x in out),
                          "duplicates":sum(bool(x["duplicate_of"]) for x in out),"items":out},
                         ensure_ascii=False,indent=2))
    finally:
        c.close()
if __name__=='__main__': main()
