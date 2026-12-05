"""单机真实 AI 运行边界：同一主机只允许一个真实 AI 执行进程。

测试/ FakeTransport 不拿锁；真实 build_gateway 在发出请求前拿进程级文件锁，
CLI 与 Web 不能同时成为真实 AI 执行者。QPS/并发仍由进程内 ProviderLimiter 执行。
"""
from __future__ import annotations

import fcntl
import os
from typing import Optional

_lock_file = None


class RuntimeBusy(RuntimeError):
    pass


def acquire_runtime_lock(path: Optional[str] = None) -> None:
    global _lock_file
    if _lock_file is not None:
        return
    target = path or os.environ.get("UNSHELTERED_AI_RUNTIME_LOCK", ".runtime/ai_execution.lock")
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    fh = open(target, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise RuntimeBusy("已有真实 AI 执行进程持有运行锁：%s" % target) from None
    os.chmod(target, 0o600)
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()) + "\n")
    fh.flush()
    _lock_file = fh
