"""Small deterministic local RSS scheduler with persisted state, locking and backoff."""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from .feeds import collect_feed, list_feeds


class SchedulerError(RuntimeError):
    pass


_LOCKS = {}
_GUARD = threading.Lock()


@contextlib.contextmanager
def _lock(root: str):
    os.makedirs(root, exist_ok=True)
    key = os.path.abspath(root)
    with _GUARD:
        lock = _LOCKS.setdefault(key, threading.RLock())
    with lock:
        fh = open(os.path.join(root, ".scheduler.lock"), "a+")
        try:
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass
            yield
        finally:
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
            fh.close()


def _path(root: str) -> str:
    return os.path.join(root, "feeds.json")


def _load(root: str) -> Dict[str, Any]:
    path = _path(root)
    if not os.path.exists(path):
        return {"feeds": []}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (ValueError, OSError):
        # Never run on a corrupt state file: quarantine it and fail closed.
        corrupt = path + ".corrupt." + uuid.uuid4().hex
        try:
            os.replace(path, corrupt)
        except OSError:
            pass
        return {"feeds": [], "state_error": "corrupt", "quarantined": corrupt}
    return data


def _save(root: str, data: Dict[str, Any]) -> None:
    path = _path(root)
    tmp = path + ".tmp." + uuid.uuid4().hex
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)


def feed_status(root: str, project_id: Optional[str] = None) -> List[Dict[str, Any]]:
    rows = list_feeds(root)
    if project_id:
        rows = [x for x in rows if x.get("project_id") == project_id]
    return rows


def set_schedule(root: str, url: str, *, interval_seconds: int = 3600,
                 enabled: bool = True) -> Dict[str, Any]:
    with _lock(root):
        data = _load(root); found = None
        for f in data["feeds"]:
            if f["url"] == url:
                f["interval_seconds"] = max(60, int(interval_seconds))
                f["enabled"] = bool(enabled); found = f; break
        if not found:
            raise SchedulerError("feed 不存在")
        _save(root, data)
        return found


def tick(root: str, inbox_dir: str, *, now: Optional[float] = None,
         limit: int = 20, max_feeds: int = 5) -> Dict[str, Any]:
    now = time.time() if now is None else now
    out = {"ran": [], "skipped": [], "failed": []}
    with _lock(root):
        data = _load(root)
        for feed in data["feeds"]:
            if not feed.get("enabled", True):
                out["skipped"].append({"url": feed["url"], "reason": "disabled"})
                continue
            if feed.get("next_due", 0) > now:
                out["skipped"].append({"url": feed["url"], "reason": "not_due"})
                continue
            if len(out["ran"]) >= max_feeds:
                break
            try:
                result = collect_feed(feed["url"], inbox_dir, root,
                                      limit=limit, delay=0.1)
            except Exception as exc:  # noqa: BLE001
                result = {"failures": [{"error": "%s: %s" % (type(exc).__name__, exc)}]}
            feed["last_polled"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
            if result.get("failures"):
                feed["failure_count"] = int(feed.get("failure_count", 0)) + 1
                feed["last_status"] = "failed"
                feed["last_error"] = str(result["failures"][0].get("error"))[:500]
                backoff = min(6 * 3600, 300 * (2 ** min(feed["failure_count"], 6)))
                feed["next_due"] = now + backoff
                out["failed"].append({"url": feed["url"], "error": feed["last_error"]})
            else:
                feed["failure_count"] = 0
                feed["last_status"] = "ok"
                feed["last_error"] = None
                feed["last_created"] = len(result.get("created", []))
                feed["next_due"] = now + int(feed.get("interval_seconds", 3600))
                out["ran"].append({"url": feed["url"], "created": len(result.get("created", []))})
        _save(root, data)
    return out


class FeedScheduler:
    """Optional in-process scheduler; tests call tick() directly."""
    def __init__(self, root: str, inbox_dir: str, interval: int = 60):
        self.root = root; self.inbox_dir = inbox_dir; self.interval = interval
        self._stop = threading.Event(); self._thread = None
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        def loop():
            while not self._stop.wait(self.interval):
                try:
                    tick(self.root, self.inbox_dir)
                except Exception:  # noqa: BLE001
                    pass
        self._thread = threading.Thread(target=loop, daemon=True); self._thread.start()
    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
