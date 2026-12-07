"""Minimal durable worker for queued AI synthesis tasks.

Uses PostgreSQL task_runs as the queue; no Redis/Celery. A single web process
can run one daemon worker. Claiming is atomic with FOR UPDATE SKIP LOCKED.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, Optional

from .db import connect
from .config import load_settings


def _mock_enabled() -> bool:
    return os.environ.get("UNSHELTERED_D0_LIFECYCLE_MOCK") == "1"


def _task_types() -> list:
    # The business schema only permits the existing task_type; the desktop
    # lifecycle mock is distinguished by a test-only input marker.
    return ["produce"]


def recover_stale(conn, minutes: int = 30) -> int:
    """Do not requeue paid work: stale running tasks need human review.

    The desktop sidecar calls this with minutes=0 on startup: single-instance
    lock means any running produce task belongs to a dead previous instance.
    """
    return conn.execute(
        """UPDATE task_runs SET status='needs_review',
               error_class='recovery_required',
               error_message_redacted='worker heartbeat expired; outcome may be unknown',
               finished_at=now(), heartbeat_at=now()
           WHERE status='running' AND task_type = ANY(%s)
             AND coalesce(heartbeat_at, started_at, created_at) < now() - (%s * interval '1 minute')
           RETURNING id""", (_task_types(), minutes)).fetchall().__len__()


def claim_one(conn) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        """UPDATE task_runs SET status='running', attempts=attempts+1,
               started_at=now(), heartbeat_at=now(), finished_at=NULL,
               error_class=NULL, error_message_redacted=NULL
           WHERE id = (
             SELECT id FROM task_runs
             WHERE status='queued' AND task_type = ANY(%s) AND attempts < max_attempts
             ORDER BY created_at
             FOR UPDATE SKIP LOCKED
             LIMIT 1
           ) RETURNING id,input,created_by,task_type""", (_task_types(),)).fetchone()
    if not row:
        return None
    return {"id": str(row[0]), "input": row[1] or {}, "created_by": row[2], "task_type": row[3]}


def execute_one(conn, task: Dict[str, Any]) -> None:
    if _mock_enabled() and (task.get("input") or {}).get("d0_mock") is True:
        # Test-only lifecycle executor. Never used unless the sidecar is explicitly
        # launched with UNSHELTERED_D0_LIFECYCLE_MOCK=1. No DeepSeek, no network.
        duration = max(0.0, float(os.environ.get("UNSHELTERED_D0_MOCK_SLEEP", "2")))
        ignore_stop = os.environ.get("UNSHELTERED_D0_MOCK_IGNORE_STOP") == "1"
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            if not ignore_stop and _ACTIVE_STOP is not None and _ACTIVE_STOP.is_set():
                conn.execute(
                    """UPDATE task_runs SET status='needs_review',
                           error_class='shutdown_interrupted',
                           error_message_redacted='desktop mock interrupted by shutdown; outcome unknown',
                           finished_at=now(), heartbeat_at=now() WHERE id=%s""", (task["id"],))
                return
            time.sleep(0.1)
        conn.execute(
            """UPDATE task_runs SET status='succeeded',output=%s::jsonb,
                   finished_at=now(),heartbeat_at=now() WHERE id=%s""",
            (json.dumps({"mock": True, "duration": duration}), task["id"]))
        return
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


_ACTIVE_STOP = None


class WorkerHandle:
    def __init__(self, stop, thread):
        self.stop = stop
        self.thread = thread


def start_background() -> WorkerHandle:
    global _ACTIVE_STOP
    stop = threading.Event()
    _ACTIVE_STOP = stop
    thread = threading.Thread(target=run_loop, args=(stop,), daemon=True, name="unsheltered-worker")
    thread.start()
    return WorkerHandle(stop, thread)


def stop_background(handle: WorkerHandle, timeout: float = 60.0) -> bool:
    """Stop claiming new tasks, then wait for the current one to reach a terminal state."""
    if not handle:
        return True
    handle.stop.set()
    handle.thread.join(timeout)
    return not handle.thread.is_alive()
