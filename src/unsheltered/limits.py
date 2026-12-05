"""Provider 调用并发/QPS 限制（进程内）。"""
from __future__ import annotations

import threading
import time

_REGISTRY = {}
_REGISTRY_LOCK = threading.Lock()


class ProviderLimiter:
    def __init__(self, max_concurrency: int, qps: float):
        if max_concurrency < 1 or qps <= 0:
            raise ValueError("max_concurrency/qps 必须为正")
        self.max_concurrency = int(max_concurrency)
        self.qps = float(qps)
        self._sem = threading.BoundedSemaphore(self.max_concurrency)
        self._lock = threading.Lock()
        self._next_at = 0.0

    def __enter__(self):
        self._sem.acquire()
        with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._next_at - now)
            self._next_at = max(now, self._next_at) + (1.0 / self.qps)
        if wait:
            time.sleep(wait)
        return self

    def __exit__(self, exc_type, exc, tb):
        self._sem.release()
        return False


def get_limiter(key: str, max_concurrency: int, qps: float) -> ProviderLimiter:
    """同一进程内按 provider/model 共享并发与 QPS 预算。"""
    with _REGISTRY_LOCK:
        limiter = _REGISTRY.get(key)
        if limiter is None:
            limiter = ProviderLimiter(max_concurrency, qps)
            _REGISTRY[key] = limiter
        return limiter
