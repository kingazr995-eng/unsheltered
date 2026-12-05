"""UNSHELTERED UI-2：本地备份/恢复与完整性验证。

边界：
- 备份 PostgreSQL（pg_dump -Fc）、原始 Blob、解析产物、项目元数据；
- 恢复目标必须是新数据库，不覆盖持久库；
- 只读验证不修改源库；
- 数据库连接密码不进入命令行参数。
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from ..config import Settings

BACKUP_VERSION = 1
DB_DUMP = "database.dump"
FILES_TAR = "files.tar.gz"
MANIFEST = "manifest.json"


class BackupError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _tool(name: str, pg_bin: Optional[str] = None) -> str:
    pg_bin = pg_bin or os.environ.get("PG_BIN")
    if pg_bin:
        path = os.path.join(pg_bin, name)
        if os.path.isfile(path):
            return path
    path = shutil.which(name)
    if path:
        return path
    raise BackupError("找不到 %s。请设置 PG_BIN 或安装 PostgreSQL 客户端工具。" % name)


def _conn_args(settings: Settings) -> List[str]:
    if settings.pg_socket_dir:
        return ["-h", settings.pg_socket_dir, "-p", str(settings.pg_port),
                "-U", settings.pg_user]
    return ["-h", settings.pg_host, "-p", str(settings.pg_port),
            "-U", settings.pg_user]


def _pg_env(settings: Settings) -> Dict[str, str]:
    env = dict(os.environ)
    if settings.pg_password:
        env["PGPASSWORD"] = settings.pg_password
    return env


def database_counts(settings: Settings) -> Dict[str, Any]:
    from ..db import connect
    conn = connect(settings, autocommit=True)
    try:
        tables = [r[0] for r in conn.execute(
            """SELECT table_name FROM information_schema.tables
               WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1""").fetchall()]
        counts = {t: conn.execute('SELECT count(*) FROM "%s"' % t).fetchone()[0] for t in tables}
        migrations = [r[0] for r in conn.execute(
            "SELECT version FROM schema_migrations ORDER BY 1").fetchall()]
        project_ids = []
        try:
            project_ids = [r[0] for r in conn.execute(
                "SELECT id FROM projects ORDER BY id").fetchall()]
        except Exception:
            pass
    finally:
        conn.close()
    return {"counts": counts, "migrations": migrations, "project_ids": project_ids,
            "tables": len(counts), "rows": sum(counts.values())}


def _tar_dir(tar: tarfile.TarFile, path: str, arc: str) -> None:
    if not os.path.isdir(path):
        return
    for root, dirs, files in os.walk(path):
        rel = os.path.relpath(root, path)
        target = arc if rel == "." else os.path.join(arc, rel)
        tar.add(root, arcname=target, recursive=False)
        for name in files:
            full = os.path.join(root, name)
            member = os.path.join(target, name)
            tar.add(full, arcname=member, recursive=False)


def create_backup(*, settings: Settings, out_dir: str, storage_root: str,
                  projects_root: str, artifacts_root: str,
                  pg_bin: Optional[str] = None,
                  audit_root: str = "data/ai_audit") -> Dict[str, Any]:
    if os.path.exists(out_dir) and os.listdir(out_dir):
        raise BackupError("备份目录非空：%s" % out_dir)
    os.makedirs(out_dir, exist_ok=True)
    dump = os.path.join(out_dir, DB_DUMP)
    cmd = [_tool("pg_dump", pg_bin)] + _conn_args(settings) + ["-d", settings.pg_db,
          "-Fc", "--no-owner", "--no-acl", "-f", dump]
    try:
        proc = subprocess.run(cmd, env=_pg_env(settings), capture_output=True, text=True)
    except OSError as exc:
        raise BackupError("无法执行 pg_dump：%s" % type(exc).__name__) from None
    if proc.returncode != 0:
        raise BackupError("pg_dump 失败：%s" % (proc.stderr or "")[:500])
    files = os.path.join(out_dir, FILES_TAR)
    with tarfile.open(files, "w:gz") as tar:
        _tar_dir(tar, storage_root, "storage")
        _tar_dir(tar, projects_root, "projects")
        _tar_dir(tar, artifacts_root, "artifacts")
        _tar_dir(tar, audit_root, "audit")
    counts = database_counts(settings)
    manifest = {
        "version": BACKUP_VERSION, "created_at": _now(),
        "database": {"dump": DB_DUMP, "sha256": _sha(dump), "counts": counts["counts"],
                      "migrations": counts["migrations"], "tables": counts["tables"],
                      "rows": counts["rows"]},
        "files": {"archive": FILES_TAR, "sha256": _sha(files)},
        "roots": {"storage": os.path.abspath(storage_root),
                   "projects": os.path.abspath(projects_root),
                   "artifacts": os.path.abspath(artifacts_root),
                   "audit": os.path.abspath(audit_root)},
        "audit_count": len([x for x in os.listdir(audit_root) if x.endswith(".json")])
                       if os.path.isdir(audit_root) else 0,
        "project_count": len([x for x in os.listdir(projects_root)
                              if os.path.isfile(os.path.join(projects_root, x, "project.json"))]) if os.path.isdir(projects_root) else 0,
    }
    with open(os.path.join(out_dir, MANIFEST), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    return {"backup_dir": os.path.abspath(out_dir), "manifest": manifest,
            "database_sha256": manifest["database"]["sha256"],
            "files_sha256": manifest["files"]["sha256"]}


def load_manifest(backup_dir: str) -> Dict[str, Any]:
    path = os.path.join(backup_dir, MANIFEST)
    if not os.path.isfile(path):
        raise BackupError("备份缺少 manifest.json")
    with open(path, encoding="utf-8") as fh:
        manifest = json.load(fh)
    if manifest.get("version") != BACKUP_VERSION:
        raise BackupError("不支持的备份版本：%s" % manifest.get("version"))
    return manifest


def verify_backup(backup_dir: str) -> Dict[str, Any]:
    manifest = load_manifest(backup_dir)
    checks = []
    for key, manifest_key in (("database", "dump"), ("files", "archive")):
        name = manifest[key][manifest_key]
        path = os.path.join(backup_dir, name)
        if not os.path.isfile(path):
            raise BackupError("备份文件缺失：%s" % name)
        actual = _sha(path)
        checks.append({"file": name, "sha256": actual,
                       "matches_manifest": actual == manifest[key]["sha256"]})
        if actual != manifest[key]["sha256"]:
            raise BackupError("备份文件哈希不匹配：%s" % name)
    return {"ok": True, "manifest": manifest, "checks": checks}


def _admin_connection(settings: Settings):
    import psycopg
    base = dataclasses.replace(settings, pg_db="postgres")
    return psycopg.connect(base.dsn, autocommit=True)


def restore_backup(*, settings: Settings, backup_dir: str, target_db: str,
                   target_storage: str, target_projects: str,
                   target_artifacts: str, pg_bin: Optional[str] = None,
                   target_audit: Optional[str] = None,
                   target_host: Optional[str] = None,
                   target_port: Optional[int] = None,
                   target_user: Optional[str] = None,
                   target_password: Optional[str] = None) -> Dict[str, Any]:
    verify_backup(backup_dir)
    if not re.fullmatch(r"[A-Za-z0-9_]+", target_db):
        raise BackupError("非法目标数据库名")
    if target_db == settings.pg_db:
        raise BackupError("拒绝恢复到源数据库；请使用新的目标数据库名")
    for path, label in ((target_storage, "目标存储目录"), (target_projects, "目标项目目录"),
                         (target_artifacts, "目标解析产物目录")):
        if os.path.isdir(path) and os.listdir(path):
            raise BackupError("%s非空，拒绝覆盖：%s" % (label, path))
    admin = _admin_connection(settings)
    try:
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (target_db,)).fetchone()
        if exists:
            raise BackupError("目标数据库已存在：%s（拒绝覆盖）" % target_db)
        admin.execute('CREATE DATABASE "%s"' % target_db)
    finally:
        admin.close()
    target = dataclasses.replace(
        settings, pg_db=target_db,
        pg_host=target_host or settings.pg_host,
        pg_port=target_port or settings.pg_port,
        pg_user=target_user or settings.pg_user,
        pg_password=target_password if target_password is not None else settings.pg_password,
        pg_socket_dir=settings.pg_socket_dir if not target_host else "",
    )
    cmd = [_tool("pg_restore", pg_bin)] + _conn_args(target) + [
        "-d", target_db, "--no-owner", "--no-acl", os.path.join(backup_dir, DB_DUMP)]
    proc = subprocess.run(cmd, env=_pg_env(target), capture_output=True, text=True)
    if proc.returncode != 0:
        raise BackupError("pg_restore 失败：%s" % (proc.stderr or "")[:500])
    for path in (target_storage, target_projects, target_artifacts):
        os.makedirs(path, exist_ok=True)
    with tarfile.open(os.path.join(backup_dir, FILES_TAR), "r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            parts = m.name.split("/", 1)
            if not parts or parts[0] not in ("storage", "projects", "artifacts", "audit"):
                continue
            if len(parts) == 1:
                continue
            rel_parts = os.path.normpath(parts[1]).split(os.sep)
            if os.path.isabs(parts[1]) or ".." in rel_parts:
                raise BackupError("归档包含非法路径")
            roots = {"storage": target_storage, "projects": target_projects,
                     "artifacts": target_artifacts}
            if target_audit:
                roots["audit"] = target_audit
                if parts[0] == "audit":
                    os.makedirs(target_audit, exist_ok=True)
            if parts[0] not in roots:
                continue
            dest_root = roots[parts[0]]
            dest = os.path.join(dest_root, parts[1])
            if m.isdir():
                os.makedirs(dest, exist_ok=True)
            elif m.isfile():
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                src = tar.extractfile(m)
                if src is None:
                    continue
                with src, open(dest, "wb") as fh:
                    shutil.copyfileobj(src, fh)
    # 恢复后的报告路径必须指向恢复目录，不能保留源机器绝对路径
    for pid in os.listdir(target_projects):
        pp = os.path.join(target_projects, pid, "project.json")
        if not os.path.isfile(pp):
            continue
        with open(pp, encoding="utf-8") as fh:
            project = json.load(fh)
        for report in project.get("report_versions", []):
            version = report.get("version")
            report["markdown_path"] = os.path.join(target_projects, pid, "reports", "v%s.md" % version)
            report["json_path"] = os.path.join(target_projects, pid, "reports", "v%s.json" % version)
        with open(pp, "w", encoding="utf-8") as fh:
            json.dump(project, fh, ensure_ascii=False, indent=2)
    from ..db import connect
    manifest = load_manifest(backup_dir)
    source_storage = os.path.abspath(manifest.get("roots", {}).get("storage", ""))
    tconn = connect(target, autocommit=True)
    try:
        base = os.path.abspath(target_storage)
        rows = tconn.execute("SELECT id, storage_path FROM source_files").fetchall()
        for fid, old in rows:
            old = str(old or "")
            if source_storage and (old == source_storage or old.startswith(source_storage + os.sep)):
                rel = os.path.relpath(old, source_storage)
            elif "managed_storage/" in old:
                rel = old.split("managed_storage/", 1)[1]
            else:
                rel = os.path.basename(old)
            new_path = os.path.join(base, rel)
            tconn.execute("UPDATE source_files SET storage_path=%s WHERE id=%s", (new_path, fid))
    finally:
        tconn.close()
    return {"target_db": target_db, "target_storage": os.path.abspath(target_storage),
            "target_projects": os.path.abspath(target_projects),
            "target_artifacts": os.path.abspath(target_artifacts),
            "target_audit": os.path.abspath(target_audit) if target_audit else None}


def verify_restore(*, settings: Settings, target_db: str, target_storage: str,
                   target_projects: str, target_artifacts: str) -> Dict[str, Any]:
    target = dataclasses.replace(settings, pg_db=target_db)
    from ..db import connect
    conn = connect(target, autocommit=True)
    checks: List[Dict[str, Any]] = []
    try:
        for sql, label in [
            ("SELECT count(*) FROM sources", "sources"),
            ("SELECT count(*) FROM documents", "documents"),
            ("SELECT count(*) FROM chunks", "chunks"),
            ("SELECT count(*) FROM knowledge_evidence", "evidence"),
            ("SELECT count(*) FROM evidence_reviews", "reviews"),
        ]:
            checks.append({"check": label, "value": conn.execute(sql).fetchone()[0]})
        blobs = conn.execute("SELECT id,sha256,storage_path FROM source_files").fetchall()
        for fid, sha, path in blobs:
            if not os.path.isfile(path):
                raise BackupError("恢复后的 Blob 不存在：%s" % path)
            if _sha(path) != sha:
                raise BackupError("恢复后的 Blob SHA256 不匹配：%s" % fid)
        checks.append({"check": "source_blobs", "value": len(blobs)})
        if not os.path.isdir(target_projects):
            raise BackupError("恢复后的项目目录不存在")
        project_files = []
        for pid in sorted(os.listdir(target_projects)):
            p = os.path.join(target_projects, pid, "project.json")
            if not os.path.isfile(p):
                continue
            with open(p, encoding="utf-8") as fh:
                project = json.load(fh)
            for src in project.get("sources", []):
                sid = src.get("source_id")
                row = conn.execute("SELECT 1 FROM sources WHERE id=%s", (sid,)).fetchone()
                if not row:
                    raise BackupError("项目 %s 引用了不存在的 source %s" % (pid, sid))
                for doc in [src.get("document_id")] if src.get("document_id") else []:
                    drow = conn.execute("SELECT 1 FROM documents WHERE id=%s", (doc,)).fetchone()
                    if not drow:
                        raise BackupError("项目 %s 引用了不存在的 document %s" % (pid, doc))
            for eid in (project.get("evidence_meta") or {}):
                if not conn.execute("SELECT 1 FROM knowledge_evidence WHERE id=%s", (eid,)).fetchone():
                    raise BackupError("项目 %s 引用了不存在的 evidence %s" % (pid, eid))
            for report in project.get("report_versions", []):
                version = report.get("version")
                md = os.path.join(target_projects, pid, "reports", "v%s.md" % version)
                js = os.path.join(target_projects, pid, "reports", "v%s.json" % version)
                if not os.path.isfile(md) or not os.path.isfile(js):
                    raise BackupError("项目 %s 的报告文件缺失：v%s" % (pid, version))
            project_files.append(pid)
    finally:
        conn.close()
    return {"target_db": target_db, "counts": checks, "projects": project_files,
            "ok": True}
