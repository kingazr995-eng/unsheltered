"""内容寻址存储（Raw 层）。

协议（G2-A v1.1 §5）：
1. 流式计算 sha256；
2. 写同目录临时文件 → fsync → 校验哈希 → chmod 0444；
3. 原子 rename 到 `<root>/<sha[:2]>/<sha>`；
4. 已存在同哈希文件则复用；
5. DB 提交是"正式入库"边界；本模块不删已存在的正式 blob。
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass


class StorageError(RuntimeError):
    pass


@dataclass(frozen=True)
class BlobRef:
    sha256: str
    size_bytes: int
    storage_path: str


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk_size), b""):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def blob_path(root: str, sha256: str) -> str:
    return os.path.join(root, sha256[:2], sha256)


def verify_blob(ref: BlobRef) -> bool:
    try:
        actual, _ = sha256_file(ref.storage_path)
    except OSError:
        return False
    return actual == ref.sha256


def put_blob(src_path: str, root: str) -> BlobRef:
    """把源文件写入内容寻址存储；幂等（同 sha 复用）。"""
    if not os.path.isfile(src_path):
        raise StorageError("源文件不存在或不是普通文件：%s" % src_path)
    sha, size = sha256_file(src_path)
    target = blob_path(root, sha)
    if os.path.exists(target):
        actual, _ = sha256_file(target)
        if actual != sha:
            raise StorageError("已存在的 blob 哈希不一致：%s" % target)
        return BlobRef(sha256=sha, size_bytes=size, storage_path=target)

    os.makedirs(os.path.dirname(target), exist_ok=True)
    directory = os.path.dirname(target)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as out, open(src_path, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        tmp_sha, _ = sha256_file(tmp)
        if tmp_sha != sha:
            raise StorageError("临时文件哈希校验失败：%s" % tmp)
        os.chmod(tmp, 0o444)
        os.replace(tmp, target)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise StorageError("Blob 写入失败（%s）：%s" % (type(exc).__name__, exc)) from None
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return BlobRef(sha256=sha, size_bytes=size, storage_path=target)
