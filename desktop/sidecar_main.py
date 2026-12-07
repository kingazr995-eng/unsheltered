"""D0 Python sidecar: existing web service + migrations under app data dir."""
from __future__ import annotations
import os, sys

def main() -> int:
    root = os.environ.get("UNSHELTERED_D0_ROOT") or os.getcwd()
    os.makedirs(root, exist_ok=True)
    # PyInstaller: migrations/static are bundled under sys._MEIPASS.
    from unsheltered import migrations
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle and os.path.isdir(os.path.join(bundle, "migrations")):
        migrations.MIGRATIONS_DIR = os.path.join(bundle, "migrations")
    from unsheltered import config
    from unsheltered.services import auth
    from unsheltered.services import parse as parse_svc
    runtime = os.environ.get("UNSHELTERED_D0_RUNTIME") or os.path.join(root, "runtime")
    parse_svc.PARSE_ENVS = os.path.join(runtime, "parse-envs")
    parse_svc.CONTROL = os.path.join(runtime, "control")
    settings = config.load_settings()
    auth_file = os.environ.get("UNSHELTERED_AUTH_FILE", os.path.join(root, "auth", "users.json"))
    os.makedirs(os.path.dirname(auth_file), exist_ok=True)
    if not os.path.exists(auth_file):
        password = os.environ.get("D0_AUTH_PASSWORD", "")
        if len(password) < 8:
            print("D0_AUTH_PASSWORD missing", file=sys.stderr, flush=True)
            return 2
        auth.create_user("desktop", password, role="admin", path=auth_file)
    applied = migrations.apply_all(settings, verbose=False)
    # D0: single-instance app; any stale running produce task belongs to a dead instance.
    from unsheltered.db import connect
    from unsheltered import worker as worker_mod
    _conn = connect(settings, autocommit=True)
    try:
        recovered = worker_mod.recover_stale(_conn, minutes=0)
        if recovered:
            print("Recovered stale tasks=%s" % recovered, flush=True)
    finally:
        _conn.close()
    parse_svc.ARTIFACTS = os.path.join(root, "artifacts")
    os.makedirs(parse_svc.ARTIFACTS, exist_ok=True)
    port = int(os.environ.get("D0_HTTP_PORT", "0") or 0)
    if not port:
        print("D0_HTTP_PORT missing", file=sys.stderr, flush=True)
        return 2
    print("SIDECAR_CONFIGURED port=%s migrations=%s" % (port, len(applied)), flush=True)
    from unsheltered.web import serve
    return serve(host="127.0.0.1", port=port)

if __name__ == "__main__":
    raise SystemExit(main())
