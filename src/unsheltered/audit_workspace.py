"""临时 AI 审计现场生命周期；只有审计验证通过才允许清理。"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List


class WorkspaceError(RuntimeError):
    pass


class AuditWorkspace:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)

    @classmethod
    def create(cls, root: str) -> "AuditWorkspace":
        if os.path.exists(root) and os.listdir(root):
            raise WorkspaceError("现场目录非空：%s" % root)
        os.makedirs(root, exist_ok=True)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
        ws = cls(root)
        ws._write({"status": "active", "created_at": _now(), "audit_files": []})
        return ws

    def _path(self) -> str:
        return os.path.join(self.root, "workspace.json")

    def _read(self) -> Dict[str, Any]:
        if not os.path.isfile(self._path()):
            raise WorkspaceError("缺少 workspace.json")
        with open(self._path(), encoding="utf-8") as fh:
            return json.load(fh)

    def _write(self, value: Dict[str, Any]) -> None:
        path = self._path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        os.chmod(path, 0o600)

    def mark_audit(self, request_ids: List[str], *, complete: bool,
                   note: str = "") -> None:
        data = self._read()
        data["audit_files"] = list(request_ids)
        data["audit_status"] = "verified" if complete else "incomplete"
        data["updated_at"] = _now()
        data["note"] = note
        self._write(data)

    def verify_audit(self, required_files: List[str]) -> bool:
        data = self._read()
        present = [os.path.basename(x) for x in data.get("audit_files", [])]
        ok = data.get("audit_status") == "verified" and all(
            os.path.isfile(os.path.join(self.root, x)) for x in required_files)
        if ok:
            data["status"] = "audit_verified"
            data["updated_at"] = _now()
            self._write(data)
        return ok

    def mark_cleanup_eligible(self) -> None:
        data = self._read()
        if data.get("status") != "audit_verified":
            raise WorkspaceError("审计未验证，禁止标记清理")
        data["status"] = "cleanup_eligible"
        data["updated_at"] = _now()
        self._write(data)

    def cleanup(self) -> None:
        data = self._read()
        if data.get("status") != "cleanup_eligible":
            raise WorkspaceError("现场状态不是 cleanup_eligible；拒绝清理")
        try:
            shutil.rmtree(self.root)
        except OSError as exc:
            raise WorkspaceError("清理失败：%s" % type(exc).__name__) from None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
