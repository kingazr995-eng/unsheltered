#!/usr/bin/env python3
"""Local multi-user auth admin (no network, no DB): create users and project grants."""
import argparse
import json
import sys
from unsheltered.services import auth


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create"); c.add_argument("username"); c.add_argument("password")
    c.add_argument("--role", default="researcher", choices=sorted(auth.ROLES))
    g = sub.add_parser("grant"); g.add_argument("admin"); g.add_argument("project_id")
    g.add_argument("username"); g.add_argument("--role", default="researcher")
    r = sub.add_parser("revoke"); r.add_argument("admin"); r.add_argument("project_id"); r.add_argument("username")
    ls = sub.add_parser("list")
    a = ap.parse_args()
    try:
        if a.cmd == "create":
            print(json.dumps(auth.create_user(a.username, a.password, a.role, path=a.file), ensure_ascii=False))
        elif a.cmd == "grant":
            print(json.dumps(auth.grant_project(a.admin, a.project_id, a.username, a.role, path=a.file), ensure_ascii=False))
        elif a.cmd == "revoke":
            auth.revoke_project(a.admin, a.project_id, a.username, path=a.file); print("revoked")
        else:
            print(json.dumps(auth._read(a.file), ensure_ascii=False, indent=2))
        return 0
    except auth.AuthError as exc:
        print("error:", exc, file=sys.stderr); return 1


if __name__ == "__main__":
    raise SystemExit(main())
