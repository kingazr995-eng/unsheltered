"""Minimal durable worker for queued AI synthesis tasks.

Uses PostgreSQL task_runs as the queue; no Redis/Celery. A single web process
can run one daemon worker. Claiming is atomic with FOR UPDATE SKIP LOCKED.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, Optional

from .db import connect
from .config import load_settings


def recover_stale(conn) -> int:
    """Do not requeue paid work: stale running tasks need human review."""
    return conn.execute(
        """UPDATE task_runs SET status='needs_review',
               error_class='recovery_required',
               error_message_redacted='worker heartbeat expired; outcome may be unknown',
               finished_at=now(), heartbeat_at=now()
           WHERE status='running' AND task_type='produce'
             AND coalesce(heartbeat_at, started_at, created_at) < now() - interval '30 minutes'
           RETURNING id""").fetchall().__len__()


def claim_one(conn) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        """UPDATE task_runs SET status='running', attempts=attempts+1,
               started_at=now(), heartbeat_at=now(), finished_at=NULL,
               error_class=NULL, error_message_redacted=NULL
           WHERE id = (
             SELECT id FROM task_runs
             WHERE status='queued' AND task_type='produce' AND attempts < max_attempts
             ORDER BY created_at
             FOR UPDATE SKIP LOCKED
             LIMIT 1
           ) RETURNING id,input,created_by""").fetchone()
    if not row:
        return None
    return {"id": str(row[0]), "input": row[1] or {}, "created_by": row[2]}


def execute_one(conn, task: Dict[str, Any]) -> None:
    from .services.ai_synthesis import SynthesisError, synthesize
    project_id = task["input"].get("project_id")
    title = task["input"].get("title")
    finding_ids = task["input"].get("finding_ids") or None
    try:
        result = synthesize(conn, project_id=project_id, title=title,
                            finding_ids=finding_ids, actor=task["created_by"])
        conn.execute(
            """UPDATE task_runs SET status='succeeded',output=%s::jsonb,
                   finished_at=now(),heartbeat_at=now() WHERE id=%s""",
            (json.dumps(result, ensure_ascii=False, default=str), task["id"]))
    except Exception as exc:  # noqa: BLE001
        conn.execute(
            """UPDATE task_runs SET status='failed',error_class=%s,
                   error_message_redacted=%s,finished_at=now(),heartbeat_at=now() WHERE id=%s""",
            (type(exc).__name__, str(exc)[:500], task["id"]))


def run_once(conn=None) -> bool:
    owned = conn is None
    if owned:
        conn = connect(load_settings(), autocommit=True)
    try:
        recover_stale(conn)
        task = claim_one(conn)
        if not task:
            return False
        execute_one(conn, task)
        return True
    finally:
        if owned:
            conn.close()


def run_loop(stop: Optional[threading.Event] = None, interval: float = 2.0) -> None:
    while stop is None or not stop.is_set():
        try:
            busy = run_once()
        except Exception as exc:  # noqa: BLE001
            print("worker error: %s" % type(exc).__name__)
            busy = False
        if not busy:
            time.sleep(interval)


def start_background() -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(target=run_loop, args=(stop,), daemon=True, name="unsheltered-worker")
    thread.start()
    return stop
