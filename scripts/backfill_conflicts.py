#!/usr/bin/env python3
"""JSON→PostgreSQL Conflict backfill (dry-run default; original JSON retained)."""
import argparse
import os
from unsheltered import config
from unsheltered.db import connect
from unsheltered.services import projects
from unsheltered.services.conflicts import import_legacy_project

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=os.environ.get("UNSHELTERED_PROJECTS_DIR", "data/projects"))
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()
    conn = connect(config.load_settings(), autocommit=True)
    try:
        total = {"created": 0, "skipped": 0, "failures": []}
        for p in projects.list_projects(args.projects):
            r = import_legacy_project(conn, p, dry_run=not args.execute)
            total["created"] += r["created"]; total["skipped"] += r["skipped"]
            total["failures"].extend(r["failures"])
            print(p["project_id"], r)
        print("TOTAL", total)
    finally:
        conn.close()

if __name__ == "__main__":
    main()
