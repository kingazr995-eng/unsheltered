"""Blob 完整性巡检（C2 巡检路径）。

对 source_files 中每个已登记文件重算 sha256，报告缺失/篡改；
只读，不删除、不修复。供 CLI `verify-blobs` 与独立探针使用。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from ..storage import sha256_file


def verify_all(conn, storage_root: str) -> Dict[str, Any]:
    rows = conn.execute(
        "SELECT id, source_id, sha256, storage_path FROM source_files ORDER BY created_at"
    ).fetchall()
    checked = 0
    missing: List[Dict[str, Any]] = []
    mismatches: List[Dict[str, Any]] = []
    for file_id, source_id, expected, path in rows:
        checked += 1
        record = {"source_file_id": str(file_id), "source_id": str(source_id),
                  "expected_sha256": expected, "storage_path": path}
        if not os.path.isfile(path):
            missing.append(record)
            continue
        actual, _size = sha256_file(path)
        if actual != expected:
            record["actual_sha256"] = actual
            mismatches.append(record)
    return {"checked": checked, "missing": missing, "mismatches": mismatches,
            "ok": not missing and not mismatches, "storage_root": storage_root}
