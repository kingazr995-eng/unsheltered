#!/usr/bin/env python3
"""Bind legacy project.json sources into project_sources. Explicit migration aid."""
import argparse
import os
from unsheltered import config
from unsheltered.db import connect
from unsheltered.services import projects
from unsheltered.services.project_sources import backfill_project


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=os.environ.get("UNSHELTERED_PROJECTS_DIR", "data/projects"))
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()
    settings = config.load_settings()
    conn = connect(settings, autocommit=True)
    try:
        total = 0
        for p in projects.list_projects(args.projects):
            if args.execute:
                total += backfill_project(conn, p)
            else:
                print(p["project_id"], len(p.get("sources", [])), "sources (dry-run)")
        if args.execute:
            print("bound=%d" % total)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
