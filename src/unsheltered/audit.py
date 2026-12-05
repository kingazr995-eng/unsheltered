"""AI 本地审计存储：原始响应、usage、错误和状态。

不是账单，不是 Evidence；是出现序列化/DB/进程故障时仍可复核的本地材料。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

from .serialization import dump_file, json_safe

AUDIT_VERSION = 1


class AuditError(RuntimeError):
    pass


class AuditStore:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self._check_writable()

    def _check_writable(self) -> None:
        probe = os.path.join(self.root, ".write_probe")
        try:
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(probe)
        except OSError as exc:
            raise AuditError("AI 审计目录不可写：%s（%s）" % (self.root, type(exc).__name__)) from None

    def _path(self, request_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", request_id or ""):
            raise AuditError("非法 request_id")
        return os.path.join(self.root, request_id + ".json")

    def _merge(self, request_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        path = self._path(request_id)
        current: Dict[str, Any] = {}
        if os.path.isfile(path):
            import json
            try:
                with open(path, encoding="utf-8") as fh:
                    current = json.load(fh)
            except (OSError, ValueError):
                current = {}
        current = dict(current)
        current.update(json_safe(patch))
        current["audit_version"] = AUDIT_VERSION
        current["request_id"] = request_id
        try:
            dump_file(path, current)
            os.chmod(path, 0o600)
        except OSError as exc:
            raise AuditError("AI 审计写入失败：%s" % type(exc).__name__) from None
        return current

    def prepare(self, request_id: str, *, provider: str, model: str,
                trace_id: Optional[str] = None, prompt_sha256: Optional[str] = None,
                prompt_version_id: Optional[str] = None) -> None:
        self._merge(request_id, {
            "status": "prepared", "provider": provider, "model": model,
            "trace_id": trace_id, "prompt_sha256": prompt_sha256,
            "prompt_version_id": prompt_version_id,
            "created_at": __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc).isoformat(),
            "raw_response": None, "usage": None, "cost": None,
            "http_status": None, "response_model": None, "error": None,
        })

    def response(self, request_id: str, *, status: int, request_model: str,
                 response_model: Optional[str], text: str,
                 usage: Any, cost: Any, finish_reason: Optional[str],
                 latency_ms: int, truncated: bool = False) -> None:
        self._merge(request_id, {
            "status": "response_persisted",
            "http_status": status,
            "request_model": request_model,
            "response_model": response_model,
            "raw_response": text,
            "usage": usage,
            "cost": cost,
            "finish_reason": finish_reason,
            "latency_ms": latency_ms,
            "truncated": truncated,
            "error": None,
        })

    def error(self, request_id: str, *, error_code: str, http_status: Optional[int],
              message: str, outcome_unknown: bool) -> None:
        self._merge(request_id, {
            "status": "outcome_unknown" if outcome_unknown else "call_failed",
            "http_status": http_status,
            "error": {"code": error_code, "message": message[:300],
                      "outcome_unknown": outcome_unknown},
        })

    def mark(self, request_id: str, status: str, **fields) -> None:
        self._merge(request_id, {"status": status, **fields})

    def load(self, request_id: str) -> Dict[str, Any]:
        path = self._path(request_id)
        if not os.path.isfile(path):
            raise AuditError("审计记录不存在：%s" % request_id)
        import json
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def list_incomplete(self):
        rows = []
        for name in os.listdir(self.root):
            if not name.endswith(".json"):
                continue
            try:
                import json
                with open(os.path.join(self.root, name), encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            if data.get("status") in ("prepared", "outcome_unknown", "call_failed"):
                rows.append(data)
        return rows
