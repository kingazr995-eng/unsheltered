"""C1-2A-B4 控制层公共工具（纯标准库，兼容 Python 3.9+ 与 3.12）。

职责：
- 规范化 JSON 序列化（键排序、紧凑分隔符）；
- 哈希计算；
- 只读写入；
- 易变字段替换（规范化规则 v1）。

不依赖 pymupdf / pdfplumber，便于在主项目 3.9 环境里被测试直接导入。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any, Dict, Tuple

RULES_VERSION = "v1"

# 规范化规则 v1：剥离的 metadata 键（这些字段天然含时间/路径/主机信息）
VOLATILE_META_KEYS = (
    "run_started_at", "finished_at", "host", "os", "cwd", "input_path",
    "wall_ms", "peak_rss_kb", "python", "versions", "parser_version",
)

_ISO_TS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_ABS_PATH = re.compile(r"(?<![\w.])/(?:[^\s\"',]+/)*[^\s\"',]*")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_WS = re.compile(r"[ \t\u00a0]+")


def canonical_bytes(obj: Any) -> bytes:
    """规范化 JSON 字节（键排序、紧凑分隔符、UTF-8）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json_readonly(path: str, obj: Any) -> str:
    """写 JSON 并设为只读（0444），返回文件 SHA-256。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    data = canonical_bytes(obj) + b"\n"
    with open(path, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o444)
    return sha256_bytes(data)


def normalize_text(text: str, counters: Dict[str, int]) -> str:
    """按规则 v1 替换易变片段；返回替换后的文本。"""
    def sub(pattern: re.Pattern, token: str, s: str) -> str:
        out, n = pattern.subn(token, s)
        if n:
            counters[token] = counters.get(token, 0) + n
        return out

    text = sub(_ISO_TS, "<TS>", text)
    text = sub(_UUID, "<UUID>", text)
    text = sub(_ABS_PATH, "<PATH>", text)
    text = _WS.sub(" ", text)
    return text.strip()


def round_floats(obj: Any, digits: int = 6) -> Any:
    """把浮点数统一到固定小数位，避免表示噪声。"""
    if isinstance(obj, float):
        return round(obj, digits)
    if isinstance(obj, list):
        return [round_floats(x, digits) for x in obj]
    if isinstance(obj, dict):
        return {k: round_floats(v, digits) for k, v in obj.items()}
    return obj


def strip_volatile_meta(meta: Dict[str, Any]) -> Dict[str, Any]:
    """删除易变 metadata 键，保留稳定字段（如 parser、page_count）。"""
    out = {k: v for k, v in meta.items() if k not in VOLATILE_META_KEYS}
    return out


def compute_hashes(run_dir: str) -> Tuple[str, str, str]:
    """返回 (raw 汇总哈希, normalized 哈希, chunk 哈希)。

    缺失的文件跳过；用于阶段报告与测试断言。
    """
    def digest_of(rel: str) -> str:
        path = os.path.join(run_dir, rel)
        return sha256_file(path) if os.path.exists(path) else ""

    raw_parts = []
    raw_dir = os.path.join(run_dir, "raw")
    if os.path.isdir(raw_dir):
        for name in sorted(os.listdir(raw_dir)):
            if name.endswith(".json"):
                raw_parts.append(name + ":" + sha256_file(os.path.join(raw_dir, name)))
    raw_hash = sha256_bytes("\n".join(raw_parts).encode()) if raw_parts else ""
    return raw_hash, digest_of("normalized/normalized.json"), digest_of("chunks/chunks.json")
