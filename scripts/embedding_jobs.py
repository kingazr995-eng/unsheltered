#!/usr/bin/env python3
"""Bounded embedding job CLI: no implicit formal-DB writes unless DSN/user asks."""
import argparse, json, os
from unsheltered.db import connect
from unsheltered.settings import load_settings
from unsheltered.services.embedding_jobs import coverage, job_status, retry_failures, run_job, start_job

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["start","run","status","coverage","retry"])
    ap.add_argument("project", nargs="?")
    ap.add_argument("--job", default=None)
    ap.add_argument("--batches", type=int, default=10)
    ap.add_argument("--batch-size", type=int, default=16)
    a=ap.parse_args()
    conn=connect(load_settings(), autocommit=True)
    try:
        if a.cmd=="start": print(json.dumps(start_job(conn,a.project,actor="cli"),ensure_ascii=False))
        elif a.cmd=="run": print(json.dumps(run_job(conn,a.job,max_batches=a.batches,batch_size=a.batch_size),ensure_ascii=False))
        elif a.cmd=="status": print(json.dumps(job_status(conn,a.job),ensure_ascii=False))
        elif a.cmd=="coverage": print(json.dumps(coverage(conn,a.project),ensure_ascii=False))
        elif a.cmd=="retry": print(json.dumps(retry_failures(conn,a.job),ensure_ascii=False))
    finally: conn.close()
if __name__=="__main__": main()
