"""UNSHELTERED v1：文件化 Research Project 生命周期。

边界：
- 研究项目元数据、来源关联、冲突、报告版本保存在项目目录（JSON）；
- 资料/解析/证据仍在现有 PostgreSQL 业务表；
- 不新增 Migration，不把项目元数据塞进数据库；
- 项目目录可备份；不覆盖已有研究材料。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

STATUSES = ("created", "collecting", "parsing", "extracting", "reviewing",
            "cross_checking", "reporting", "completed", "blocked")


class ProjectError(RuntimeError):
    pass


_REPORT_LOCKS = {}
_REPORT_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def _report_lock(base: str):
    key = os.path.abspath(base)
    with _REPORT_LOCKS_GUARD:
        lock = _REPORT_LOCKS.setdefault(key, threading.RLock())
    with lock:
        os.makedirs(base, exist_ok=True)
        lock_path = os.path.join(base, ".report.lock")
        fh = open(lock_path, "a+")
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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slug(text: str) -> str:
    value = re.sub(r"[^0-9A-Za-z_-]+", "-", text.strip())[:40].strip("-")
    return value or "project"


def _root(root: Optional[str] = None) -> str:
    return os.path.abspath(root or os.environ.get("UNSHELTERED_PROJECTS_DIR", "data/projects"))


def _path(root: str, project_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        raise ProjectError("非法 project_id")
    return os.path.join(_root(root), project_id)


def _write_json(path: str, value: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp." + uuid.uuid4().hex
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(value, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def create_project(*, name: str, research_question: str, goals: str = "",
                   scope: str = "", method: str = "", root: Optional[str] = None,
                   actor: str = "web") -> Dict[str, Any]:
    if not name.strip() or not research_question.strip():
        raise ProjectError("项目名称和研究问题不能为空")
    project_id = "%s-%s" % (_slug(name), uuid.uuid4().hex[:8])
    base = _path(root, project_id)
    os.makedirs(base, exist_ok=True)
    now = _now()
    project = {
        "project_id": project_id, "name": name.strip(),
        "research_question": research_question.strip(),
        "goals": goals.strip(), "scope": scope.strip(), "method": method.strip(),
        "status": "created", "sources": [], "documents": [],
        "evidence_meta": {}, "conflicts": [], "unresolved": [],
        "report_versions": [], "created_at": now, "updated_at": now,
        "created_by": actor, "events": [],
    }
    _append_event(project, "project.created", actor, {"name": name})
    _write_json(os.path.join(base, "project.json"), project)
    return project


def _append_event(project: Dict[str, Any], action: str, actor: str,
                  detail: Optional[Dict[str, Any]] = None) -> None:
    project.setdefault("events", []).append(
        {"at": _now(), "action": action, "actor": actor, "detail": detail or {}})
    project["updated_at"] = _now()


def archive_project(project_id: str, *, actor: str = "web", reason: str = "",
                    root: Optional[str] = None) -> Dict[str, Any]:
    """Safely archive a project; never delete project JSON or source relations."""
    with mutate_project(project_id, root) as p:
        if p.get("archived_at"):
            return get_project(project_id, root)
        p["archived_prior_status"] = p.get("status", "created")
        p["status"] = "archived"
        p["archived_at"] = _now()
        _append_event(p, "project.archived", actor,
                      {"reason": reason, "prior_status": p["archived_prior_status"]})
    return get_project(project_id, root)


def restore_project(project_id: str, *, actor: str = "web", reason: str = "",
                    root: Optional[str] = None) -> Dict[str, Any]:
    with mutate_project(project_id, root) as p:
        if not p.get("archived_at"):
            return get_project(project_id, root)
        p["status"] = p.get("archived_prior_status") or "created"
        p.pop("archived_at", None)
        p.pop("archived_prior_status", None)
        _append_event(p, "project.restored", actor, {"reason": reason})
    return get_project(project_id, root)


def list_projects(root: Optional[str] = None, include_archived: bool = False) -> List[Dict[str, Any]]:
    base = _root(root)
    if not os.path.isdir(base):
        return []
    projects = []
    for name in sorted(os.listdir(base)):
        try:
            p = _read_json(os.path.join(base, name, "project.json"))
        except (OSError, ValueError):
            p = None
        if p and (include_archived or not p.get("archived_at")):
            projects.append(p)
    return projects


def get_project(project_id: str, root: Optional[str] = None) -> Dict[str, Any]:
    p = _read_json(os.path.join(_path(root, project_id), "project.json"))
    if not p:
        raise ProjectError("研究项目不存在：%s" % project_id)
    return p


def _write_project(project: Dict[str, Any], root: Optional[str] = None) -> Dict[str, Any]:
    project["updated_at"] = _now()
    _write_json(os.path.join(_path(root, project["project_id"]), "project.json"), project)
    return project


def save_project(project: Dict[str, Any], root: Optional[str] = None) -> Dict[str, Any]:
    base = _path(root, project["project_id"])
    with _report_lock(base):
        return _write_project(project, root)


@contextlib.contextmanager
def mutate_project(project_id: str, root: Optional[str] = None):
    base = _path(root, project_id)
    with _report_lock(base):
        p = get_project(project_id, root)
        yield p
        _write_project(p, root)


def update_project(project_id: str, *, name: Optional[str] = None,
                   research_question: Optional[str] = None,
                   goals: Optional[str] = None, scope: Optional[str] = None,
                   method: Optional[str] = None, actor: str = "web",
                   root: Optional[str] = None) -> Dict[str, Any]:
    with mutate_project(project_id, root) as p:
        changed = {}
        for key, value in (("name", name), ("research_question", research_question),
                           ("goals", goals), ("scope", scope), ("method", method)):
            if value is not None:
                value = value.strip()
                if key in ("name", "research_question") and not value:
                    raise ProjectError("%s 不能为空" % key)
                p[key] = value
                changed[key] = value
        _append_event(p, "project.updated", actor, changed)
    return get_project(project_id, root)


def update_status(project_id: str, status: str, *, actor: str = "web",
                 root: Optional[str] = None) -> Dict[str, Any]:
    if status not in STATUSES:
        raise ProjectError("非法项目状态：%s" % status)
    with mutate_project(project_id, root) as p:
        p["status"] = status
        _append_event(p, "project.status", actor, {"status": status})
    return get_project(project_id, root)


def add_source(project_id: str, *, source_id: str, source_file_id: str,
               document_id: Optional[str] = None, title: str = "",
               kind: str = "", actor: str = "web",
               root: Optional[str] = None) -> Dict[str, Any]:
    item = {"source_id": source_id, "source_file_id": source_file_id,
            "document_id": document_id, "title": title, "kind": kind,
            "added_at": _now(), "parse_status": "parsed" if document_id else "pending",
            "added_by": actor}
    with mutate_project(project_id, root) as p:
        p.setdefault("sources", [])
        p["sources"] = [x for x in p["sources"] if x.get("source_id") != source_id] + [item]
        if document_id:
            p.setdefault("documents", [])
            if document_id not in p["documents"]:
                p["documents"].append(document_id)
        p["status"] = "collecting"
        _append_event(p, "project.source.added", actor,
                      {"source_id": source_id, "document_id": document_id})
    return get_project(project_id, root)


def set_document(project_id: str, source_id: str, document_id: str,
                 *, parse_status: str = "parsed", actor: str = "web",
                 root: Optional[str] = None) -> Dict[str, Any]:
    with mutate_project(project_id, root) as p:
        for item in p.get("sources", []):
            if item.get("source_id") == source_id:
                item["document_id"] = document_id
                item["parse_status"] = parse_status
        if document_id not in p.setdefault("documents", []):
            p["documents"].append(document_id)
        p["status"] = "parsing" if parse_status == "pending" else "collecting"
        _append_event(p, "project.document.set", actor,
                      {"source_id": source_id, "document_id": document_id,
                       "parse_status": parse_status})
    return get_project(project_id, root)


def add_evidence_meta(project_id: str, evidence_id: str, *, root: Optional[str] = None,
                      **meta) -> Dict[str, Any]:
    with mutate_project(project_id, root) as p:
        current = dict(p.setdefault("evidence_meta", {}).get(evidence_id) or {})
        current.update(meta)
        p["evidence_meta"][evidence_id] = current
        _append_event(p, "project.evidence.meta", "web", {"evidence_id": evidence_id})
    return get_project(project_id, root)


def add_unresolved(project_id: str, text: str, actor: str = "web") -> Dict[str, Any]:
    text = text.strip()
    if text:
        with mutate_project(project_id) as p:
            p.setdefault("unresolved", []).append({"text": text, "at": _now(), "actor": actor})
            _append_event(p, "project.unresolved.added", actor, {"text": text})
    return get_project(project_id)


def save_report(project_id: str, *, markdown: str, structured: Dict[str, Any],
                actor: str = "web", root: Optional[str] = None) -> Dict[str, Any]:
    base = _path(root, project_id)
    with _report_lock(base):
        p = get_project(project_id, root)
        version = len(p.get("report_versions", [])) + 1
        report_dir = os.path.join(base, "reports")
        os.makedirs(report_dir, exist_ok=True)
        md_path = os.path.join(report_dir, "v%d.md" % version)
        json_path = os.path.join(report_dir, "v%d.json" % version)
        md_tmp = md_path + ".tmp." + uuid.uuid4().hex
        with open(md_tmp, "w", encoding="utf-8") as fh:
            fh.write(markdown)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(md_tmp, md_path)
        _write_json(json_path, {"version": version, "markdown": markdown,
                                "structured": structured, "created_at": _now(),
                                "created_by": actor})
        p.setdefault("report_versions", []).append({
            "version": version, "markdown_path": md_path, "json_path": json_path,
            "created_at": _now(), "status": "draft"})
        p["status"] = "reporting"
        _append_event(p, "project.report.saved", actor, {"version": version})
        return _write_project(p, root)


def get_report(project_id: str, version: int, root: Optional[str] = None) -> Dict[str, Any]:
    p = get_project(project_id, root)
    for item in p.get("report_versions", []):
        if int(item.get("version")) == int(version):
            return _read_json(item["json_path"]) or {}
    raise ProjectError("报告版本不存在：v%s" % version)


def edit_report(project_id: str, version: int, *, markdown: str, actor: str = "human",
                root: Optional[str] = None) -> Dict[str, Any]:
    """人工编辑报告：创建新版本，绝不原地修改已保存版本。"""
    old = get_report(project_id, version, root)
    if not markdown.strip():
        raise ProjectError("报告正文不能为空")
    structured = dict(old.get("structured") or {})
    structured["edited_from"] = int(version)
    structured["manual_edit"] = True
    structured["status"] = "draft"
    return save_report(project_id, markdown=markdown, structured=structured,
                       actor=actor, root=root)
