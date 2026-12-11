"""UNSHELTERED v1 Web 工作台（标准库实现，无新增框架依赖）。

边界：
- 只把现有 services 暴露成最小 Web 流程；
- 项目元数据文件化；资料/解析/证据仍走现有 PostgreSQL 服务；
- 无 DeepSeek Key 时 AI 提取按钮 fail-closed，不伪造候选；
- 不写持久库以外的任何新表，不执行 Migration。
"""
from __future__ import annotations

import base64
import cgi
from datetime import date
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import signal
import tempfile
import threading
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import load_settings
from . import ui
from .db import connect
from .services import projects as proj
from .services.evidence_store import (
    EvidenceStoreError, latest_review, list_candidates, persist_candidates,
    promote_candidate, record_review, revise_evidence,
)
from .services.evidence_extract import (
    BUILTIN_PROMPT, BUILTIN_PROMPT_VERSION, EXTRACT_CONFIG_VERSION,
    ExtractOptions, build_gateway, extract_evidence, extraction_task_key,
)
from .services.ingest import ExternalId, SourceSpec, ingest
from .services.knowledge_import import import_items
from .services.parse import parse_document
from .services.reviewer_identity import current_reviewer
from .services import auth as local_auth
from .modelconfig import ModelConfigError

PROJECTS_ROOT = os.environ.get("UNSHELTERED_PROJECTS_DIR", "data/projects")
STORAGE_ROOT = os.environ.get("UNSHELTERED_STORAGE_DIR", "managed_storage")
STATIC_ROOT = os.path.join(os.path.dirname(__file__), "static")
MAX_BODY = 40 * 1024 * 1024
CSRF_TOKEN = secrets.token_urlsafe(32)
ALLOWED_HOSTS = set()


class MultiForm(dict):
    """URL-encoded form that preserves repeated fields but keeps fget() compatible."""
    def getfirst(self, key, default=""):
        value = self.get(key, default)
        if isinstance(value, list):
            return value[0] if value else default
        return value

    def getlist(self, key):
        value = self.get(key, [])
        return list(value) if isinstance(value, list) else ([value] if value else [])

CSS = """
:root{--ink:#111;--paper:#f4f1e8;--accent:#d6211f;--muted:#666;--line:#111}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace}
header{border-bottom:3px solid var(--line);padding:18px 28px;display:flex;justify-content:space-between;align-items:baseline;gap:20px}
header a{color:var(--ink);text-decoration:none}.brand{font-size:22px;font-weight:800;letter-spacing:.06em}
nav a{margin-left:16px;text-transform:uppercase;font-size:12px;letter-spacing:.06em}
main{max-width:1280px;margin:0 auto;padding:26px 28px 70px}
h1{font-size:34px;line-height:1.05;margin:0 0 18px;letter-spacing:-.02em}h2{font-size:20px;margin:30px 0 12px;border-bottom:2px solid var(--line);padding-bottom:6px}
h3{font-size:15px;margin:18px 0 8px}.grid{display:grid;grid-template-columns:repeat(12,1fr);gap:16px}
.card{border:2px solid var(--line);background:#fff;padding:16px;grid-column:span 4;min-width:0}
.card.wide{grid-column:span 8}.card.full{grid-column:span 12}.meta{color:var(--muted);font-size:12px}
table{width:100%;border-collapse:collapse;background:#fff;font-size:13px}th,td{border:1px solid var(--line);padding:8px;text-align:left;vertical-align:top}th{background:var(--ink);color:var(--paper);font-size:11px;text-transform:uppercase;letter-spacing:.05em}
input,textarea,select{font:inherit;background:#fff;border:2px solid var(--line);padding:8px;width:100%;margin:3px 0 10px}
button{font:inherit;font-weight:700;background:var(--accent);color:#fff;border:2px solid var(--line);padding:9px 14px;cursor:pointer;text-transform:uppercase;letter-spacing:.04em}
button.alt{background:#fff;color:var(--ink)}button.small{padding:5px 8px;font-size:11px}
.tag{display:inline-block;border:1px solid var(--line);padding:1px 6px;font-size:11px;margin:1px 3px 1px 0;background:#fff}
.tag.ok{background:#d9f2d9}.tag.pending{background:#fff2b8}.tag.bad{background:#ffd4d2}
pre{white-space:pre-wrap;background:#fff;border:2px solid var(--line);padding:14px;overflow:auto}
details{border:1px solid var(--line);background:#fff;margin:8px 0;padding:8px}summary{cursor:pointer;font-weight:700}
a{color:var(--accent)}.rule{border-top:2px solid var(--line);margin:20px 0}.notice{border-left:8px solid var(--accent);padding:10px 14px;background:#fff;margin:12px 0}
@media(max-width:800px){.card,.card.wide{grid-column:span 12}header{display:block}nav{margin-top:10px}nav a{margin:0 12px 0 0}}
"""

def esc(v):
    return html.escape("" if v is None else str(v), quote=True)


def fget(form, key, default=""):
    if hasattr(form, "get") and not hasattr(form, "getfirst"):
        return form.get(key, default)
    if key in form:
        return form.getfirst(key)
    return default

def page(title, body, project=None, active="", project_active=""):
    body = body.replace("</form>", "<input type='hidden' name='csrf_token' value='%s'></form>" % ui.esc(CSRF_TOKEN))
    return ui.shell(title=title, body=body, project=project, active=active,
                    project_active=project_active)


def _inline(text: str) -> str:
    import re as _re
    return _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", ui.esc(text))


def md_html(markdown: str) -> str:
    """极简报告渲染：标题/列表/段落；不做 markdown 之外的推断。"""
    out, in_list = [], False
    for raw in (markdown or "").splitlines():
        line = raw.rstrip()
        if not line:
            if in_list:
                out.append("</ul>"); in_list = False
            continue
        if line.startswith("### "):
            if in_list: out.append("</ul>"); in_list = False
            out.append("<h3>%s</h3>" % ui.esc(line[4:]))
        elif line.startswith("## "):
            if in_list: out.append("</ul>"); in_list = False
            out.append("<h2>%s</h2>" % ui.esc(line[3:]))
        elif line.startswith("# "):
            if in_list: out.append("</ul>"); in_list = False
            out.append("<h1>%s</h1>" % ui.esc(line[2:]))
        elif line.startswith("- "):
            if not in_list: out.append("<ul>"); in_list = True
            out.append("<li>%s</li>" % _inline(line[2:]))
        else:
            if in_list: out.append("</ul>"); in_list = False
            out.append("<p>%s</p>" % _inline(line))
    if in_list: out.append("</ul>")
    return "".join(out)

def _safe_error(exc):
    from .db import DatabaseUnavailable
    from .services.evidence_store import EvidenceStoreError
    from .services.ingest import IngestError
    from .services.parse import ParseError
    from .services.findings import FindingError
    from .services.conflicts import ConflictError
    from .services.reports import ReportError
    from .services.auth import AuthError
    from .services.retrieval_candidates import RetrievalCandidateError
    if isinstance(exc, (ValueError, proj.ProjectError, EvidenceStoreError,
                        IngestError, ParseError, FindingError, ConflictError,
                        ReportError, AuthError, RetrievalCandidateError)):
        return str(exc)
    if isinstance(exc, DatabaseUnavailable):
        return "数据库不可用。请确认 PostgreSQL 已启动，检查 .env 中的连接设置。"
    traceback.print_exc()
    return "操作失败。内部错误已记录到服务日志；请重试，若持续失败请查看日志。"


def conn_ctx():
    return connect(load_settings(), autocommit=True)


def _reviewer_label(value=None):
    """UI 只显示角色，不展示本机账号名；审计记录仍保留真实 reviewer。"""
    value = value or current_reviewer()["reviewer"]
    return "local:researcher" if str(value).startswith("local:") else str(value)

def _source_ids(project):
    return [x["source_id"] for x in project.get("sources", []) if x.get("source_id")]

def _summarize(conn, project):
    sids = _source_ids(project)
    result = {"sources": len(project.get("sources", [])),
              "documents": len(project.get("documents", [])),
              "units": 0, "evidence": 0, "pending": 0, "accepted": 0,
              "rejected": 0, "needs_revision": 0, "candidates": 0,
              "conflicts": 0, "unresolved_conflicts": 0, "formal_reports": 0}
    try:
        result["formal_reports"] = conn.execute(
            "SELECT count(*) FROM reports WHERE project_id=%s",
            (project["project_id"],)).fetchone()[0]
    except Exception:
        result["formal_reports"] = 0
    try:
        from .services.conflicts import list_conflicts
        conf = list_conflicts(conn, project["project_id"])
        result["conflicts"] = len(conf)
        result["unresolved_conflicts"] = sum(1 for c in conf if c["status"] == "unresolved")
    except Exception:
        pass
    if not sids:
        return result
    result["units"] = conn.execute(
        "SELECT count(*) FROM knowledge_units WHERE source_id = ANY(%s)", (sids,)).fetchone()[0]
    active = """NOT EXISTS (SELECT 1 FROM knowledge_evidence x WHERE x.supersedes_evidence_id=e.id)"""
    result["evidence"] = conn.execute(
        """SELECT count(*) FROM knowledge_evidence e JOIN knowledge_units u
           ON u.id=e.knowledge_unit_id WHERE u.source_id = ANY(%s) AND """ + active, (sids,)).fetchone()[0]
    rows = conn.execute(
        """SELECT coalesce(r.decision,'pending_review'),count(*) FROM knowledge_evidence e
           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           LEFT JOIN v_evidence_latest_review r ON r.evidence_id=e.id
           WHERE u.source_id = ANY(%s) AND """ + active + " GROUP BY 1", (sids,)).fetchall()
    for decision, count in rows:
        if decision == "pending_review": result["pending"] += count
        elif decision in result: result[decision] += count
    result["candidates"] = conn.execute(
        "SELECT count(*) FROM extraction_candidates WHERE source_id = ANY(%s)",
        (sids,)).fetchone()[0]
    return result

def _evidence_rows(conn, project):
    sids = _source_ids(project)
    if not sids:
        return []
    rows = conn.execute(
        """SELECT e.id,e.quote,e.locator,e.stance,u.code,u.statement,u.source_id,
                  s.title,d.id,r.decision,r.reviewer,r.reason,c.id,
                  (SELECT x.id FROM knowledge_evidence x WHERE x.supersedes_evidence_id=e.id LIMIT 1),
                  e.supersedes_evidence_id
           FROM knowledge_evidence e JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           JOIN chunks c ON c.id=e.chunk_id JOIN documents d ON d.id=c.document_id
           JOIN sources s ON s.id=u.source_id
           LEFT JOIN v_evidence_latest_review r ON r.evidence_id=e.id
           WHERE u.source_id = ANY(%s) ORDER BY e.created_at DESC, e.id DESC""", (sids,)).fetchall()
    out = []
    meta = project.get("evidence_meta", {})
    for r in rows:
        out.append({"evidence_id": str(r[0]), "quote": r[1], "locator": r[2],
                    "stance": r[3], "code": r[4], "statement": r[5],
                    "source_id": str(r[6]), "source_title": r[7], "document_id": str(r[8]),
                    "decision": r[9] or "pending_review", "reviewer": r[10],
                    "reason": r[11], "chunk_id": str(r[12]),
                    "superseded_by": str(r[13]) if r[13] else None,
                    "supersedes": str(r[14]) if r[14] else None,
                    "meta": meta.get(str(r[0]), {})})
    return out

def _finding_project(conn, finding_id):
    row = conn.execute("SELECT project_id FROM research_findings WHERE id=%s",
                       (finding_id,)).fetchone()
    if not row:
        raise ValueError("Finding 不存在")
    return row[0]


def _assert_document_project(conn, project, document_id):
    """Document 必须属于项目的已绑定 Source；用于 extract / OCR 等入口。"""
    from .services.project_sources import ProjectBindingError, assert_source
    if not project.get("project_id"):
        raise ValueError("项目缺少 project_id")
    row = conn.execute("SELECT source_id FROM documents WHERE id=%s",
                       (document_id,)).fetchone()
    if not row:
        raise ValueError("文档不存在")
    try:
        assert_source(conn, project["project_id"], str(row[0]))
    except ProjectBindingError as exc:
        raise ValueError("文档不属于当前研究项目，拒绝处理") from None
    return str(row[0])


def _assert_evidence_project(conn, project, evidence_id):
    from .services.project_sources import ProjectBindingError, assert_source
    row = conn.execute("""SELECT u.source_id FROM knowledge_evidence e
                          JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                          WHERE e.id=%s""", (evidence_id,)).fetchone()
    if not row:
        raise ValueError("Evidence 不存在")
    try:
        if not project.get("project_id"):
            raise ValueError("项目缺少 project_id")
        assert_source(conn, project["project_id"], str(row[0]))
    except ProjectBindingError as exc:
        raise ValueError("Evidence 不属于当前研究项目，拒绝审核/修订") from None


def _assert_candidate_project(conn, project, candidate_key):
    from .services.project_sources import ProjectBindingError, assert_source
    row = conn.execute(
        "SELECT source_id FROM extraction_candidates WHERE candidate_key=%s",
        (candidate_key,)).fetchone()
    if not row:
        raise ValueError("Candidate 不存在")
    try:
        if not project.get("project_id"):
            raise ValueError("项目缺少 project_id")
        assert_source(conn, project["project_id"], str(row[0]))
    except ProjectBindingError as exc:
        raise ValueError("Candidate 不属于当前研究项目") from None


def _documents(conn, project):
    """项目当前文档：优先用 DB 的 project_sources + is_current（重解析后仍可见），
    没有正式绑定时回退到项目 JSON（legacy 项目）。"""
    pid = project.get("project_id")
    rows = conn.execute(
        """SELECT d.id,s.title,d.page_count,d.created_at,sf.id
           FROM documents d JOIN sources s ON s.id=d.source_id
           LEFT JOIN source_files sf ON sf.id=d.source_file_id
           WHERE d.is_current AND d.source_id IN
                 (SELECT source_id FROM project_sources WHERE project_id=%s)
           ORDER BY d.created_at DESC""", (pid,)).fetchall() if pid else []
    if not rows:
        dids = [x for x in project.get("documents", []) if x]
        if not dids:
            return []
        rows = conn.execute(
            """SELECT d.id,s.title,d.page_count,d.created_at,sf.id
               FROM documents d JOIN sources s ON s.id=d.source_id
               LEFT JOIN source_files sf ON sf.id=d.source_file_id
               WHERE d.id = ANY(%s) ORDER BY d.created_at DESC""", (dids,)).fetchall()
    return [{"document_id": str(r[0]), "title": r[1], "pages": r[2],
             "created_at": r[3].isoformat() if r[3] else "",
             "source_file_id": str(r[4]) if r[4] else ""} for r in rows]

def _chunks(conn, document_id):
    rows = conn.execute(
        """SELECT id,ordinal,page_start,page_end,locator,body,kind
           FROM chunks WHERE document_id=%s ORDER BY ordinal""", (document_id,)).fetchall()
    return [{"chunk_id": str(r[0]), "ordinal": r[1], "page_start": r[2],
             "page_end": r[3], "locator": r[4], "body": r[5] or "", "kind": r[6]} for r in rows]

def _candidates(conn, project):
    sids = _source_ids(project)
    if not sids: return []
    rows = conn.execute(
        """SELECT c.candidate_key,c.quote,c.statement,c.evidence_type,c.validation_status,c.created_at,
                  oc.model, er.prompt_version_id
           FROM extraction_candidates c
           LEFT JOIN LATERAL (
               SELECT mc.model FROM extraction_run_calls erc
               JOIN model_calls mc ON mc.request_id=erc.model_call_request_id
               WHERE erc.extraction_run_id=c.extraction_run_id
               ORDER BY erc.call_order LIMIT 1
           ) oc ON true
           LEFT JOIN extraction_runs er ON er.id=c.extraction_run_id
           WHERE c.source_id = ANY(%s) ORDER BY c.created_at DESC""", (sids,)).fetchall()
    return [{"candidate_key": r[0], "quote": r[1], "statement": r[2],
             "evidence_type": r[3], "validation_status": r[4],
             "created_at": r[5].isoformat() if r[5] else "",
             "model": r[6], "prompt_version_id": str(r[7]) if r[7] else None} for r in rows]


def _next_action(s, p):
    if not p.get("sources"):
        return "导入第一份研究资料", "/p/%s/sources" % p["project_id"]
    if not p.get("documents"):
        return "检查解析状态并完成解析", "/p/%s/sources" % p["project_id"]
    if s.get("pending", 0) + s.get("needs_revision", 0):
        return "审核或修订待处理的 Evidence", "/p/%s/review" % p["project_id"]
    if s.get("accepted", 0) == 0:
        if s.get("evidence", 0) == 0:
            return "在文档中添加第一条候选证据", ("/p/%s/reader" % p["project_id"]) if p.get("documents") else ("/p/%s/sources" % p["project_id"])
        return "至少接受一条 Evidence 后再生成报告", "/p/%s/analysis" % p["project_id"]
    if s.get("unresolved_conflicts", 0):
        return "处理未解决的跨来源争议", "/p/%s/analysis" % p["project_id"]
    if not p.get("report_versions") and not s.get("formal_reports"):
        return "从已确认 Finding 生成正式报告", "/p/%s/reports" % p["project_id"]
    return "查看正式报告与版本", "/p/%s/reports" % p["project_id"]


def _recent(projects, limit=10):
    rows = []
    for p in projects:
        for e in p.get("events", []):
            rows.append((e.get("at", ""), p, e))
    rows.sort(key=lambda x: x[0], reverse=True)
    return rows[:limit]


def _project_stats(conn, projects):
    stats = {}
    for p in projects:
        try:
            stats[p["project_id"]] = _summarize(conn, p)
        except Exception:
            stats[p["project_id"]] = {"sources": len(p.get("sources", [])), "documents": len(p.get("documents", [])),
                                      "units": 0, "evidence": 0, "pending": 0, "accepted": 0,
                                      "rejected": 0, "needs_revision": 0, "candidates": 0}
    return stats


def _events_html(projects, limit=10):
    rows = _recent(projects, limit)
    if not rows:
        return ui.empty("No activity yet.", "<p class='meta'>Create a project and add a source.</p>")
    return "".join("<tr><td class='meta'>%s</td><td><a href='/p/%s'>%s</a></td><td>%s</td><td class='meta'>%s</td></tr>" % (
        ui.esc(at[:19]), ui.esc(p["project_id"]), ui.esc(p["name"]), ui.esc(e.get("action")),
        ui.esc(e.get("actor"))) for at, p, e in rows)


def _sources_table(p):
    rows = "".join("<tr><td>%s</td><td class='meta'>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(x.get("title")), ui.esc(x.get("source_id")), ui.esc(x.get("kind")),
        ui.status_tag(x.get("parse_status") or "pending"),
        ("<a href='/p/%s/doc/%s'>open reader</a>" % (p["project_id"], ui.esc(x.get("document_id"))))
        if x.get("document_id") else "<span class='meta'>no document</span>") for x in p.get("sources", []))
    return "<table><thead><tr><th>Source</th><th>ID</th><th>Kind</th><th>Parse</th><th>Reader</th></tr></thead><tbody>%s</tbody></table>" % (
        rows or "<tr><td colspan='5'>No sources.</td></tr>")


def home(conn, projects):
    stats = _project_stats(conn, projects)
    total = {k: sum(x.get(k, 0) for x in stats.values()) for k in ("sources", "documents", "evidence", "pending", "accepted")}
    rows = "".join("""<article class='home-project'>
      <div class='code'>%s</div>
      <div><h3><a href='/p/%s'>%s</a></h3>
        <p class='meta'>%s</p><div>%s</div></div>
      <div class='stats'><span>%s 资料</span><span>%s 证据</span><span>%s 待处理</span></div>
    </article>""" % (
        ui.esc(p["project_id"]), ui.esc(p["project_id"]), ui.esc(p["name"]),
        ui.esc(p["research_question"]), ui.status_tag(p.get("status")),
        stats.get(p["project_id"], {}).get("sources", 0),
        stats.get(p["project_id"], {}).get("evidence", 0),
        stats.get(p["project_id"], {}).get("pending", 0)) for p in projects)
    body = """<div class='home-mast'>
      <div><div class='eyebrow'>Workspace / Portfolio</div>
        <div class='display'>研究<br><em>仪器</em></div>
        <p class='lede'>从资料进入，到原文定位，再到可审核的证据与研究判断。工作台只呈现当前研究状态，不制造无关指标。</p></div>
      <div class='mast-right'><b>%d</b>个项目<br><b>%d</b>条待审<br><b>%d</b>条证据</div>
    </div>""" % (len(projects), total["pending"], total["evidence"])
    body += """<div class='workspace-hero'>
      <section class='lead'><p class='lede'>材料 → 原文 → 证据 → 研究发现 → 报告版本。当前研究状态在这里汇总。</p>
        <p class='meta'>%d 个项目 · %d 个来源 · %d 条证据 · %d 条待审</p></section>
      <aside class='side'><div class='metric'><div class='n'>%d</div><div class='l'>待处理证据</div></div>
        <div class='metric' style='margin-top:18px'><div class='n'>%d</div><div class='l'>正式来源</div></div>
        <div class='home-actions' style='margin-top:24px'><a href='/inbox'><span>收件箱</span><span>→</span></a>
        <a href='/search'><span>全局搜索</span><span>→</span></a><a href='/tasks'><span>任务与运行</span><span>→</span></a></div></aside>
    </div>""" % (len(projects), total["sources"], total["evidence"], total["pending"], total["pending"], total["sources"])
    body += "<div class='grid'><section class='col-8'><h2>最近研究项目</h2><div class='home-projects'>%s</div></section>" % (
        rows or ui.empty("还没有研究项目。", "<p class='meta'>在右侧创建第一个项目。</p>"))
    body += """<aside class='col-4'><div class='home-form'><h2>新建项目</h2><form method='post' action='/projects'>
      <label>名称<input name='name' required autocomplete='off'></label>
      <label>研究问题<textarea name='research_question' rows='3' required></textarea></label>
      <label>目标<textarea name='goals' rows='2'></textarea></label>
      <label>范围<input name='scope'></label>
      <label>方法<input name='method'></label>
      <button>创建研究项目</button></form>
      <p class='meta'>项目元数据保存在 JSON；来源与证据仍保存在现有数据库。</p></div></aside></div>"""
    body += "<h2>最近活动</h2><table><thead><tr><th>时间</th><th>项目</th><th>操作</th><th>操作者</th></tr></thead><tbody>%s</tbody></table>" % _events_html(projects)
    return page("Research Dashboard", body, active="/")


def dashboard(conn, p):
    s = _summarize(conn, p)
    action, href = _next_action(s, p)
    body = ui.page_head("Project Workspace", p["name"], p["research_question"])
    body += "<div class='status-strip'>%s</div>" % "".join(
        "<div class='item'><div class='n'>%s</div><div class='l'>%s</div></div>" % (v, k) for k, v in
        (("status", ui.status_tag(p.get("status"))), ("sources", s["sources"]), ("documents", s["documents"]),
         ("evidence", s["evidence"]), ("review queue", s["pending"] + s.get("needs_revision", 0)), ("accepted", s["accepted"]),
         ("conflicts", s.get("conflicts", 0)), ("formal reports", s.get("formal_reports", 0))))
    body += "<div class='grid'><section class='panel col-8'><h2>Research brief</h2>"
    body += "<dl><dt class='meta'>Question</dt><dd>%s</dd><dt class='meta'>Goals</dt><dd>%s</dd><dt class='meta'>Scope</dt><dd>%s</dd><dt class='meta'>Method</dt><dd>%s</dd></dl>" % (
        ui.esc(p.get("research_question")), ui.esc(p.get("goals") or "—"), ui.esc(p.get("scope") or "—"), ui.esc(p.get("method") or "—"))
    body += "<p class='meta'>Created %s · updated %s</p></section>" % (ui.esc(p.get("created_at")), ui.esc(p.get("updated_at")))
    body += "<aside class='panel ink col-4'><div class='meta'>NEXT ACTION</div><h2 style='border-color:#e6e0d2'>%s</h2><p class='meta'>%s</p><p><a class='button alt' href='%s'>Open</a></p></aside></div>" % (
        ui.esc(action), ui.esc(p["project_id"]), ui.esc(href))
    body += "<div class='grid'><section class='panel col-8'><h2>Sources</h2>%s<p><a href='/p/%s/sources'>Source Library →</a></p></section>" % (
        _sources_table(p), p["project_id"])
    body += "<aside class='panel col-4'><h2>Documents</h2>%s<p><a href='/p/%s/reader'>Reader index →</a></p></aside></div>" % (
        "".join("<p><a href='/p/%s/doc/%s'>%s</a> <span class='meta'>%s pages</span></p>" % (
            p["project_id"], ui.esc(d["document_id"]), ui.esc(d["title"]), ui.esc(d["pages"])) for d in _documents(conn, p))
        or ui.empty("No parsed documents."), p["project_id"])
    body += "<div class='grid'><section class='panel col-6'><h2>Conflicts</h2><p class='meta'>%s unresolved</p><p><a href='/p/%s/analysis'>Analysis →</a></p></section>" % (
        s.get("unresolved_conflicts", 0), p["project_id"])
    body += "<section class='panel col-6'><h2>Reports</h2><p class='meta'>%s formal report(s) · %s legacy version(s)</p><p><a href='/p/%s/reports'>Formal reports →</a> · <a href='/p/%s/report'>Legacy digest</a></p></section></div>" % (
        s.get("formal_reports", 0), len(p.get("report_versions", [])), p["project_id"], p["project_id"])
    if not p.get("archived_at"):
        body += "<details><summary>Edit project metadata</summary><form method='post' action='/p/%s/edit'><label>Name<input name='name' value='%s'></label><label>Research question<textarea name='research_question'>%s</textarea></label><label>Goals<textarea name='goals'>%s</textarea></label><label>Scope<textarea name='scope'>%s</textarea></label><label>Method<textarea name='method'>%s</textarea></label><button class='small'>Save metadata</button></form></details>" % (
            p["project_id"], ui.esc(p.get("name")), ui.esc(p.get("research_question")), ui.esc(p.get("goals") or ""),
            ui.esc(p.get("scope") or ""), ui.esc(p.get("method") or ""))
    if p.get("archived_at"):
        body += "<form class='toolbar' method='post' action='/p/%s/restore'><button class='small'>Restore project</button><span class='meta'>archived %s</span></form>" % (p["project_id"], ui.esc(p.get("archived_at")))
    else:
        body += "<form class='toolbar' method='post' action='/p/%s/archive'><input name='reason' placeholder='archive reason'><button class='ghost small'>Archive project</button><span class='meta'>Non-destructive; data and reports remain.</span></form>" % p["project_id"]
    body += "<h2>Recent project activity</h2><table><thead><tr><th>When</th><th>Project</th><th>Action</th><th>Actor</th></tr></thead><tbody>%s</tbody></table>" % _events_html([p], 8)
    return page(p["name"], body, project=p, project_active="overview")



def rights_page(conn, p):
    """Explicit, per-source Rights review. No UNKNOWN -> ALLOWED transition is automatic."""
    from .services.source_rights import get_rights
    sources = p.get("sources", [])
    saved = False
    rows = []
    for s in sources:
        r = get_rights(conn, s["source_id"])
        ai = "allowed" if r.get("external_ai_processing_allowed") else "blocked"
        pub = "allowed" if r.get("external_publish_allowed") else "blocked"
        rows.append("""<tr><td><strong>%s</strong><div class='meta mono'>%s</div></td>
<td>%s</td><td>%s</td><td>%s</td><td>%s</td>
<td><form method='post' action='/p/%s/rights' class='rights-form'>
<input type='hidden' name='source_id' value='%s'>
<label>Status<select name='rights_status'>%s</select></label>
<label class='check'><input type='checkbox' name='external_ai_processing_allowed' value='1'%s> external AI</label>
<label class='check'><input type='checkbox' name='external_publish_allowed' value='1'%s> publish</label>
<label>Basis<input name='basis' value='%s' required></label>
<label>Notes<input name='notes' value='%s'></label>
<button class='small alt'>Save rights</button></form></td></tr>""" % (
            ui.esc(s.get("title") or s["source_id"]), ui.esc(s["source_id"]),
            ui.status_tag(r.get("rights_status", "unknown")), ui.tag(ai), ui.tag(pub),
            ui.esc(r.get("basis") or "—"), p["project_id"], ui.esc(s["source_id"]),
            "".join("<option value='%s'%s>%s</option>" % (
                ui.esc(x), " selected" if r.get("rights_status") == x else "", ui.esc(x))
                for x in ("unknown", "processing_allowed", "external_ai_processing_allowed",
                          "publication_allowed", "licensed", "open_license", "denied")),
            " checked" if r.get("external_ai_processing_allowed") else "",
            " checked" if r.get("external_publish_allowed") else "",
            ui.esc(r.get("basis") or ""), ui.esc(r.get("notes") or "")))
    body = ui.page_head("Project settings", "Source rights",
                        "权利状态只能由人明确设置；UNKNOWN 不会自动变成 ALLOWED。external AI 与 publication 分开控制。")
    body += "<div class='notice'><strong>当前项目绑定 %d 个 Source。</strong> 修改会写入现有 rights 服务并保留 recorded_by；不会自动扩大权限。</div>" % len(sources)
    body += "<section class='panel'><table><thead><tr><th>Source</th><th>Status</th><th>External AI</th><th>Publish</th><th>Basis</th><th>Edit</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join(rows) or "<tr><td colspan='6'>No bound sources.</td></tr>")
    return page("Source rights", body, project=p, project_active="rights")

def sources_page(p):
    body = ui.page_head("Source Library", "Sources", "内容寻址入库、解析状态和原始文档入口。")
    body += "<div class='grid'><section class='panel col-7'><h2>Registered sources</h2>%s</section>" % _sources_table(p)
    body += """<aside class='panel col-5'><h2>Ingest source</h2><form method='post' action='/p/%s/sources' enctype='multipart/form-data'>
      <label>File<input type='file' name='file' required></label><label>Title<input name='title' required></label>
      <div class='form-row'><div><label>Kind<select name='kind'><option>report</option><option>book</option><option>paper</option><option>news</option><option>data</option><option>interview</option></select></label></div>
      <div><label>Language<input name='language' value='zh'></label></div></div>
      <div class='form-row'><div><label>Year<input name='year' type='number' min='-3000' max='2200' placeholder='如 2024'></label></div>
      <div><label>Page count (book only)<input name='page_count' type='number'></label></div></div>
      <label>Parse now<select name='parse'><option value='1'>yes</option><option value='0'>no</option></select></label>
      <button>Ingest and parse</button></form>
      <p class='meta'>Existing ingest/parse services. No OCR for scanned files.</p></aside></div>""" % p["project_id"]
    body += "<h2>Parse and failure policy</h2><div class='notice warn'><p>Parse failures are recorded on the source row; a source with no document cannot be read or reviewed. Re-parse is available through the existing parse service, not through an auto-retry loop.</p></div>"
    body += "<section class='panel'><h2>A1 Project-Source binding</h2><form method='post' action='/p/%s/bind-sources'><input type='hidden' name='dry_run' value='1'><button class='alt small'>Preview backfill (dry run)</button></form><form method='post' action='/p/%s/bind-sources'><button class='small'>Apply binding for registered sources</button></form><p class='meta'>Backfill 只处理项目 JSON 中已有 source_id 的条目；dry-run 不写数据库。</p></section>" % (
        p["project_id"], p["project_id"])
    body += "<section class='panel'><h2>OCR an image-only PDF</h2><form method='post' action='/p/%s/ocr'><label>Source file ID<input name='source_file_id' required placeholder='uuid'></label><button>Run macOS Vision OCR</button></form><p class='meta'>Uses the local macOS Vision framework and PyMuPDF rasterization; no OCR model is downloaded. Page/chunk records enter the existing Document model.</p></section>" % p["project_id"]
    return page("Source Library", body, project=p, project_active="sources")



def graph_page(conn, p):
    """Project knowledge graph from real sources/evidence/findings/reports."""
    from .services.findings import list_findings
    sources = p.get("sources", [])
    ev = _evidence_rows(conn, p)[:80]
    findings = []
    try:
        findings = list_findings(conn, project_id=p["project_id"], limit=80)
    except Exception:
        pass
    reports = conn.execute("SELECT id,title FROM reports WHERE project_id=%s ORDER BY created_at",
                           (p["project_id"],)).fetchall()
    positions = {}
    for i, s in enumerate(sources):
        positions[("s", s["source_id"])] = (40, 50 + i * 44)
    for i, e in enumerate(ev):
        positions[("e", e["evidence_id"])] = (340, 50 + i * 32)
    for i, f in enumerate(findings):
        positions[("f", str(f["id"]))] = (640, 50 + i * 40)
    for i, r in enumerate(reports):
        positions[("r", str(r[0]))] = (940, 50 + i * 48)
    height = max(260, 80 + max(len(sources) * 44, len(ev) * 32, len(findings) * 40, len(reports) * 48))
    def node(kind, key, label, href, cls):
        if (kind, key) not in positions:
            return ""
        x, y = positions[(kind, key)]
        return ("<a href='%s'><rect class='g-node %s' x='%s' y='%s' width='240' height='24' rx='1'/>"
                "<text x='%s' y='%s' class='g-label'>%s</text></a>" % (
                    ui.esc(href), cls, x, y, x + 7, y + 16, ui.esc(label[:30])))
    nodes = "".join(node("s", s["source_id"], s.get("title") or s["source_id"],
                         "/p/%s/sources" % p["project_id"], "source") for s in sources)
    nodes += "".join(node("e", e["evidence_id"], e.get("statement") or e["evidence_id"],
                          "/p/%s/review?evidence_id=%s" % (p["project_id"], e["evidence_id"]),
                          "evidence") for e in ev)
    nodes += "".join(node("f", str(f["id"]), f.get("statement") or str(f["id"]),
                          "/findings/%s" % f["id"], "finding") for f in findings)
    nodes += "".join(node("r", str(r[0]), r[1], "/p/%s/reports/%s" % (p["project_id"], r[0]),
                          "report") for r in reports)
    edges = []
    for e in ev:
        a = positions.get(("s", e["source_id"])); b = positions.get(("e", e["evidence_id"]))
        if a and b:
            edges.append("<line class='g-edge' x1='%s' y1='%s' x2='%s' y2='%s'/>" % (a[0] + 240, a[1] + 12, b[0], b[1] + 12))
    ev_ids = [e["evidence_id"] for e in ev]
    if ev_ids:
        for fid, eid in conn.execute("""SELECT fe.finding_id,fe.evidence_id FROM finding_evidence fe
                 JOIN research_findings f ON f.id=fe.finding_id
                 WHERE f.project_id=%s AND fe.evidence_id = ANY(%s)""",
                 (p["project_id"], ev_ids)).fetchall():
            a = positions.get(("e", str(eid))); b = positions.get(("f", str(fid)))
            if a and b:
                edges.append("<line class='g-edge' x1='%s' y1='%s' x2='%s' y2='%s'/>" % (a[0] + 240, a[1] + 12, b[0], b[1] + 12))
    for rid, fid in conn.execute("""SELECT rv.report_id,rf.finding_id FROM report_findings rf
             JOIN report_versions rv ON rv.id=rf.report_version_id
             JOIN reports r ON r.id=rv.report_id WHERE r.project_id=%s""",
             (p["project_id"],)).fetchall():
        a = positions.get(("f", str(fid))); b = positions.get(("r", str(rid)))
        if a and b:
            edges.append("<line class='g-edge' x1='%s' y1='%s' x2='%s' y2='%s'/>" % (a[0] + 240, a[1] + 12, b[0], b[1] + 12))
    body = ui.page_head("Knowledge relations", "Project graph",
                        "节点与边只来自当前项目的 Source、Evidence、Finding 和 Report；点击节点进入对应业务对象。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>sources</div></div><div class='item'><div class='n'>%s</div><div class='l'>evidence</div></div><div class='item'><div class='n'>%s</div><div class='l'>findings</div></div><div class='item'><div class='n'>%s</div><div class='l'>reports</div></div></div>" % (
        len(sources), len(ev), len(findings), len(reports))
    body += "<div class='panel graph-wrap'><svg viewBox='0 0 1240 %s' role='img' aria-label='Project knowledge graph'>%s%s</svg></div>" % (
        height, "".join(edges), nodes)
    body += "<p class='meta'>边：Source → Evidence → Finding → Report。只显示当前项目已绑定 Source 的 Evidence；未确认候选不等于正式关系。</p>"
    return page("Project graph", body, project=p, project_active="analysis")

def reader_index(conn, p):
    docs = _documents(conn, p)
    rows = "".join("<article class='panel col-6'><div class='meta'>%s</div><h3>%s</h3><p class='meta'>%s pages</p><p><a class='button small' href='/p/%s/doc/%s'>Open reader</a></p></article>" % (
        ui.esc(d["document_id"]), ui.esc(d["title"]), ui.esc(d["pages"]), p["project_id"], ui.esc(d["document_id"])) for d in docs)
    body = ui.page_head("Document Reader", "Reader index", "选择一个已解析文档开始原文阅读和证据定位。")
    body += "<div class='grid'>%s</div>" % (rows or ui.empty("No parsed documents in this project.", "<p><a href='/p/%s/sources'>Add a source</a></p>" % p["project_id"]))
    return page("Reader index", body, project=p, project_active="reader")


def reader(conn, p, document_id, selected_chunk_id=None):
    # Document ownership is DB/project_sources based; old project JSON ids may be stale.
    from .services.project_sources import ProjectBindingError, assert_source
    row = conn.execute("SELECT source_id FROM documents WHERE id=%s", (document_id,)).fetchone()
    if not row:
        raise ValueError("document 不存在")
    try:
        assert_source(conn, p["project_id"], str(row[0]))
    except ProjectBindingError:
        if document_id not in p.get("documents", []):
            raise ValueError("document 不属于本项目") from None
    doc = conn.execute("""SELECT d.id,s.title,d.page_count,d.status,d.parser,
                                 d.source_file_id,sf.mime,s.id,d.source_file_id
                          FROM documents d JOIN sources s ON s.id=d.source_id
                          LEFT JOIN source_files sf ON sf.id=d.source_file_id
                          WHERE d.id=%s""", (document_id,)).fetchone()
    if not doc:
        raise ValueError("document 不存在")
    chunks = _chunks(conn, document_id)
    selected = next((c for c in chunks if c["chunk_id"] == selected_chunk_id), None) or (chunks[0] if chunks else None)
    doc_evidence = conn.execute("""SELECT e.id,e.quote,e.locator,e.stance,
              (SELECT decision FROM v_evidence_latest_review r WHERE r.evidence_id=e.id)
             FROM knowledge_evidence e JOIN chunks c ON c.id=e.chunk_id
             WHERE c.document_id=%s ORDER BY e.created_at DESC LIMIT 80""", (document_id,)).fetchall()
    pdf_url = "/p/%s/file/%s" % (p["project_id"], doc[5]) if doc[5] else ""
    is_pdf = bool(pdf_url) and (doc[6] or "").lower().startswith("application/pdf")
    toc = "".join("<a class='chunk-link' href='/p/%s/doc/%s?chunk=%s' data-chunk='%s' data-page='%s'><span class='mono'>%s</span> · %s <span class='meta'>%s</span></a>" % (
        p["project_id"], ui.esc(document_id), ui.esc(c["chunk_id"]), ui.esc(c["chunk_id"]),
        ui.esc(c["page_start"] or ""), ui.esc(c["locator"]), ui.esc(c["kind"]),
        ui.esc((c["body"] or "")[:52].replace("\n", " "))) for c in chunks[:500])
    ev_rows = "".join("<a class='list-link' href='/p/%s/review?status=all&evidence_id=%s'><strong>%s</strong><div class='meta'>%s · %s</div></a>" % (
        p["project_id"], ui.esc(r[0]), ui.esc((r[1] or "")[:80]), ui.esc(r[2] or ""),
        ui.status_tag(r[4] or "pending_review")) for r in doc_evidence)
    body = ui.page_head("Document Reader", doc[1],
                        "原始 PDF、解析文本、Chunk 和 Evidence 在同一屏；选取原文创建的是待审核候选，不会自动接受。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>pages</div></div><div class='item'><div class='n'>%s</div><div class='l'>chunks</div></div><div class='item'><div class='n'>%s</div><div class='l'>parser</div></div><div class='item'><div class='n'>%s</div><div class='l'>Evidences</div></div></div>" % (
        ui.esc(doc[2]), len(chunks), ui.esc(doc[4]), len(doc_evidence))
    body += "<div class='toolbar'><a class='button small' target='_blank' rel='noopener' href='%s'>Open original PDF</a><span class='meta'>source file served locally; access checked by project binding</span><a class='small' href='/p/%s/review?status=all'>Evidence library</a></div>" % (
        ui.esc(pdf_url) if pdf_url else "#", p["project_id"])
    if is_pdf:
        body += """<div class='reader3' id='reader3'
  data-pdf='%s' data-doc='%s' data-csrf-url='/api/csrf'
  data-manual='/p/%s/manual' data-review='/p/%s/review?status=all'
  data-initial-page='%s' data-chunks='%s'>
  <nav class='reader-toc' aria-label='Document outline'>
    <p class='meta'>DOCUMENT / CHUNKS</p>
    <input id='chunk-filter' placeholder='过滤 chunk / page' aria-label='Filter chunks'>
    <div id='chunk-list'>%s</div>
  </nav>
  <main class='reader-center' id='content'>
    <div class='reader-toolbar'>
      <button class='small alt' id='prev-page' type='button'>←</button>
      <input id='page-num' type='number' min='1' value='1' aria-label='Page number'>
      <span class='meta'>/ <span id='page-count'>?</span></span>
      <button class='small alt' id='next-page' type='button'>→</button>
      <button class='small alt' id='zoom-out' type='button'>−</button>
      <button class='small alt' id='zoom-in' type='button'>+</button>
      <button class='small alt' id='fit-width' type='button'>Fit width</button>
      <button class='small alt' id='fit-page' type='button'>Fit page</button>
      <input id='pdf-search' placeholder='在文档中搜索' aria-label='Search document'>
      <button class='small' id='search-btn' type='button'>Search</button>
      <button class='small alt' id='search-prev' type='button'>↑</button>
      <button class='small alt' id='search-next' type='button'>↓</button>
      <span class='meta' id='search-status'></span>
    </div>
    <div class='pdf-stage' id='pdf-stage'>
      <canvas id='pdf-canvas'></canvas>
      <div class='textLayer' id='text-layer'></div>
      <div class='pdf-error' id='pdf-error' hidden></div>
    </div>
    <div class='selection-bar' id='selection-bar' hidden>
      <span id='selection-quote'></span>
      <button class='small' id='create-evidence' type='button'>Create Evidence candidate</button>
      <button class='small alt' id='clear-selection' type='button'>Clear</button>
    </div>
    <form id='manual-form' method='post' action='/p/%s/manual' hidden>
      <input type='hidden' name='document_id' value='%s'>
      <input type='hidden' name='chunk_id' id='manual-chunk'>
      <input type='hidden' name='quote' id='manual-quote'>
      <input type='hidden' name='statement' id='manual-statement'>
      <input type='hidden' name='claim_type' value='direct_quote'>
      <input type='hidden' name='source_quality' value='primary'>
      <input type='hidden' name='freshness' value='period'>
    </form>
  </main>
  <aside class='reader-side' id='inspector'>
    <p class='meta'>INSPECTOR</p>
    <h2>Document</h2>
    <p><strong>%s</strong></p>
    <p class='meta mono'>%s</p>
    <p class='meta'>Locator support: %s</p>
    <h2>Current chunk</h2>
    <div id='chunk-detail'><p class='meta'>Select a chunk.</p></div>
    <h2>Document Evidence</h2>
    <div class='list'>%s</div>
  </aside>
</div>""" % (
            ui.esc(pdf_url), ui.esc(document_id), p["project_id"], p["project_id"],
            ui.esc(selected["page_start"] if selected and selected.get("page_start") else 1),
            ui.esc(json.dumps(chunks, ensure_ascii=False).replace("</", "<\\/")),
            toc or "<p class='meta'>No chunks</p>", p["project_id"], ui.esc(document_id),
            ui.esc(doc[1]), ui.esc(document_id),
            "PDF page + text anchors" if is_pdf else "Document/chunk only",
            ev_rows or "<p class='meta'>No Evidence.</p>")
        body += "<script type='module'>%s</script>" % _reader_js()
        
    else:
        body += "<div class='reader'><nav class='reader-toc'>%s</nav><main class='reader-main' id='content'>%s</main><aside class='reader-side'><h2>Document Evidence</h2>%s</aside></div>" % (
            toc or "<p class='meta'>No chunks</p>",
            "<h2>%s</h2><div class='quote'>%s</div>" % (ui.esc(selected["locator"]), ui.esc(selected["body"])) if selected else "<div class='empty'>No chunks.</div>",
            ev_rows or "<p class='meta'>No Evidence.</p>")
        if selected:
            body += "<div class='grid'><form class='panel col-6' method='post' action='/p/%s/manual'><input type='hidden' name='document_id' value='%s'><input type='hidden' name='chunk_id' value='%s'><h3>Add candidate from this chunk</h3><label>Quote<textarea name='quote' rows='5' maxlength='200'>%s</textarea></label><label>Statement<input name='statement' required maxlength='500'></label><input type='hidden' name='claim_type' value='direct_quote'><input type='hidden' name='source_quality' value='primary'><input type='hidden' name='freshness' value='period'><button class='small'>Add manual evidence</button></form><form class='panel col-6' method='post' action='/p/%s/reparse'><input type='hidden' name='document_id' value='%s'><input type='hidden' name='source_file_id' value='%s'><h3>Re-parse document</h3><label>Parser<select name='parser'><option>pymupdf</option><option>pdfplumber</option></select></label><button class='alt small'>Re-parse</button><p class='meta'>Non-PDF or parsed text path. This creates a new Document version.</p></form></div>" % (
                p["project_id"], ui.esc(document_id), ui.esc(selected["chunk_id"]),
                ui.esc(selected["body"][:200]), p["project_id"], ui.esc(document_id),
                ui.esc(doc[5] or ""))
    body += "<p><a href='/p/%s/reader'>← Reader index</a> · <a href='/p/%s'>Project</a></p>" % (p["project_id"], p["project_id"])
    return page("Document Reader", body, project=p, project_active="reader")


def _reader_js():
    return r"""
import * as pdfjsLib from '/static/pdfjs/pdf.min.mjs';
pdfjsLib.GlobalWorkerOptions.workerSrc='/static/pdfjs/pdf.worker.min.mjs';
(function(){
  const root=document.getElementById('reader3'); if(!root) return;
  const chunks=JSON.parse(root.dataset.chunks||'[]');
  const canvas=document.getElementById('pdf-canvas');
  const textLayer=document.getElementById('text-layer');
  const stage=document.getElementById('pdf-stage');
  const pageNum=document.getElementById('page-num');
  const pageCount=document.getElementById('page-count');
  const err=document.getElementById('pdf-error');
  const bar=document.getElementById('selection-bar');
  const quoteEl=document.getElementById('selection-quote');
  const manualForm=document.getElementById('manual-form');
  const chunkDetail=document.getElementById('chunk-detail');
  let pdf=null, page=null, scale=1.2, current=parseInt(root.dataset.initialPage||'1',10)||1;
  let hits=[], hitIndex=-1, currentText='';
  const norm=s=>(s||'').replace(/\s+/g,' ').trim();
  function findChunks(text){
    const n=norm(text); if(!n) return [];
    return chunks.filter(c=>norm(c.body).indexOf(n)>=0);
  }
  function locateSelection(text){
    const matches=findChunks(text);
    const pageMatches=matches.filter(c=>Number(c.page_start)<=current && Number(c.page_end||c.page_start)>=current);
    if(pageMatches.length===1) return {chunk:pageMatches[0],status:'unique-current',count:pageMatches.length};
    if(pageMatches.length>1) return {chunk:null,status:'ambiguous-current',count:pageMatches.length};
    if(matches.length===1) return {chunk:null,status:'unique-other',count:matches.length};
    if(matches.length>1) return {chunk:null,status:'ambiguous-other',count:matches.length};
    return {chunk:null,status:'none',count:0};
  }
  function fail(msg){err.hidden=false;err.textContent=msg;}
  async function open(){
    try{
      pdf=await pdfjsLib.getDocument({url:root.dataset.pdf,withCredentials:true,isEvalSupported:false}).promise;
      pageCount.textContent=pdf.numPages;
      if(current>pdf.numPages) current=pdf.numPages;
      await render();
    }catch(e){fail('PDF 加载失败：'+(e&&e.message?e.message:e));}
  }
  async function render(){
    if(!pdf) return;
    try{
      page=await pdf.getPage(current);
      const vp=page.getViewport({scale});
      const ratio=window.devicePixelRatio||1;
      canvas.width=Math.floor(vp.width*ratio); canvas.height=Math.floor(vp.height*ratio);
      canvas.style.width=Math.floor(vp.width)+'px'; canvas.style.height=Math.floor(vp.height)+'px';
      const ctx=canvas.getContext('2d'); ctx.setTransform(ratio,0,0,ratio,0,0);
      await page.render({canvasContext:ctx,viewport:vp}).promise;
      textLayer.innerHTML=''; textLayer.style.width=vp.width+'px'; textLayer.style.height=vp.height+'px';
      stage.style.width=vp.width+'px'; stage.style.height=vp.height+'px';
      const tc=await page.getTextContent();
      currentText=tc.items.map(i=>i.str).join(' ');
      for(const item of tc.items){
        if(!item.str) continue;
        const tx=pdfjsLib.Util.transform(vp.transform,item.transform);
        const fontHeight=Math.hypot(tx[2],tx[3]);
        const span=document.createElement('span');
        span.textContent=item.str;
        span.style.left=tx[4]+'px'; span.style.top=(tx[5]-fontHeight)+'px';
        span.style.fontSize=fontHeight+'px'; span.style.fontFamily='sans-serif';
        span.style.width=(item.width||1)+'px';
        textLayer.appendChild(span);
      }
      pageNum.value=current;
      localStorage.setItem('unsheltered.reader.'+root.dataset.doc, JSON.stringify({page:current,scale}));
      const first=chunks.find(c=>Number(c.page_start)===current); if(first) selectChunk(first,false);
    }catch(e){fail('页面渲染失败：'+(e&&e.message?e.message:e));}
  }
  function selectChunk(c, go){ if(!c)return; chunkDetail.replaceChildren(); const meta=document.createElement('p'); meta.className='meta'; meta.textContent=(c.locator||'')+' · '+(c.kind||''); const quote=document.createElement('blockquote'); quote.textContent=(c.body||'').slice(0,900); chunkDetail.append(meta,quote); if(go===true){current=Number(c.page_start)||1; render();} }
  function selection(){ const s=window.getSelection?window.getSelection().toString():''; const text=s.trim(); if(text.length<4){bar.hidden=true;return;} const loc=locateSelection(text); const tooLong=text.length>200; quoteEl.textContent=(tooLong?text.slice(0,160)+'… (':text.slice(0,180)+' (')+text.length+' chars) · '+(tooLong?'超过 200 字，不能提交':loc.status); bar.hidden=false; bar.dataset.chunk=loc.chunk?loc.chunk.chunk_id:''; bar.dataset.text=text; bar.dataset.status=loc.status; bar.dataset.count=loc.count; document.getElementById('create-evidence').disabled=!(loc.chunk && !tooLong); if(loc.chunk) selectChunk(loc.chunk,false); }
  document.addEventListener('mouseup',e=>{ if(textLayer.contains(e.target)) selection(); });
  document.getElementById('clear-selection').onclick=()=>{bar.hidden=true;window.getSelection().removeAllRanges();};
  document.getElementById('create-evidence').onclick=()=>{
    const chunkId=bar.dataset.chunk; const text=bar.dataset.text||'';
    if(!chunkId){
      const st=bar.dataset.status;
      if(st==='ambiguous-current'||st==='ambiguous-other') alert('选区在当前文档中有多个候选 chunk，无法唯一确定；请缩短选区或从左侧选择 chunk。');
      else if(st==='unique-other') alert('选区只匹配到其他页的 chunk；请翻到该页或缩短选区，系统不会静默跳到错误页。');
      else alert('无法把选区匹配到已解析 chunk；请先选择左侧 chunk 或重新解析。');
      return;
    }
    if(text.length>200){alert('选区超过 200 字，现有 Evidence 服务只接受不超过 200 字的 quote；请缩短选区。');return;}
    manualForm.querySelector('#manual-chunk').value=chunkId;
    manualForm.querySelector('#manual-quote').value=text;
    manualForm.querySelector('#manual-statement').value=('Reader selection: '+text).slice(0,500);
    manualForm.submit();
  };
  document.getElementById('prev-page').onclick=()=>{if(current>1){current--;render();}};
  document.getElementById('next-page').onclick=()=>{if(pdf&&current<pdf.numPages){current++;render();}};
  pageNum.onchange=()=>{const n=parseInt(pageNum.value,10);if(n>=1&&n<=(pdf?pdf.numPages:1)){current=n;render();}};
  document.getElementById('zoom-in').onclick=()=>{scale=Math.min(3,scale+.2);render();};
  document.getElementById('zoom-out').onclick=()=>{scale=Math.max(.5,scale-.2);render();};
  document.getElementById('fit-width').onclick=()=>{if(page){const vp=page.getViewport({scale:1});scale=Math.max(.5,(stage.parentElement.clientWidth-40)/vp.width);render();}};
  document.getElementById('fit-page').onclick=()=>{if(page){const vp=page.getViewport({scale:1});scale=Math.min(.95,(window.innerHeight-220)/vp.height);render();}};
  document.getElementById('search-btn').onclick=async()=>{
    const term=document.getElementById('pdf-search').value.trim(); const status=document.getElementById('search-status');
    hits=[]; hitIndex=-1; if(!term||!pdf){status.textContent='';return;}
    for(let i=1;i<=pdf.numPages;i++){ const p=await pdf.getPage(i); const t=await p.getTextContent(); if(t.items.map(x=>x.str).join('').toLowerCase().includes(term.toLowerCase().replace(/\s+/g,''))) hits.push(i); }
    status.textContent=hits.length?('1/'+hits.length):'0 hits';
    if(hits.length){hitIndex=0;current=hits[0];await render();}
  };
  function hitMove(delta){
    if(!hits.length){return;}
    hitIndex=(hitIndex+delta+hits.length)%hits.length;
    current=hits[hitIndex];
    document.getElementById('search-status').textContent=(hitIndex+1)+'/'+hits.length;
    render();
  }
  document.getElementById('search-next').onclick=()=>hitMove(1);
  document.getElementById('search-prev').onclick=()=>hitMove(-1);
  document.getElementById('pdf-search').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();document.getElementById('search-btn').click();}});
  const filter=document.getElementById('chunk-filter');
  filter.addEventListener('input',()=>{const q=filter.value.toLowerCase();document.querySelectorAll('#chunk-list .chunk-link').forEach(a=>{a.style.display=a.textContent.toLowerCase().includes(q)?'':'none';});});
  try{const saved=JSON.parse(localStorage.getItem('unsheltered.reader.'+root.dataset.doc)||'null');if(saved&&saved.page){current=saved.page;scale=saved.scale||scale;}}catch(e){}
  open();
})();
"""


def review_page(conn, p, evidence_id=None, status="pending", q=""):
    all_rows = [e for e in _evidence_rows(conn, p) if not e.get("superseded_by")]
    counts = {k: sum(1 for e in all_rows if e["decision"] == k)
              for k in ("pending_review", "needs_revision", "accepted", "rejected")}
    status = status if status in ("pending", "all", "accepted", "rejected", "needs_revision") else "pending"
    if status == "pending":
        rows = [e for e in all_rows if e["decision"] in ("pending_review", "needs_revision")]
    elif status == "all":
        rows = all_rows
    else:
        rows = [e for e in all_rows if e["decision"] == status]
    if q:
        needle = q.lower()
        rows = [e for e in rows if needle in (e.get("quote") or "").lower()
                or needle in (e.get("statement") or "").lower()
                or needle in (e.get("source_title") or "").lower()]
    selected = next((e for e in rows if e["evidence_id"] == evidence_id), None) or (rows[0] if rows else None)
    left = "".join("<a class='list-link' href='?evidence_id=%s'%s><strong>%s</strong><div class='meta'>%s · %s</div><div class='meta'>%s</div></a>" % (
        ui.esc(e["evidence_id"]), " aria-current='true'" if selected and e["evidence_id"] == selected["evidence_id"] else "",
        ui.esc(e["code"]), ui.esc(e["source_title"]), ui.esc(e["locator"]), ui.esc(e["decision"])) for e in rows)
    body = ui.page_head("Evidence Review", "Review queue", "审核者必须同时看到原文、来源、产生方式和审核历史。")
    tab_labels = (("pending", "待审"), ("all", "全部"), ("accepted", "已接受"),
                  ("rejected", "已拒绝"), ("needs_revision", "需修订"))
    tabs = "".join("<a href='?status=%s'%s>%s <span class='meta'>%s</span></a>" % (
        k, " aria-current='page'" if status == k else "", ui.esc(label), counts.get(k, 0))
        for k, label in tab_labels)
    body += "<div class='tabs'>%s</div>" % tabs
    body += "<form class='toolbar' method='get'><input type='hidden' name='status' value='%s'><input name='q' value='%s' placeholder='筛选原文、陈述或来源'><button class='small'>筛选</button></form>" % (
        ui.esc(status), ui.esc(q))
    body += "<div class='split'><aside><p class='meta'>%s 条 · reviewer %s</p>%s</aside>" % (
        len(rows), ui.esc(_reviewer_label()), left or ui.empty("Queue empty."))
    if selected:
        history = conn.execute("""SELECT decision,reviewer,reason,created_at FROM evidence_reviews
                                   WHERE evidence_id=%s ORDER BY created_at,review_seq""", (selected["evidence_id"],)).fetchall()
        body += "<section><article class='evidence-item' aria-selected='true'><div>%s %s %s</div><blockquote>%s</blockquote><p><strong>%s</strong></p><p class='meta'>Source: <a href='/p/%s/doc/%s?chunk=%s'>%s</a> · Locator: %s · Evidence: %s</p>" % (
            ui.status_tag(selected["decision"]), ui.tag(selected["meta"].get("claim_type", "unclassified")),
            ui.tag("manual" if selected["meta"].get("entry") == "manual" else "reviewed/candidate"),
            ui.esc(selected["quote"]), ui.esc(selected["statement"]), p["project_id"],
            ui.esc(selected["document_id"]), ui.esc(selected["chunk_id"]), ui.esc(selected["source_title"]),
            ui.esc(selected["locator"]), ui.esc(selected["evidence_id"]))
        if selected.get("supersedes"):
            body += "<p class='meta'>Revision of Evidence: <span class='mono'>%s</span></p>" % ui.esc(selected["supersedes"])
        body += "<p class='meta'>Review history:</p>%s" % ("".join("<p class='meta'>%s · %s · %s</p>" % (ui.esc(r[0]), ui.esc(_reviewer_label(r[1])), ui.esc(r[2])) for r in history) or "<p class='meta'>No decisions yet.</p>")
        body += "</article><div class='grid'><form class='panel col-6' method='post' action='/p/%s/review'><input type='hidden' name='evidence_id' value='%s'><h3>Decide</h3><label>Decision<select name='decision'><option>accepted</option><option>rejected</option><option>needs_revision</option></select></label><label>Reason<input name='reason' required></label><button>Record review</button></form>" % (p["project_id"], ui.esc(selected["evidence_id"]))
        body += "<form class='panel col-6' method='post' action='/p/%s/revise'><input type='hidden' name='evidence_id' value='%s'><h3>Revise Evidence</h3><label>Revision quote (exact)<input name='quote' maxlength='200' required></label><label>Reason<input name='reason' required></label><button class='alt'>Create revision</button></form></div></section>" % (p["project_id"], ui.esc(selected["evidence_id"]))
    else:
        body += "<section class='panel'>%s</section>" % ui.empty("No pending evidence. Accepted/rejected items remain in Analysis.", "<p><a href='/p/%s/analysis'>Open Analysis</a></p>" % p["project_id"])
    body += "</div>"
    return page("Evidence Review", body, project=p, project_active="review")


def analysis_page(conn, p):
    ev = _evidence_rows(conn, p)
    accepted = [e for e in ev if e["decision"] == "accepted" and not e.get("superseded_by")]
    other = [e for e in ev if e["decision"] != "accepted" and not e.get("superseded_by")]
    superseded = [e for e in ev if e.get("superseded_by")]
    body = ui.page_head("Evidence Analysis", "Cross-source analysis", "冲突、口径差异和未解决问题必须保留，不自动合并。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>accepted</div></div><div class='item'><div class='n'>%s</div><div class='l'>pending/other</div></div><div class='item'><div class='n'>%s</div><div class='l'>conflicts</div></div></div>" % (
        len(accepted), len(other), len(_list_conflicts(conn, p["project_id"])))
    body += "<section class='panel'><h2>Accepted evidence</h2><table><thead><tr><th>Code</th><th>Quote</th><th>Source</th><th>Review</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td>%s</td><td>%s</td><td><a href='/p/%s/doc/%s?chunk=%s'>%s · %s</a></td><td>%s</td></tr>" % (
            ui.esc(e["code"]), ui.esc(e["quote"]), p["project_id"], ui.esc(e["document_id"]),
            ui.esc(e["chunk_id"]), ui.esc(e["source_title"]), ui.esc(e["locator"]), ui.status_tag(e["decision"])) for e in accepted)
        or "<tr><td colspan='4'>No accepted evidence.</td></tr>")
    body += "<section class='panel'><h2>Other evidence</h2><table><thead><tr><th>Code</th><th>Quote</th><th>Decision</th><th>Reason</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(e["code"]), ui.esc(e["quote"]), ui.status_tag(e["decision"]), ui.esc(e["reason"] or "")) for e in other)
        or "<tr><td colspan='4'>No other evidence.</td></tr>")
    rows = "".join("<tr><td class='meta'><a href='/conflicts/%s'>%s</a></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(c["id"]), ui.esc(c["id"][:8]), ui.esc(c["issue"]), ui.esc(c["claim_a"]),
        ui.esc(c["claim_b"]), ui.esc(c["conflict_type"]), ui.status_tag(c["status"]))
        for c in _list_conflicts(conn, p["project_id"]))
    body += "<section class='panel'><h2>Revision history</h2><table><thead><tr><th>Old Evidence</th><th>Replacement</th><th>Old decision</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (ui.esc(e["evidence_id"]), ui.esc(e["superseded_by"]), ui.status_tag(e["decision"])) for e in superseded) or "<tr><td colspan='3'>No revisions.</td></tr>")
    body += "<section class='panel'><h2>Recorded conflicts</h2><table><thead><tr><th>ID</th><th>Issue</th><th>A</th><th>B</th><th>Type</th><th>Status</th></tr></thead><tbody>%s</tbody></table></section>" % (
        rows or "<tr><td colspan='6'>No conflicts recorded.</td></tr>")
    # Q3：跨来源数值冲突候选。只建议，不自动建 Conflict；人工确认后才写入。
    try:
        from .services.claim_quality import suggest_numeric_conflicts
        suggestions = suggest_numeric_conflicts(conn, p["project_id"])
    except Exception:
        suggestions = []
    sug_parts = []
    for x in suggestions:
        form_html = (
            "<form method='post' action='/p/%s/conflicts' style='display:inline'>"
            "<input type='hidden' name='issue' value='%s'>"
            "<input type='hidden' name='claim_a' value='%s'>"
            "<input type='hidden' name='claim_b' value='%s'>"
            "<input type='hidden' name='type' value='value'>"
            "<input type='hidden' name='status' value='unresolved'>"
            "<input type='hidden' name='evidence_a_id' value='%s'>"
            "<input type='hidden' name='evidence_b_id' value='%s'>"
            "<input type='hidden' name='note' value='系统检测到同指标不同数值，需人工判断口径'>"
            "<button class='small'>Review as conflict</button></form>"
        ) % (p["project_id"], ui.esc(x["issue"]), ui.esc(x["claim_a"]),
             ui.esc(x["claim_b"]), ui.esc(x["evidence_a_id"]),
             ui.esc(x["evidence_b_id"]))
        sug_parts.append(
            "<tr><td>%s</td><td class='serif'>%s<br><span class='meta'>%s · %s</span></td>"
            "<td class='serif'>%s<br><span class='meta'>%s · %s</span></td><td>%s</td></tr>"
            % (ui.esc(x["issue"]), ui.esc(x["claim_a"]), ui.esc(x["source_title_a"]),
               ui.esc(x["locator_a"]), ui.esc(x["claim_b"]), ui.esc(x["source_title_b"]),
               ui.esc(x["locator_b"]), form_html))
    sug_rows = "".join(sug_parts)
    body += ("<section class='panel'><h2>Suggested numeric conflicts (Q3)</h2>"
             "<p class='meta'>同项目、不同来源、同单位但数值不同的候选；阈值以内不自动裁决。</p>"
             "<table><thead><tr><th>Indicator</th><th>Source A</th><th>Source B</th>"
             "<th>Action</th></tr></thead><tbody>%s</tbody></table></section>") % (
                 sug_rows or "<tr><td colspan='4'>No cross-source numeric conflict candidate.</td></tr>")
    body += """<section class='panel'><h2>Record a conflict</h2><form method='post' action='/p/%s/conflicts'>
      <div class='form-row'><div><label>Issue<input name='issue' required></label></div><div><label>Type<select name='type'><option>definition</option><option>period</option><option>unit</option><option>source_dependency</option><option>causal_interpretation</option></select></label></div></div>
      <label>Claim A<textarea name='claim_a' rows='2' required></textarea></label><label>Claim B<textarea name='claim_b' rows='2' required></textarea></label>
      <div class='form-row'><div><label>Status<select name='status'><option>unresolved</option><option>retained</option><option>resolved</option><option>needs_investigation</option></select></label></div><div><label>Note / reason<input name='note'></label></div></div>
      <div class='form-row'><div><label>Source A<input name='source_a'></label></div><div><label>Source B<input name='source_b'></label></div></div>
      <div class='form-row'><div><label>Evidence A ID<input name='evidence_a_id'></label></div><div><label>Evidence B ID<input name='evidence_b_id'></label></div></div>
      <button>Record conflict</button></form></section>""" % p["project_id"]
    return page("Evidence Analysis", body, project=p, project_active="analysis")


def candidates_page(conn, p):
    candidates = _candidates(conn, p)
    key_present = bool(os.environ.get("DEEPSEEK_API_KEY"))
    body = ui.page_head("Research Operations", "AI candidates", "AI 候选必须由 reviewer promote；没有 Key 时 fail-closed。")
    body += "<div class='notice %s'><strong>%s</strong><p>%s</p></div>" % (
        "ok" if key_present else "warn", "API key configured" if key_present else "API key missing",
        "Extraction can call the configured gateway; candidates remain pending." if key_present else "No API call is made. Use manual evidence in the reader to continue the workflow.")
    body += "<section class='panel'><h2>Run extraction</h2><form method='post' action='/p/%s/extract'><label>Document ID<input name='document_id' required></label><label>Max chunks<input name='max_chunks' type='number' value='3'></label><button>Run AI extraction</button></form></section>" % p["project_id"]
    rows = "".join("<article class='evidence-item'><div>%s %s %s</div><blockquote>%s</blockquote><p>%s</p><form method='post' action='/p/%s/candidate/promote'><input type='hidden' name='candidate_key' value='%s'><div class='form-row'><div><label>Unit code<input name='unit_code' required></label></div><div><label>Reason<input name='reason' required></label></div></div><button class='small'>Promote after review</button></form></article>" % (
        ui.status_tag(x["validation_status"]), ui.tag(x["evidence_type"]),
        ui.tag((x.get("model") or "model?") + " / " + (x.get("prompt_version_id") or "builtin")[:8]),
        ui.esc(x["quote"]), ui.esc(x["statement"]),
        p["project_id"], ui.esc(x["candidate_key"])) for x in candidates)
    body += "<h2>Candidate queue</h2>%s" % (rows or ui.empty("No AI candidates."))
    return page("AI candidates", body, project=p, project_active="operations")



def _generate_report_idempotent(conn, *, project_id, report_id, title, finding_ids,
                               project, actor, change_summary):
    """Report generation is deterministic; task_runs key prevents duplicate versions."""
    import hashlib as _hashlib
    key = "report-gen-" + _hashlib.sha256(
        (project_id + "|" + report_id + "|" + ",".join(sorted(finding_ids or [])) + "|" + (change_summary or "")).encode("utf-8")
    ).hexdigest()[:40]
    prior = conn.execute("""SELECT id,status,output FROM task_runs WHERE idempotency_key=%s""", (key,)).fetchone()
    if prior:
        task_id, status, output = prior
        if status == "succeeded" and output and output.get("version_id"):
            return output["version_id"], True
        if status == "running":
            raise ValueError("相同 Report 生成请求正在执行；未重复创建版本。")
        raise ValueError("相同 Report 生成请求已失败；请修改输入或先检查任务 %s。" % task_id)
    task_id = conn.execute("""INSERT INTO task_runs (task_type,status,idempotency_key,input,created_by,
                                                      started_at,heartbeat_at)
                              VALUES ('produce','running',%s,%s::jsonb,%s,now(),now())
                              RETURNING id""",
                           (key, json.dumps({"project_id": project_id, "report_id": report_id,
                                             "finding_ids": finding_ids, "change_summary": change_summary},
                                            ensure_ascii=False), actor)).fetchone()[0]
    try:
        from .services.reports import generate_from_findings
        v = generate_from_findings(conn, project_id=project_id, title=title,
                                   finding_ids=finding_ids or None, project=project,
                                   actor=actor, report_id=report_id,
                                   change_summary=change_summary or "generated from confirmed findings")
        conn.execute("""UPDATE task_runs SET status='succeeded',output=%s::jsonb,
                        finished_at=now(),heartbeat_at=now() WHERE id=%s""",
                     (json.dumps({"version_id": v["id"]}, ensure_ascii=False), task_id))
        return v["id"], False
    except Exception as exc:
        conn.execute("""UPDATE task_runs SET status='failed',error_class=%s,
                        error_message_redacted=%s,finished_at=now(),heartbeat_at=now() WHERE id=%s""",
                     (type(exc).__name__, str(exc)[:500], task_id))
        raise

def reports_page(conn, p):
    ev = _evidence_rows(conn, p)
    accepted = [e for e in ev if e["decision"] == "accepted"]
    pending = [e for e in ev if e["decision"] == "pending_review"]
    body = ui.page_head("Legacy evidence digest", "Legacy report (JSON)",
                        "这是旧的 Evidence 摘要模型，不是统一 Report 模型；正式报告请用 /reports。")
    body += "<div class='notice warn'><strong>LEGACY MODEL</strong> · 旧报告以 JSON 文件保存，只能作为历史兼容/导入来源；新研究请使用正式 Report（Version → Section → Paragraph，带 Finding/Evidence 引用）。<a href='/p/%s/reports'>打开正式 Reports →</a></div>" % p["project_id"]
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>accepted evidence</div></div><div class='item'><div class='n'>%s</div><div class='l'>pending</div></div><div class='item'><div class='n'>%s</div><div class='l'>conflicts</div></div><div class='item'><div class='n'>%s</div><div class='l'>versions</div></div></div>" % (
        len(accepted), len(pending), len(_list_conflicts(conn, p["project_id"])), len(p.get("report_versions", [])))
    body += "<div class='toolbar'><a class='button' href='/p/%s/reports'>Formal Report models</a></div>" % p["project_id"]
    body += "<div class='grid'><section class='panel col-8'><h2>Report structure</h2><ol><li>研究问题与方法</li><li>来源目录</li><li>已接受证据与引用</li><li>待审核与拒绝证据</li><li>跨来源争议</li><li>未解决问题</li><li>限制与适用范围</li></ol><p class='meta'>The generated report contains only accepted Evidence as findings; pending/rejected remain visibly separate.</p><form method='post' action='/p/%s/report'><button class='alt'>Generate legacy evidence digest</button></form></section>" % p["project_id"]
    finding_rows = []
    try:
        from .services.findings import list_findings
        finding_rows = [f for f in list_findings(conn, research_id=p["project_id"], limit=100)
                        if f["status"] == "confirmed"]
    except Exception:
        finding_rows = []
    checkboxes = "".join("<label class='check'><input type='checkbox' name='finding_id' value='%s'> %s <span class='meta'>%s</span></label>" % (
        ui.esc(f["id"]), ui.esc(f["statement"][:100]), ui.esc(f["finding_type"])) for f in finding_rows)
    body += "<div class='panel'><h2>Findings → Report</h2><form method='post' action='/p/%s/report/findings'>%s<label>Report title<input name='title' value='%s'></label><button>Generate findings snapshot</button></form><p class='meta'>Only confirmed Findings with supporting Evidence are accepted. The snapshot freezes finding statements and evidence quotes.</p></div>" % (
        p["project_id"], checkboxes or "<p class='meta'>No confirmed Findings for this research ID.</p>",
        ui.esc(p["name"]))
    args = p.get("arguments", [])
    argrows = "".join("<li><strong>%s</strong> <span class='meta'>%s · findings=%s · evidence=%s</span></li>" % (
        ui.esc(a.get("claim")), ui.esc(a.get("relation")),
        ui.esc(", ".join(a.get("finding_ids") or [])), ui.esc(", ".join(a.get("evidence_ids") or []))) for a in args)
    body += "<div class='panel'><h2>Argument Structure</h2><ul>%s</ul><form method='post' action='/p/%s/arguments'><label>Claim<input name='claim' required></label><label>Relation<select name='relation'><option>supports</option><option>refutes</option><option>premise</option><option>condition</option><option>inference</option></select></label><label>Parent argument ID<input name='parent_id'></label><label>Finding IDs (comma)<input name='finding_ids'></label><label>Evidence IDs (comma)<input name='evidence_ids'></label><label>Uncertainty<input name='uncertainty'></label><button class='small'>Add argument node</button></form></div>" % (
        argrows or "<li class='meta'>No argument nodes.</li>", p["project_id"])
    body += "<aside class='panel col-4'><h2>Versions</h2>%s</aside></div>" % (
        "".join("<p><a href='/p/%s/report/%s'>v%s</a> %s <span class='meta'>%s</span> · <a href='/p/%s/report/%s/download'>download</a></p>" % (
            p["project_id"], x.get("version"), x.get("version"), ui.status_tag(x.get("status") or "draft"), ui.esc(str(x.get("created_at") or "")[:19].replace("T", " ")), p["project_id"], x.get("version")) for x in p.get("report_versions", [])) or "<p class='meta'>No report versions.</p>")
    versions = [x.get("version") for x in p.get("report_versions", [])]
    if len(versions) >= 2:
        body += "<p><a href='/p/%s/report/compare?a=%s&b=%s'>Compare v%s / v%s</a></p>" % (
            p["project_id"], versions[-2], versions[-1], versions[-2], versions[-1])
    return page("Report Studio", body, project=p, project_active="reports")


def report_impact_page(conn, p, version):
    from .services.research_report import impact_analysis
    try:
        data = impact_analysis(conn, p["project_id"], version, root=PROJECTS_ROOT)
    except Exception as exc:
        return page("Impact analysis", "<h1>Impact analysis</h1><div class='notice'>%s</div>" % ui.esc(exc), project=p, project_active="reports"), 400
    rows = "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (
        ui.esc(x.get("finding_id")), ui.esc(x.get("section_id") or ""),
        ui.esc(", ".join(x.get("reasons") or [x.get("reason", "")])),
        ui.esc(x.get("section") or "")) for x in data.get("affected", []))
    body = ui.page_head("Report impact", "Impact analysis / v%s" % version, "比较报告快照中的 Finding 与当前 Finding；旧报告文件不静默修改。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>snapshot findings</div></div><div class='item'><div class='n'>%s</div><div class='l'>affected</div></div><div class='item'><div class='n'>%s</div><div class='l'>snapshot hash</div></div></div>" % (
        data.get("finding_count", 0), data.get("affected_count", 0), ui.esc(str(data.get("report_snapshot_sha256", ""))[:16]))
    body += "<table><thead><tr><th>Finding</th><th>Section ID</th><th>Reason</th><th>Section</th></tr></thead><tbody>%s</tbody></table>" % (
        rows or "<tr><td colspan='4'>No affected Finding.</td></tr>")
    body += "<p><a class='button ghost' href='/p/%s/report/%s'>← Report v%s</a></p>" % (p["project_id"], version, version)
    return page("Impact analysis", body, project=p, project_active="reports")


def report_view(conn, p, version):
    r = proj.get_report(p["project_id"], version, PROJECTS_ROOT)
    stale_notice = ""
    if (r.get("structured") or {}).get("kind") == "findings_report":
        try:
            from .services.research_report import impact_analysis
            imp = impact_analysis(conn, p["project_id"], version, root=PROJECTS_ROOT)
            if imp.get("stale"):
                stale_notice = "<div class='notice warn'><strong>STALE REPORT</strong> · %d Finding affected by later Evidence/Finding changes. This snapshot is not current.</div>" % imp["affected_count"]
        except Exception:
            stale_notice = ""
    status = r.get("structured", {}).get("status", "draft")
    body = ui.page_head("Report Studio", "%s / v%s" % (p["name"], version), "系统汇总版本；不是正式审批成果。")
    body += "<div class='notice warn'><strong>%s</strong> · This is not an approved report. Only accepted Evidence appears as findings; pending/rejected/needs_revision are listed separately.</div>" % ui.status_tag(status)
    body += stale_notice
    structured = r.get("structured", {})
    if structured and not structured.get("kind"):
        body += "<div class='notice warn'><strong>LEGACY REPORT</strong> · No kind/schema_version; treated as legacy evidence report.</div>"
    body += "<div class='toolbar'><a class='button alt' href='/p/%s/report/%s/download'>Download Markdown</a><a class='button ghost' href='/p/%s/report/%s/impact'>Impact analysis</a><a class='button ghost' href='/p/%s/report'>← Reports</a></div>" % (
        p["project_id"], version, p["project_id"], version, p["project_id"])
    if structured.get("kind") == "findings_report":
        body += "<div class='notice'><strong>Findings snapshot</strong> · %s findings · sha256 %s</div>" % (
            len(structured.get("finding_snapshot", [])), ui.esc(structured.get("snapshot_sha256", ""))[:16])
    body += "<article class='panel serif' style='font-size:16px;line-height:1.7'>%s</article>" % md_html(r.get("markdown", ""))
    return page("Report v%s" % version, body, project=p, project_active="reports")


def report_edit_page(conn, p, version):
    r = proj.get_report(p["project_id"], version, PROJECTS_ROOT)
    body = ui.page_head("Report Studio", "Edit report v%s" % version, "编辑会创建新版本；旧版本保持不可变。")
    body += "<form method='post' action='/p/%s/report/%s/edit'><label>Markdown<textarea name='markdown' rows='28' style='width:100%%;font-family:ui-monospace,monospace'>%s</textarea></label><button>Save as new version</button></form><p><a href='/p/%s/report/%s'>← Back</a></p>" % (
        p["project_id"], version, ui.esc(r.get("markdown", "")), p["project_id"], version)
    return page("Edit report", body, project=p, project_active="reports")



FEEDS_ROOT = os.environ.get("UNSHELTERED_FEEDS_DIR", "data/feeds")
INBOX_DIR = os.environ.get("UNSHELTERED_INBOX_DIR", "inbox")


def feeds_page(conn, p):
    from .services.feeds import list_feeds
    rows = list_feeds(FEEDS_ROOT)
    rows = [f for f in rows if f.get("project_id") == p["project_id"]]
    body = ui.page_head("Feeds", "RSS / Atom collection", "手动抓取到 INBOX；不执行网页脚本，不绕过访问控制。")
    body += "<div class='grid'><section class='panel col-7'><h2>Subscriptions</h2><table><thead><tr><th>Title</th><th>URL</th><th>Last poll</th><th>Status</th><th>Last error</th></tr></thead><tbody>%s</tbody></table><p class='meta'>Files land in the INBOX; register them through Sources to create Document/Chunk.</p></section>" % (
        "".join("<tr><td>%s</td><td class='mono'>%s</td><td class='meta'>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (
            ui.esc(f.get("title") or "—"), ui.esc(f["url"]), ui.esc(f.get("last_polled") or "never"),
            ui.status_tag(f.get("last_status") or "never"), ui.esc(f.get("last_error") or "")) for f in rows)
        or "<tr><td colspan='3'>No feeds.</td></tr>")
    body += "<aside class='panel col-5'><h2>Add feed</h2><form method='post' action='/p/%s/feeds'><label>Feed URL<input name='url' required placeholder='https://example.org/feed.xml'></label><label>Title<input name='title'></label><button>Add subscription</button></form><form method='post' action='/p/%s/feeds/poll'><button class='ghost'>Poll all project feeds</button></form><p class='meta'>Only public http(s); loopback allowed only in test mode. Feed content is untrusted.</p></aside></div>" % (p["project_id"], p["project_id"])
    return page("Feeds", body, project=p, project_active="overview")


def embeddings_page(conn, p, q=""):
    from .services.embeddings import MODEL_NAME, MODEL_REVISION, vector_search
    from .services.embedding_jobs import coverage, job_status
    try:
        cov = coverage(conn, p["project_id"])
    except Exception:
        cov = {"coverage": 0, "current_chunks": 0, "current_vectors": 0,
               "missing": 0, "duplicate_vectors": 0, "stale_vectors": 0,
               "other_model_vectors": 0}
    jobs = conn.execute("""SELECT id,status,total_chunks,processed,created,skipped,failed,
                                  last_error FROM embedding_jobs
                           WHERE project_id=%s ORDER BY created_at DESC LIMIT 1""",
                        (p["project_id"],)).fetchall()
    hits = []
    if q:
        try:
            hits = vector_search(conn, p["project_id"], q, top_k=10)
        except Exception:
            hits = []
    body = ui.page_head("Embeddings", "Semantic index", "%s · revision %s · vector(1024) · pgvector HNSW" % (
        MODEL_NAME, MODEL_REVISION[:12]))
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>current chunks</div></div><div class='item'><div class='n'>%s</div><div class='l'>vectors</div></div><div class='item'><div class='n'>%s%%</div><div class='l'>coverage</div></div><div class='item'><div class='n'>%s</div><div class='l'>missing</div></div></div>" % (
        cov.get("current_chunks"), cov.get("current_vectors"),
        round(100 * float(cov.get("coverage", 0)), 2), cov.get("missing"))
    body += "<div class='grid'><section class='panel col-6'><h2>Index</h2><form method='post' action='/p/%s/embeddings/job'><input type='hidden' name='action' value='start'><button>Start / resume incremental job</button></form><form method='post' action='/p/%s/embeddings/job'><input type='hidden' name='action' value='run'><label>Batches in this request<input name='batches' type='number' value='2' min='1' max='10'></label><button class='alt'>Run bounded batch</button></form><p class='meta'>Idempotent by chunk/content/model/project. Batch size fixed at 16; no formal-DB writes unless this environment is configured to it.</p></section>" % (p["project_id"], p["project_id"])
    if jobs:
        j = jobs[0]
        body += "<section class='panel col-6'><h2>Latest job</h2><p class='mono'>%s</p><p>%s · processed %s / %s · created %s · skipped %s · failed %s</p><p class='meta'>%s</p></section>" % (
            ui.esc(str(j[0])), ui.status_tag(j[1]), j[3], j[2], j[4], j[5], j[6], ui.esc(j[7] or ""))
    else:
        body += "<section class='panel col-6'><p class='meta'>No embedding job yet.</p></section>"
    body += "<section class='panel'><h2>Vector search</h2><form method='get' action='/p/%s/embeddings'><input name='q' value='%s' placeholder='语义检索'><button>Search</button></form>%s</section>" % (
        p["project_id"], ui.esc(q),
        "".join("<p><a href='/p/%s/doc/%s?chunk=%s'>%s · %s</a><br><span class='meta'>distance %.4f</span></p>" % (
            p["project_id"], ui.esc(h["document_id"]), ui.esc(h["chunk_id"]),
            ui.esc(h["source_title"]), ui.esc(h["locator"]), h["distance"]) for h in hits)
        or ("<p class='meta'>No vector hit.</p>" if q else ""))
    return page("Embeddings", body, project=p, project_active="overview")

def evidence_integrity_page(conn, p):
    from .services.evidence_integrity import EvidenceIntegrityError, classify_evidence
    try:
        report = classify_evidence(conn, p["project_id"])
        err = None
    except Exception as exc:
        report = {"total": 0, "counts": {}, "items": []}; err = str(exc)
    body = ui.page_head("Evidence Integrity", "Locator completeness", "精确定位、引用待补、不可验证、失效来源分类；不伪造 span。")
    if err:
        body += "<div class='notice warn'>%s</div>" % ui.esc(err)
    body += "<div class='status-strip'>%s</div>" % "".join(
        "<div class='item'><div class='n'>%s</div><div class='l'>%s</div></div>" % (
            report["counts"].get(k, 0), k) for k in ("precise", "quote_only", "unverifiable_quote", "source_missing", "stale_document"))
    body += "<form class='toolbar' method='post' action='/p/%s/evidence-integrity'><button name='action' value='dry' class='alt small'>Dry-run repair</button><button name='action' value='repair' class='small'>Repair verifiable quote_only spans</button></form>" % p["project_id"]
    rows = "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td class='serif'>%s</td><td>%s</td></tr>" % (
        ui.esc(x["evidence_id"]), ui.status_tag(x["class"]), ui.esc(x.get("document_id") or ""),
        ui.esc((x.get("quote") or "")[:140]), ui.esc(x.get("reason") or "")) for x in report["items"][:200])
    body += "<section class='panel'><table><thead><tr><th>Evidence</th><th>Class</th><th>Document</th><th>Quote</th><th>Reason</th></tr></thead><tbody>%s</tbody></table></section>" % (
        rows or "<tr><td colspan='5'>No Evidence.</td></tr>")
    return page("Evidence Integrity", body, project=p, project_active="review")


def retrieval_page(conn, p, q=""):
    from .services.embeddings import MODEL_NAME, MODEL_REVISION, hybrid_search
    from .services.retrieval_candidates import list_retrieval_candidates
    hits = []
    if q:
        hits = hybrid_search(conn, p["project_id"], q, top_k=10)
    rows = list_retrieval_candidates(conn, p["project_id"])
    body = ui.page_head("Retrieval", "Retrieval → Evidence Review", "模型：%s · revision %s" % (MODEL_NAME, MODEL_REVISION[:12]))
    body += "<form class='toolbar' method='get' action='/p/%s/retrieval'><input name='q' value='%s' placeholder='语义/混合检索'><button>Search</button></form>" % (p["project_id"], ui.esc(q))
    body += "<section class='panel'><h2>Current candidates</h2><table><thead><tr><th>Query</th><th>Source</th><th>Locator</th><th>Quote</th><th>Model</th><th>Score</th><th>Status</th><th>Review</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td class='serif'>%s</td><td class='mono'>%s/%s</td><td>%.4f</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r["query"]), ui.esc(r["source_title"]), ui.esc(r["locator"]),
            ui.esc((r["quote"] or "")[:160]), ui.esc(r["model"]), ui.esc(r["model_revision"][:8]),
            r["score"], ui.status_tag(r["status"]),
            ("<form method='post' action='/p/%s/retrieval/%s/accept' style='display:inline'><input name='unit_code' placeholder='unit code' required><input name='reason' placeholder='reason' required><button class='small'>Accept → Evidence Review</button></form><form method='post' action='/p/%s/retrieval/%s/reject' style='display:inline'><input name='reason' placeholder='reason' required><button class='ghost small'>Reject</button></form>" % (
                p["project_id"], ui.esc(r["candidate_key"]), p["project_id"], ui.esc(r["candidate_key"]))) if r["status"] == "pending" else ("<a href='/p/%s/candidates'>candidate queue</a>" % p["project_id"])) for r in rows)
        or "<tr><td colspan='8'>No retrieval candidates.</td></tr>")
    body += "<section class='panel'><h2>Create candidate from hits</h2>%s</section>" % (
        "".join("<form method='post' action='/p/%s/retrieval' style='margin:8px 0'><input type='hidden' name='chunk_id' value='%s'><input type='hidden' name='source_id' value='%s'><input type='hidden' name='document_id' value='%s'><input type='hidden' name='score' value='%s'><input type='hidden' name='rank' value='%s'><input type='hidden' name='q' value='%s'><div class='meta'>%s · %s · %.4f</div><button class='small'>Create pending Evidence candidate</button></form>" % (
            p["project_id"], ui.esc(h["chunk_id"]), ui.esc(h["source_id"]),
            ui.esc(h["document_id"]), h.get("distance", h.get("rrf", 0)), i + 1,
            ui.esc(q), ui.esc(h.get("source_title") or ""), ui.esc(h.get("locator") or ""),
            h.get("distance", h.get("rrf", 0))) for i, h in enumerate(hits))
        or "<p class='meta'>Search first; only hits from project-bound sources are shown.</p>")
    return page("Retrieval", body, project=p, project_active="overview")


def report_models_page(conn, p):
    from .services.reports import list_reports
    rows = list_reports(conn, p["project_id"])
    body = ui.page_head("Report Studio", "Report models", "正式 Report → ReportVersion → Section → Paragraph；版本不可覆盖。")
    body += "<div class='grid'><section class='panel col-7'><h2>Reports</h2><table><thead><tr><th>Title</th><th>Type</th><th>Status</th><th>Version</th><th>Open</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td><a href='/p/%s/reports/%s'>open</a></td></tr>" % (
            ui.esc(r["title"]), ui.esc(r["report_type"]), ui.status_tag(r["status"]),
            r["current_version"], ui.esc(p["project_id"]), ui.esc(r["id"])) for r in rows)
        or "<tr><td colspan='5'>No formal reports.</td></tr>")
    body += "<aside class='panel col-5'><h2>Create report</h2><form method='post' action='/p/%s/reports'><label>Title<input name='title' required></label><label>Type<select name='report_type'><option>research</option><option>evidence</option><option>findings</option><option>other</option></select></label><button>Create report</button></form><h2>Legacy JSON reports</h2><form method='post' action='/p/%s/reports/import-legacy'><label class='check'><input type='checkbox' name='dry_run' value='1' checked> dry run</label><button class='alt small'>Preview / import legacy reports</button></form><p class='meta'>Legacy is imported into the formal model explicitly; original JSON files are never modified. <a href='/p/%s/report'>Open legacy evidence digest →</a></p></aside></div>" % (p["project_id"], p["project_id"], p["project_id"])
    return page("Report models", body, project=p, project_active="reports")


def report_model_detail(conn, p, report_id):
    from .services.reports import get_report, get_version, impact_analysis, list_versions
    try:
        r = get_report(conn, report_id, project_id=p["project_id"])
        versions = list_versions(conn, report_id)
        current = get_version(conn, versions[-1]["id"]) if versions else None
        impact = impact_analysis(conn, current["id"]) if current else {"affected_count": 0, "stale": False}
    except Exception as exc:
        return page("Report", "<h1>报告</h1><div class='notice'>%s</div>" % ui.esc(exc), project=p, project_active="reports"), 404
    body = ui.page_head("Report Studio", r["title"], "版本 %s · 状态 %s · 版本不可覆盖" % (r["current_version"], ui.status_tag(r["status"])))
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>版本</div></div><div class='item'><div class='n'>%s</div><div class='l'>受影响段落</div></div><div class='item'><div class='n'>%s</div><div class='l'>过期</div></div></div>" % (len(versions), impact.get("affected_count"), impact.get("stale"))
    version_nav = "".join("<a href='/p/%s/reports/%s/version/%s'%s>v%s <span class='meta'>%s</span></a>" % (
        ui.esc(p["project_id"]), ui.esc(report_id), ui.esc(x["id"]),
        " aria-current='page'" if current and x["id"] == current["id"] else "",
        ui.esc(x["version"]), ui.esc(x["status"])) for x in reversed(versions)) or "<p class='meta'>没有版本。</p>"
    sections = ""
    if current:
        for sec in current["sections"]:
            pars = "".join("<article class='report-paragraph'><p class='serif'>%s</p><p class='meta'>finding=%s · evidence=%s · locator=%s</p></article>" % (
                ui.esc(par["body"]), ui.esc(par["finding_id"] or "—"), ui.esc(par["evidence_id"] or "—"),
                ui.esc(par["locator"] or "—")) for par in sec["paragraphs"])
            sections += "<section class='report-section'><h2>%s</h2>%s</section>" % (ui.esc(sec["title"]), pars)
    else:
        sections = ui.empty("这个报告还没有版本。")
    try:
        from .services.findings import list_findings
        confirmed = [f for f in list_findings(conn, project_id=p["project_id"], limit=100)
                     if f["status"] == "confirmed"]
    except Exception:
        confirmed = []
    checks = "".join("<label class='check'><input type='checkbox' name='finding_id' value='%s' checked> %s <span class='meta'>%s</span></label>" % (
        ui.esc(f["id"]), ui.esc(f["statement"][:90]), ui.esc(f["finding_type"])) for f in confirmed)
    body += "<div class='report-editor'><aside class='editor-nav'><div class='meta'>Reports</div><h2>Versions</h2>%s<p><a href='/p/%s/reports'>← 报告列表</a></p></aside>" % (
        version_nav, ui.esc(p["project_id"]))
    body += "<section class='editor-main'>%s</section>" % (sections or ui.empty("没有可显示的正文。"))
    body += "<aside class='editor-inspector'><h2>Generate from confirmed findings</h2><form method='post' action='/p/%s/reports/%s/generate'>%s<label>Change summary<input name='change_summary' placeholder='自动生成说明'></label><button>Generate new formal version</button></form><p class='meta'>只有 confirmed 且至少有一条 accepted supporting Evidence 的 Finding 会进入报告。</p>" % (
        p["project_id"], report_id, checks or "<p class='meta'>No confirmed Finding in this project.</p>")
    body += "<h2>Create version (manual)</h2><form method='post' action='/p/%s/reports/%s/versions'><label>Section title<input name='section_title' required></label><label>Paragraph<textarea name='body' rows='4' required></textarea></label><label>Finding ID<input name='finding_id'></label><label>Evidence ID<input name='evidence_id'></label><label>Relation<select name='relation'><option>claim</option><option>supports</option><option>refutes</option><option>context</option><option>inference</option></select></label><label>Change summary<input name='change_summary'></label><button>Save new version</button></form><p class='meta'>保存会创建新的不可变版本；旧版本永不覆盖。</p></aside></div>" % (
        p["project_id"], report_id)
    return page("Report", body, project=p, project_active="reports")


def report_version_edit_page(conn, p, report_id, version_id, error=None):
    """Edit a formal ReportVersion by creating a new immutable version."""
    from .services.reports import get_report, get_version
    try:
        v = get_version(conn, version_id)
        if v["report_id"] != report_id:
            raise ValueError("Report version 不属于该 Report")
        get_report(conn, report_id, project_id=p["project_id"])
    except Exception as exc:
        return page("Edit report", "<h1>Edit report</h1><div class='notice'>%s</div>" % ui.esc(exc),
                    project=p, project_active="reports"), 404
    body = ui.page_head("Report Studio", "Edit v%s" % v["version"],
                        "保存会创建新的 draft 版本；当前版本和历史版本保持不可变。")
    if error:
        body += "<div class='notice'><strong>保存失败</strong><p>%s</p></div>" % ui.esc(error)
    body += "<form method='post' action='/p/%s/reports/%s/version/%s/edit'>" % (
        p["project_id"], report_id, version_id)
    for si, sec in enumerate(v["sections"], 1):
        body += "<section class='panel'><label>Section %s title<input name='section_%s' value='%s' required></label>" % (
            si, ui.esc(sec["id"]), ui.esc(sec["title"]))
        for par in sec["paragraphs"]:
            body += "<label>Paragraph %s<textarea name='body_%s' rows='5' required>%s</textarea></label><p class='meta mono'>finding=%s · evidence=%s · locator=%s</p>" % (
                par["ordinal"], ui.esc(par["id"]), ui.esc(par["body"]),
                ui.esc(par.get("finding_id") or "—"), ui.esc(par.get("evidence_id") or "—"),
                ui.esc(par.get("locator") or "—"))
        body += "</section>"
    body += "<label>Change summary<input name='change_summary' value='%s'></label><button>Save as new draft version</button></form>" % (
        ui.esc("Edit from v%s" % v["version"]))
    body += "<p><a href='/p/%s/reports/%s/version/%s'>← Back to v%s</a></p>" % (
        p["project_id"], report_id, version_id, v["version"])
    return page("Edit report", body, project=p, project_active="reports")

def report_version_page(conn, p, report_id, version_id):
    from .services.reports import get_version
    try:
        v = get_version(conn, version_id)
    except Exception as exc:
        return page("Report version", "<h1>Report version</h1><div class='notice'>%s</div>" % ui.esc(exc), project=p, project_active="reports"), 404
    body = ui.page_head("Report version", "v%s" % v["version"], v["change_summary"] or "")
    body += "<div class='toolbar'><a class='button small' href='/p/%s/reports/%s/version/%s/edit'>Edit as new version</a><a class='button small alt' href='/p/%s/reports/%s/version/%s/export'>Export Markdown</a></div>" % (
        p["project_id"], report_id, version_id, p["project_id"], report_id, version_id)
    body += "<div class='notice'><strong>Traceability</strong> · %d Finding · %d Evidence · %d Conflict 在快照中被引用。段落下方给出 finding_id / evidence_id / locator。</div>" % (
        len(v["findings"]), len(v["evidence"]), len(v["conflicts"]))
    for s in v["sections"]:
        paras = []
        for par in s["paragraphs"]:
            refs = []
            if par.get("finding_id"):
                refs.append("finding_id=%s" % par["finding_id"])
            if par.get("evidence_id"):
                refs.append("evidence_id=%s" % par["evidence_id"])
            if par.get("locator"):
                refs.append("locator=%s" % par["locator"])
            if par.get("relation"):
                refs.append("relation=%s" % par["relation"])
            paras.append("<p class='serif'>%s</p>%s" % (
                ui.esc(par["body"]),
                ("<p class='meta mono'>%s</p>" % ui.esc(" · ".join(refs))) if refs else ""))
        body += "<section class='panel'><h2>%s</h2>%s</section>" % (ui.esc(s["title"]), "".join(paras))
    body += "<p><a href='/p/%s/reports/%s'>← Report</a></p>" % (ui.esc(p["project_id"]), ui.esc(report_id))
    return page("Report version", body, project=p, project_active="reports")


def compose_report(conn, p):
    s = _summarize(conn, p)
    ev = _evidence_rows(conn, p)
    accepted = [e for e in ev if e["decision"] == "accepted" and not e.get("superseded_by")]
    pending = [e for e in ev if e["decision"] == "pending_review" and not e.get("superseded_by")]
    rejected = [e for e in ev if e["decision"] == "rejected" and not e.get("superseded_by")]
    needs = [e for e in ev if e["decision"] == "needs_revision" and not e.get("superseded_by")]
    superseded = [e for e in ev if e.get("superseded_by")]
    lines = ["# " + p["name"], "", "## 研究问题", p["research_question"], "",
             "## 方法与范围", p.get("method") or "文件化研究流程：资料入库、解析、候选、审核、冲突记录、报告版本。", p.get("scope") or "", "",
             "## 来源目录"]
    for x in p.get("sources", []):
        lines.append("- %s — source_id=%s — parse=%s" % (x.get("title"), x.get("source_id"), x.get("parse_status")))
    lines += ["", "## 已接受证据", ""]
    if accepted:
        for e in accepted:
            lines.append("- **%s**（%s）：%s — %s [%s]" % (e["code"], e["source_title"], e["quote"], e["locator"], e["evidence_id"]))
    else:
        lines.append("- 无已接受 Evidence；本报告不能把候选/未审核内容写成结论。")
    lines += ["", "## 待审核证据", ""]
    lines += ["- %s：%s" % (e["code"], e["quote"]) for e in pending] or ["- 无"]
    lines += ["", "## 已拒绝/需修订", ""]
    lines += ["- %s：%s（%s）" % (e["code"], e["decision"], e["reason"]) for e in rejected + needs] or ["- 无"]
    lines += ["", "## 修订历史", ""]
    lines += ["- %s → replaced by %s（旧决定：%s）" % (e["evidence_id"], e["superseded_by"], e["decision"]) for e in superseded] or ["- 无"]
    db_conflicts = _list_conflicts(conn, p["project_id"])
    lines += ["", "## 跨来源争议", ""]
    lines += ["- [%s] %s：%s ↔ %s（%s）" % (c.get("id"), c.get("issue"), c.get("claim_a"), c.get("claim_b"), c.get("status")) for c in db_conflicts] or ["- 无"]
    lines += ["", "## 未解决问题", ""]
    unresolved_items = ["- " + (u.get("text") if isinstance(u, dict) else str(u)) for u in p.get("unresolved", [])]
    unresolved_items += ["- 未解决冲突 [%s]：%s" % (c.get("id"), c.get("issue")) for c in db_conflicts if c.get("status") == "unresolved"]
    lines += unresolved_items or ["- 无"]
    lines += ["", "## 限制", "- 报告由系统按项目内已审核 Evidence 汇总；AI 候选不是正式 Evidence。",
              "- 未解决的统计口径/因果争议不自动合并。", "- 本版本未经真实基金/评审机构审阅。"]
    lines += ["", "## 统计", "- sources=%s documents=%s evidence=%s accepted=%s pending=%s rejected=%s needs_revision=%s conflicts=%s" % (
        s["sources"], s["documents"], s["evidence"], s["accepted"], s["pending"], s["rejected"], s["needs_revision"], s.get("conflicts", 0))]
    return "\n".join(lines) + "\n", {"kind": "evidence_report", "schema_version": 1,
                                      "status": "draft", "summary": s,
                                      "accepted_ids": [e["evidence_id"] for e in accepted],
                                      "pending_ids": [e["evidence_id"] for e in pending]}


def report_compare(conn, p, a, b):
    ra = proj.get_report(p["project_id"], a, PROJECTS_ROOT)
    rb = proj.get_report(p["project_id"], b, PROJECTS_ROOT)
    from .services.research_report import compare_report_versions
    diff = compare_report_versions(p["project_id"], a, b, root=PROJECTS_ROOT)
    body = ui.page_head("Report Studio", "Compare v%s / v%s" % (a, b), "章节/段落/Finding 快照差异；不做自动语义裁决。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>sections added</div></div><div class='item'><div class='n'>%s</div><div class='l'>sections removed</div></div><div class='item'><div class='n'>%s</div><div class='l'>paragraph changes</div></div><div class='item'><div class='n'>%s</div><div class='l'>finding changes</div></div></div>" % (
        len(diff["sections"]["added"]), len(diff["sections"]["removed"]),
        len(diff["paragraphs"]), len(diff["findings"]["changed"]))
    body += "<div class='panel'><h2>Section / paragraph diff</h2><table><thead><tr><th>Section</th><th>Before</th><th>After</th></tr></thead><tbody>%s</tbody></table></div>" % (
        "".join("<tr><td>%s</td><td class='serif'>%s</td><td class='serif'>%s</td></tr>" % (
            ui.esc(x["section"]), ui.esc(x["before"] or ""), ui.esc(x["after"] or "")) for x in diff["paragraphs"])
        or "<tr><td colspan='3'>No paragraph change.</td></tr>")
    body += "<div class='grid'><article class='panel col-6'><h3>v%s</h3>%s</article><article class='panel col-6'><h3>v%s</h3>%s</article></div><p><a href='/p/%s/report'>← Reports</a></p>" % (
        a, md_html(ra.get("markdown", "")), b, md_html(rb.get("markdown", "")), p["project_id"])
    return page("Report compare", body, project=p, project_active="reports")


def operations_page(conn, p):
    s = _summarize(conn, p)
    key_present = bool(os.environ.get("DEEPSEEK_API_KEY"))
    body = ui.page_head("Research Operations", "Operations", "解析、提取、候选和失败状态的只读视图。")
    body += "<div class='grid'><section class='panel col-6'><h2>Pipeline status</h2><div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>sources</div></div><div class='item'><div class='n'>%s</div><div class='l'>documents</div></div><div class='item'><div class='n'>%s</div><div class='l'>candidates</div></div><div class='item'><div class='n'>%s</div><div class='l'>pending</div></div></div><p><a href='/p/%s/sources'>Source Library</a> · <a href='/p/%s/review'>Review</a></p></section>" % (
        s["sources"], s["documents"], s["candidates"], s["pending"], p["project_id"], p["project_id"])
    body += "<aside class='panel col-6'><h2>AI gateway</h2><p>%s</p><p class='meta'>%s</p></aside></div>" % (
        ui.tag("KEY CONFIGURED" if key_present else "KEY MISSING", "ok" if key_present else "bad"),
        "Real extraction available" if key_present else "No API call will be made; manual evidence remains available.")
    body += "<h2>Source parse states</h2><table><thead><tr><th>Source</th><th>Parse</th><th>Document</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (ui.esc(x.get("title")), ui.status_tag(x.get("parse_status")), ui.esc(x.get("document_id"))) for x in p.get("sources", [])) or "<tr><td colspan='3'>No sources.</td></tr>")
    body += "<h2>Candidate state</h2><p>Candidate extraction is separate from Evidence; promotion requires a reviewer.</p><p><a href='/p/%s/candidates'>Open candidate queue →</a></p>" % p["project_id"]
    return page("Research Operations", body, project=p, project_active="operations")


def design_page():
    body = ui.page_head("Design System", "UNSHELTERED UI-1", "结构直接、边界明确、材料优先；无渐变、玻璃拟态、霓虹和装饰性动画。")
    body += "<div class='grid'><section class='panel col-12'><h2>Palette</h2><div class='grid'>"
    for name, color in [("paper", "#f1eee4"), ("ink", "#11110f"), ("steel", "#343835"), ("signal", "#b3261e"), ("ochre", "#a77b20"), ("moss", "#3f5a43"), ("concrete", "#cfcabc")]:
        body += "<div class='col-3'><div style='height:54px;border:2px solid #111;background:%s'></div><p class='meta'>%s · %s</p></div>" % (color, name, color)
    body += "</div></section></div>"
    body += "<div class='grid'><section class='panel col-6'><h2>Type scale</h2><h1>H1 / 46</h1><h2>H2 / 20</h2><h3>H3 / 14</h3><p class='lede'>Lede / 18 serif-adjacent reading.</p><p>Body / 14 operational text. <span class='mono'>Mono / 12 data coordinates.</span></p></section>"
    body += "<section class='panel col-6'><h2>Controls</h2><p><button>Primary action</button> <button class='alt'>Secondary</button> <button class='ghost'>Ghost</button></p><label>Input label<input placeholder='value'></label><label>Select<select><option>option</option></select></label><p>%s %s %s %s</p></section></div>" % (
        ui.tag("status"), ui.status_tag("accepted"), ui.status_tag("pending_review"), ui.status_tag("rejected"))
    body += "<section class='panel'><h2>Dense table</h2><p class='meta'>EXAMPLE COMPONENT DATA — not research findings.</p><table><tr><th>Source</th><th>Locator</th><th>Status</th><th>Value</th></tr><tr><td>Source A</td><td>p.12 · chunk 4</td><td>%s</td><td class='mono'>198 t</td></tr><tr><td>Source B</td><td>p.13 · chunk 5</td><td>%s</td><td class='mono'>1.95 万吨（预计）</td></tr></table></section>" % (ui.status_tag("accepted"), ui.status_tag("needs_revision"))
    body += "<div class='grid'><section class='panel col-6'><h2>Empty state</h2>%s</section><section class='panel col-6'><h2>Notice</h2><div class='notice warn'>Design note: warnings are structural, not decorative.</div></section></div>" % ui.empty("No materials yet.", "<p class='meta'>Ingest a source to begin.</p>")
    body += "<div class='grid'><section class='panel col-6'><h2>Loading state</h2><div class='loading'>Waiting for local operation</div><p class='meta'>Server-rendered v1 has no long async loading; this is the reserved state.</p></section><section class='panel col-6'><h2>Error state</h2><div class='notice'><strong>Operation failed</strong><p>Error text is always visible; no silent failure.</p></div></section></div>"
    body += "<section class='panel'><h2>Reading surface</h2><blockquote>原文引用应该以可读的 serif 节奏出现，并与 chunk 坐标、来源和页码并列；不要把它藏进弹窗。</blockquote><pre>source_id=...  chunk_id=...  locator=p.12</pre></section>"
    return page("Design System", body)
def settings_page(conn, projects):
    counts = {t: conn.execute("SELECT count(*) FROM " + t).fetchone()[0] for t in
              ("sources", "documents", "knowledge_units", "knowledge_evidence", "evidence_reviews")}
    body = ui.page_head("System", "Settings", "只读环境信息；本轮不提供持久配置写入。")
    body += "<p><a href='/design'>Open live design system →</a></p><div class='grid'><section class='panel col-6'><h2>Workspace</h2><table><tr><th>Key</th><th>Value</th></tr><tr><td>Projects root</td><td class='mono'>%s</td></tr><tr><td>Storage root</td><td class='mono'>%s</td></tr><tr><td>Persistence</td><td>project metadata: JSON; sources/evidence: PostgreSQL</td></tr></table></section>" % (
        ui.esc(os.path.abspath(PROJECTS_ROOT)), ui.esc(os.path.abspath(STORAGE_ROOT)))
    body += "<aside class='panel col-6'><h2>Runtime</h2><table><tr><th>Key</th><th>Value</th></tr><tr><td>Reviewer</td><td>%s</td></tr><tr><td>DeepSeek key</td><td>%s</td></tr><tr><td>Version</td><td>UNSHELTERED v1</td></tr></table><p class='meta'>Editing is planned; no secret is displayed.</p></aside></div>" % (
        ui.esc(_reviewer_label()), ui.tag("CONFIGURED" if os.environ.get("DEEPSEEK_API_KEY") else "MISSING", "ok" if os.environ.get("DEEPSEEK_API_KEY") else "bad"))
    body += "<h2>Database counts</h2><table><tr><th>Table</th><th>Rows</th></tr>%s</table>" % "".join("<tr><td>%s</td><td>%s</td></tr>" % (ui.esc(k), v) for k, v in counts.items())
    return page("Settings", body, active="/settings")


def global_operations(conn, projects):
    stats = _project_stats(conn, projects)
    body = ui.page_head("Operations", "Research operations", "所有项目的解析、候选和审核状态。")
    rows = "".join("<tr><td><a href='/p/%s'>%s</a></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(p["project_id"]), ui.esc(p["name"]), ui.status_tag(p.get("status")),
        stats.get(p["project_id"], {}).get("sources", 0), stats.get(p["project_id"], {}).get("documents", 0),
        stats.get(p["project_id"], {}).get("candidates", 0), stats.get(p["project_id"], {}).get("pending", 0)) for p in projects)
    body += "<table><thead><tr><th>Project</th><th>Name</th><th>Status</th><th>Sources</th><th>Docs</th><th>Candidates</th><th>Pending</th></tr></thead><tbody>%s</tbody></table>" % (
        rows or "<tr><td colspan='7'>No projects.</td></tr>")
    return page("Operations", body, active="/operations")


# ---------------------------------------------------------------------------
# FULL PRODUCT UI: global modules
# ---------------------------------------------------------------------------
RESEARCH_ROOT = os.environ.get("UNSHELTERED_RESEARCH_DIR", "data/research")
INBOX_ROOT = os.environ.get("UNSHELTERED_INBOX_DIR", "inbox")


def _all_sources(conn):
    return conn.execute("""
        SELECT s.id,s.title,s.kind,s.year,s.language,s.access,s.created_at,
               d.id,d.page_count,d.status,sf.id,sf.storage_path,sf.sha256
        FROM sources s
        LEFT JOIN documents d ON d.source_id=s.id AND d.is_current=true
        LEFT JOIN source_files sf ON sf.id=d.source_file_id
        ORDER BY s.created_at DESC, s.id DESC
    """).fetchall()


def _project_index(projects):
    by_source, docs = {}, {}
    for p in projects:
        for s in p.get("sources", []):
            if s.get("source_id"):
                by_source[str(s["source_id"])] = p
            if s.get("document_id"):
                docs[str(s["document_id"])] = p
        for d in p.get("documents", []):
            if d:
                docs[str(d)] = p
    return by_source, docs


def _project_for_source(projects, source_id):
    for p in projects:
        if any(str(x.get("source_id")) == str(source_id) for x in p.get("sources", [])):
            return p["project_id"]
    return ""


def _project_link(p, path, label):
    return "<a href='/p/%s/%s'>%s</a>" % (ui.esc(p["project_id"]), path, ui.esc(label))


def _module_grid():
    mods = [
        ("/inbox", "01 / INBOX", "Files awaiting registration"),
        ("/sources", "02 / SOURCES", "Rights, files, provenance"),
        ("/documents", "03 / DOCUMENTS", "Parsed documents"),
        ("/reader", "04 / READER", "Text, chunks, locators"),
        ("/search", "04b / SEARCH", "Cross-source lexical retrieval"),
        ("/evidence", "05 / EVIDENCE", "Review queue and history"),
        ("/knowledge", "06 / KNOWLEDGE", "Cards and evidence status"),
        ("/research", "07 / RESEARCH", "Projects and workspaces"),
        ("/findings", "08 / FINDINGS", "Human-reviewed findings"),
        ("/conflicts", "09 / CONFLICTS", "Unresolved contradictions"),
        ("/reports", "10 / REPORTS", "Versioned synthesis"),
        ("/tasks", "11 / TASKS", "Parse, extract, research"),
        ("/ai", "12 / AI GATEWAY", "Calls, budgets, audit"),
        ("/tools", "13 / TOOLS", "Adapters and versions"),
        ("/settings", "14 / SETTINGS", "Local configuration"),
        ("/monitoring", "15 / SYSTEM", "Health and integrity"),
    ]
    zh = {"INBOX": "收件箱", "SOURCES": "资料来源", "DOCUMENTS": "文档", "READER": "阅读器",
          "SEARCH": "检索", "EVIDENCE": "证据", "KNOWLEDGE": "知识卡", "RESEARCH": "研究",
          "FINDINGS": "研究发现", "CONFLICTS": "冲突", "REPORTS": "报告", "TASKS": "任务中心",
          "AI GATEWAY": "AI 记录", "TOOLS": "工具", "SETTINGS": "系统设置", "SYSTEM": "系统监控"}
    return "<div class='module-grid'>%s</div>" % "".join(
        "<a class='module' href='%s'><div class='kicker'>%s</div><strong>%s</strong></a>" % (
            href, ui.esc(k), ui.esc(zh.get(k.split('/')[-1].strip(), k.split('/')[-1].strip())))
        for href, k, _ in mods)


def inbox_page(conn, projects):
    files = []
    if os.path.isdir(INBOX_ROOT):
        for name in sorted(os.listdir(INBOX_ROOT))[:200]:
            path = os.path.join(INBOX_ROOT, name)
            if os.path.isfile(path):
                files.append((name, os.path.getsize(path), os.path.getmtime(path)))
    body = ui.page_head("Intake", "INBOX", "未登记文件先在这里可见；登记、哈希、去重和解析仍由统一 ingest 服务完成。")
    body += _module_grid()
    body += "<div class='grid'><section class='panel col-7'><h2>Files in inbox</h2><table><thead><tr><th>File</th><th>Size</th><th>Modified</th><th>Action</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s</td><td class='meta'>%s</td><td><a href='/sources'>register via Sources</a></td></tr>" % (
            ui.esc(n), ui.esc(sz), ui.esc(__import__('datetime').datetime.fromtimestamp(mt).isoformat(timespec='seconds'))) for n, sz, mt in files)
        or "<tr><td colspan='4'>INBOX is empty. Use the form on the right to register a rights-clear file.</td></tr>")
    options = "".join("<option value='%s'>%s</option>" % (ui.esc(p["project_id"]), ui.esc(p["name"])) for p in projects)
    body += "</section><aside class='panel col-5'><h2>Register into project</h2><form method='post' action='/inbox' enctype='multipart/form-data'>" \
            "<label>Project<select name='project_id' required>%s</select></label>" \
            "<label>File<input type='file' name='file' required></label><label>Title<input name='title' required></label>" \
            "<div class='form-row'><div><label>Kind<select name='kind'><option>report</option><option>book</option><option>paper</option><option>news</option><option>data</option><option>video</option><option>interview</option></select></label></div>" \
            "<div><label>Language<input name='language' value='zh'></label></div></div>" \
            "<label>Year<input name='year' type='number' min='-3000' max='2200'></label>" \
            "<label>Parse now<select name='parse'><option value='1'>yes</option><option value='0'>no</option></select></label>" \
            "<button>Register and parse</button></form><p class='meta'>No automatic registration without an explicit project. A1 remains blocked.</p></aside></div>" % (
                options or "<option value=''>No project — create one first</option>")
    return page("INBOX", body, active="/inbox")


def global_sources(conn, projects):
    by_source, _ = _project_index(projects)
    rows = _all_sources(conn)
    body = ui.page_head("Source Library", "Sources", "所有已登记材料；文件、哈希、解析状态和项目归属。")
    first_project = projects[0]["project_id"] if projects else None
    body += "<div class='toolbar'><a class='button' href='%s'>Upload source</a><a class='button ghost' href='/inbox'>INBOX</a><a class='button ghost' href='/projects'>Projects</a></div>" % (
        ("/p/%s/sources" % ui.esc(first_project)) if first_project else "/projects")
    body += "<table><thead><tr><th>Source</th><th>Kind</th><th>Year</th><th>Access</th><th>Document</th><th>Parse</th><th>Project</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td><strong>%s</strong><div class='meta mono'>%s</div></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r[1]), ui.esc(r[0]), ui.esc(r[2]), ui.esc(r[3]), ui.esc(r[5]), ui.esc(r[6]),
            ui.status_tag(r[9] or "no document"),
            _project_link(by_source[str(r[0])], "sources", by_source[str(r[0])]["name"]) if str(r[0]) in by_source else "<span class='meta'>unassigned</span>") for r in rows)
        or "<tr><td colspan='7'>No sources.</td></tr>")
    body += "<section class='panel'><h2>Rights boundary</h2><p class='meta'>A1/N1 remain blocked until authorization is verified. Do not upload or process materials without a rights record.</p></section>"
    return page("Sources", body, active="/sources")


def global_documents(conn, projects):
    by_source, by_doc = _project_index(projects)
    rows = conn.execute("""
        SELECT d.id,d.source_id,s.title,d.page_count,d.status,d.parser,d.created_at,
               (SELECT count(*) FROM chunks c WHERE c.document_id=d.id)
        FROM documents d JOIN sources s ON s.id=d.source_id
        WHERE d.is_current=true ORDER BY d.created_at DESC LIMIT 300
    """).fetchall()
    body = ui.page_head("Documents", "Documents", "解析产物和 Chunk 索引；打开 Reader 进行原文定位。")
    body += "<table><thead><tr><th>Document</th><th>Source</th><th>Pages</th><th>Chunks</th><th>Parser</th><th>Status</th><th>Reader</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r[0]), ui.esc(r[2]), ui.esc(r[3]), ui.esc(r[7]), ui.esc(r[5]),
            ui.status_tag(r[4]),
            "<a href='/p/%s/doc/%s'>open</a>" % (ui.esc(by_doc[str(r[0])]["project_id"]), ui.esc(r[0])) if str(r[0]) in by_doc else "<span class='meta'>project missing</span>") for r in rows)
        or "<tr><td colspan='7'>No documents. Parse a source first.</td></tr>")
    return page("Documents", body, active="/documents")


def global_reader(conn, projects):
    _, by_doc = _project_index(projects)
    docs = conn.execute("""SELECT d.id,s.title,d.page_count FROM documents d JOIN sources s ON s.id=d.source_id
                           WHERE d.is_current=true ORDER BY d.created_at DESC LIMIT 100""").fetchall()
    cards = "".join("<article class='panel col-4'><div class='meta mono'>%s</div><h3>%s</h3><p class='meta'>%s pages</p><p><a class='button small' href='/p/%s/doc/%s'>Open reader</a></p></article>" % (
        ui.esc(d[0]), ui.esc(d[1]), ui.esc(d[2]), ui.esc(by_doc[str(d[0])]["project_id"]), ui.esc(d[0])) for d in docs if str(d[0]) in by_doc)
    body = ui.page_head("Reader", "PDF / Text Reader", "选择文档查看原文、页码、Chunk 和引用定位。")
    body += "<div class='grid'>%s</div>" % (cards or ui.empty("No readable document. Add a source and parse it."))
    return page("Reader", body, active="/reader")


def global_evidence(conn, projects):
    all_rows = []
    for p in projects:
        try:
            for e in _evidence_rows(conn, p):
                e["_p"] = p
                all_rows.append(e)
        except Exception:
            continue
    all_rows.sort(key=lambda x: x["evidence_id"], reverse=True)
    body = ui.page_head("Evidence", "Evidence ledger", "唯一可接受的结论单位：原文、来源、locator、审核历史。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>evidence</div></div><div class='item'><div class='n'>%s</div><div class='l'>pending</div></div><div class='item'><div class='n'>%s</div><div class='l'>accepted</div></div><div class='item'><div class='n'>%s</div><div class='l'>needs revision</div></div></div>" % (
        len(all_rows), sum(1 for e in all_rows if e["decision"] == "pending_review"),
        sum(1 for e in all_rows if e["decision"] == "accepted"),
        sum(1 for e in all_rows if e["decision"] == "needs_revision"))
    body += "<table><thead><tr><th>Code</th><th>Quote</th><th>Source / locator</th><th>Decision</th><th>Project</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td class='serif'>%s</td><td>%s<br><span class='meta'>%s</span></td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(e["code"]), ui.esc(e["quote"][:180]), ui.esc(e["source_title"]), ui.esc(e["locator"]),
            ui.status_tag(e["decision"]), _project_link(e["_p"], "review?evidence_id=" + ui.esc(e["evidence_id"]), e["_p"]["name"])) for e in all_rows)
        or "<tr><td colspan='5'>No Evidence. Add manual evidence in the Reader or extract a candidate.</td></tr>")
    return page("Evidence", body, active="/evidence")


def global_knowledge(conn, projects):
    by_source, _ = _project_index(projects)
    rows = conn.execute("""
        SELECT u.id,u.code,u.kind,u.statement,u.source_id,s.title,u.locator,u.quote,
               u.review_state,u.evidence_status,u.provenance,
               (SELECT count(*) FROM knowledge_evidence e WHERE e.knowledge_unit_id=u.id)
        FROM knowledge_units u JOIN sources s ON s.id=u.source_id
        WHERE u.deleted_at IS NULL ORDER BY u.created_at DESC LIMIT 300
    """).fetchall()
    body = ui.page_head("Knowledge", "Knowledge cards", "事实、概念、方法、观点分开；审核状态和 Evidence 数量直接可见。")
    body += "<div class='toolbar'><span class='tag'>%d units</span><span class='tag'>%d with evidence</span><span class='tag'>%d approved</span></div>" % (
        len(rows), sum(1 for r in rows if r[11]), sum(1 for r in rows if r[8] == "approved"))
    body += "<table><thead><tr><th>Code / kind</th><th>Statement</th><th>Source / locator</th><th>Review</th><th>Evidence</th><th>Project</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td><strong>%s</strong><div class='meta'>%s · %s</div></td><td>%s</td><td>%s<br><span class='meta'>%s</span></td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r[1]), ui.esc(r[2]), ui.esc(r[10]), ui.esc(r[3]), ui.esc(r[5]), ui.esc(r[6]),
            ui.status_tag(r[8]), ui.esc(r[11]),
            _project_link(by_source[str(r[4])], "knowledge", by_source[str(r[4])]["name"]) if str(r[4]) in by_source else "<span class='meta'>unassigned</span>") for r in rows)
        or "<tr><td colspan='6'>No knowledge units.</td></tr>")
    return page("Knowledge", body, active="/knowledge")


def research_page(conn, projects):
    from .services.research_task import list_research
    data = list_research(RESEARCH_ROOT)
    body = ui.page_head("Research", "Research workspaces", "项目与文件化研究任务；研究 Brief 不是正式批准成果。")
    rows = "".join("<tr><td><strong>%s</strong><div class='meta mono'>%s</div></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(t.get("title")), ui.esc(t.get("research_id")), ui.esc(t.get("status")),
        ui.esc(t.get("units")), ui.esc(t.get("evidence")), "brief" if t.get("has_brief") else "no brief") for t in data["tasks"])
    body += "<div class='grid'><section class='panel col-7'><h2>Research tasks</h2><table><thead><tr><th>Task</th><th>Status</th><th>Units</th><th>Evidence</th><th>Brief</th></tr></thead><tbody>%s</tbody></table></section>" % (rows or "<tr><td colspan='5'>No research tasks.</td></tr>")
    body += "<aside class='panel col-5'><h2>Projects</h2>%s</aside></div>" % (
        "".join("<p><a href='/p/%s'>%s</a><br><span class='meta'>%s</span></p>" % (ui.esc(p["project_id"]), ui.esc(p["name"]), ui.esc(p["research_question"])) for p in projects) or "<p class='meta'>No projects.</p>")
    return page("Research", body, active="/research")


def findings_page(conn, projects):
    from .services.research_task import list_research, task_summary
    data = list_research(RESEARCH_ROOT)
    rows = []
    for t in data["tasks"]:
        try:
            detail = task_summary(RESEARCH_ROOT, t["research_id"])
            for f in [t.get("review_statuses", {})]:
                pass
            rows.append((t, detail))
        except Exception:
            rows.append((t, {}))
    body = ui.page_head("Findings", "Findings", "人工确认的 verified_fact、推断和未知必须分开；没有 supporting evidence 的 verified_fact 不得存在。")
    body += "<div class='grid'><section class='panel col-8'><table><thead><tr><th>Research</th><th>Status</th><th>Findings</th><th>Comparisons</th><th>Review</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(t.get("research_id")), ui.status_tag(t.get("status")), ui.esc(d.get("findings_count", 0)),
            ui.esc(d.get("comparison_count", 0)), ui.esc(d.get("review_statuses", {}))) for t, d in rows)
        or "<tr><td colspan='5'>No findings.</td></tr>")
    detail_rows = []
    for t, d in rows:
        fpath = os.path.join(RESEARCH_ROOT, t.get("research_id", ""), "findings.json")
        try:
            with open(fpath, encoding="utf-8") as fh:
                doc = json.load(fh)
            for f in doc.get("findings", []):
                detail_rows.append((t.get("research_id"), f))
        except (OSError, ValueError):
            pass
    body += "</section><aside class='panel col-4'><h2>Rule</h2><p>A finding is not accepted because it exists. verified_fact requires reviewer, human note and non-empty supporting Evidence. AI candidates remain separate.</p></aside></div>"
    body += "<div class='panel'><h2>Finding detail</h2><table><thead><tr><th>Research</th><th>Type</th><th>Status</th><th>Statement</th><th>Supporting Evidence</th></tr></thead><tbody>%s</tbody></table></div>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='mono'>%s</td></tr>" % (
            ui.esc(rid), ui.esc(f.get("finding_type")), ui.esc(f.get("status")),
            ui.esc(f.get("statement")), ui.esc(", ".join(f.get("supporting_evidence_ids") or []))) for rid, f in detail_rows)
        or "<tr><td colspan='5'>No finding detail files.</td></tr>")
    return page("Findings", body, active="/findings")


def conflicts_page(conn, projects):
    rows = []
    for p in projects:
        try:
            for c in _list_conflicts(conn, p["project_id"]):
                rows.append((p, c))
        except Exception:
            continue
    body = ui.page_head("Conflicts", "Conflicts", "正式持久化冲突：双方 Evidence、Source、定位、裁决和历史。")
    body += "<table><thead><tr><th>Project</th><th>Issue</th><th>Type</th><th>Status</th><th>Version</th><th>Detail</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td><a href='/conflicts/%s'>open</a></td></tr>" % (
            ui.esc(p["name"]), ui.esc(c["issue"]), ui.esc(c["conflict_type"]),
            ui.status_tag(c["status"]), c["version"], ui.esc(c["id"])) for p, c in rows)
        or "<tr><td colspan='6'>No persisted conflicts.</td></tr>")
    return page("Conflicts", body, active="/conflicts")


def conflict_detail_page(conn, conflict_id):
    from .services.conflicts import ConflictError, get_conflict
    try:
        c = get_conflict(conn, conflict_id)
    except ConflictError as exc:
        return page("Conflict", "<h1>Conflict not found</h1><div class='notice'>%s</div>" % ui.esc(exc), active="/conflicts"), 404
    evidence_rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='serif'>%s</td><td><a href='/p/%s/doc/%s?chunk=%s'>%s</a></td></tr>" % (
        ui.esc(e["side"]), ui.esc(e["evidence_id"]), ui.esc(e["source_title"]),
        ui.esc(e["locator"]), ui.esc(e["quote"]), ui.esc(c["project_id"]),
        ui.esc(e["document_id"]), ui.esc(e["chunk_id"]), ui.esc(e["document_id"][:8])) for e in c["evidence"])
    history = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (
        ui.esc(h["action"]), ui.esc(h["from_status"] or ""), ui.esc(h["to_status"] or ""),
        ui.esc(h["resolution"] or ""), ui.esc(h["reason"] or ""), ui.esc(h["reviewer"] or h["actor"]),
        ui.esc(h["created_at"])) for h in c["history"])
    body = ui.page_head("Conflict", c["issue"], "项目：%s · 类型：%s · 版本：%s" % (
        c["project_id"], c["conflict_type"], c["version"]))
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>status</div></div><div class='item'><div class='n'>%s</div><div class='l'>evidence</div></div><div class='item'><div class='n'>%s</div><div class='l'>version</div></div></div>" % (
        ui.status_tag(c["status"]), len(c["evidence"]), c["version"])
    body += "<div class='grid'><section class='panel col-7'><h2>Claims</h2><p><strong>A:</strong> %s</p><p><strong>B:</strong> %s</p><p class='meta'>%s</p><h2>Evidence</h2><table><thead><tr><th>Side</th><th>Evidence</th><th>Source</th><th>Locator</th><th>Quote</th><th>Document</th></tr></thead><tbody>%s</tbody></table><h2>History</h2><table><thead><tr><th>Action</th><th>From</th><th>To</th><th>Resolution</th><th>Reason</th><th>Reviewer</th><th>At</th></tr></thead><tbody>%s</tbody></table></section>" % (
        ui.esc(c["claim_a"]), ui.esc(c["claim_b"]), ui.esc(c["description"] or ""),
        evidence_rows or "<tr><td colspan='6'>No evidence linked.</td></tr>",
        history or "<tr><td colspan='7'>No history.</td></tr>")
    body += "<aside class='panel col-5'><h2>Add evidence</h2><form method='post' action='/conflicts/%s/evidence'><input type='hidden' name='project_id' value='%s'><label>Evidence ID<input name='evidence_id' required></label><label>Side<select name='side'><option>a</option><option>b</option><option>support</option><option>refute</option><option>context</option></select></label><label>Finding ID<input name='finding_id'></label><button>Add evidence</button></form><h2>Resolve</h2><form method='post' action='/conflicts/%s/resolve'><input type='hidden' name='project_id' value='%s'><label>Status<select name='status'><option>retained</option><option>resolved</option><option>needs_investigation</option></select></label><label>Resolution<input name='resolution'></label><label>Reviewer<input name='reviewer' required></label><label>Reason<input name='reason' required></label><button>Record adjudication</button></form><h2>Reopen</h2><form method='post' action='/conflicts/%s/reopen'><input type='hidden' name='project_id' value='%s'><label>Reviewer<input name='reviewer' required></label><label>Reason<input name='reason' required></label><button>Reopen</button></form></aside></div>" % (
        c["id"], c["project_id"], c["id"], c["project_id"], c["id"], c["project_id"])
    return page("Conflict", body, active="/conflicts")


def _list_conflicts(conn, project_id):
    from .services.conflicts import list_conflicts
    return list_conflicts(conn, project_id)


def reports_page_global(conn, projects):
    by_id = {p["project_id"]: p for p in projects}
    formal = conn.execute("""SELECT r.id,r.project_id,r.title,r.current_version,r.status,r.updated_at
                             FROM reports r ORDER BY r.updated_at DESC LIMIT 200""").fetchall()
    legacy = [(p, r) for p in projects for r in p.get("report_versions", [])]
    body = ui.page_head("Reports", "Reports", "统一 Report 模型：Report → Version → Section → Paragraph；legacy JSON 仅作历史兼容。")
    body += "<div class='toolbar'><span class='tag'>%d formal reports</span><span class='tag'>%d legacy versions</span></div>" % (
        len(formal), len(legacy))
    body += "<table><thead><tr><th>Project</th><th>Title</th><th>Current version</th><th>Status</th><th>Updated</th><th>Open</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>v%s</td><td>%s</td><td class='meta'>%s</td><td><a href='/p/%s/reports/%s'>open</a></td></tr>" % (
            ui.esc((by_id.get(r[1]) or {}).get("name") or r[1]), ui.esc(r[2]), ui.esc(r[3]),
            ui.status_tag(r[4]), ui.esc(str(r[5])[:19].replace("T", " ")), ui.esc(r[1]), ui.esc(r[0])) for r in formal)
        or "<tr><td colspan='6'>No formal report.</td></tr>")
    body += "<h2>Legacy JSON report versions</h2><table><thead><tr><th>Project</th><th>Version</th><th>Status</th><th>Created</th><th>Open</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td>v%s</td><td>%s</td><td class='meta'>%s</td><td><a href='/p/%s/report/%s'>open</a> · <a href='/p/%s/report/%s/download'>md</a></td></tr>" % (
            ui.esc(p["name"]), ui.esc(r.get("version")), ui.status_tag(r.get("status") or "draft"),
            ui.esc(str(r.get("created_at") or "")[:19].replace("T", " ")), ui.esc(p["project_id"]), ui.esc(r.get("version")),
            ui.esc(p["project_id"]), ui.esc(r.get("version"))) for p, r in legacy)
        or "<tr><td colspan='5'>No legacy report versions.</td></tr>")
    return page("Reports", body, active="/reports")



def task_detail_page(conn, task_id):
    row = conn.execute("""SELECT id,task_type,status,attempts,max_attempts,created_by,created_at,
                                 started_at,finished_at,error_class,error_message_redacted,
                                 idempotency_key,input,output FROM task_runs WHERE id=%s""", (task_id,)).fetchone()
    if not row:
        return page("Task", "<h1>任务不存在</h1><div class='notice'>Task 不存在</div>", active="/tasks"), 404
    body = ui.page_head("Task Center", "任务 %s" % str(row[0])[:12], "真实 task_runs 记录；输入、输出和错误均来自数据库。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>类型</div></div><div class='item'><div class='n'>%s</div><div class='l'>状态</div></div><div class='item'><div class='n'>%s/%s</div><div class='l'>尝试</div></div><div class='item'><div class='n'>%s</div><div class='l'>幂等键</div></div></div>" % (
        ui.esc(row[1]), ui.status_tag(row[2]), ui.esc(row[3]), ui.esc(row[4]), ui.esc((row[11] or "—")[:24]))
    body += "<div class='task-layout'><div class='task-detail-main'>"
    body += "<dl class='kv'><dt>Task ID</dt><dd class='mono'>%s</dd><dt>创建者</dt><dd>%s</dd><dt>创建</dt><dd>%s</dd><dt>开始</dt><dd>%s</dd><dt>完成</dt><dd>%s</dd><dt>错误类</dt><dd>%s</dd></dl>" % (
        ui.esc(row[0]), ui.esc(row[5] or ""), ui.esc(row[6]), ui.esc(row[7] or "—"), ui.esc(row[8] or "—"), ui.esc(row[9] or ""))
    body += "<h2>Input</h2><pre>%s</pre><h2>Output</h2><pre>%s</pre>" % (
        ui.esc(json.dumps(row[12], ensure_ascii=False, indent=2) if row[12] is not None else "—"),
        ui.esc(json.dumps(row[13], ensure_ascii=False, indent=2) if row[13] is not None else "—"))
    body += "</div><aside class='task-detail-side'><div class='panel'><div class='meta'>TASK CONTROL</div><h2>Actions</h2>"
    if row[2] == "failed" and row[1] == "parse":
        body += "<form method='post' action='/tasks/%s/retry'><button>Retry parse</button></form>" % ui.esc(row[0])
    if row[2] == "queued":
        body += "<form method='post' action='/tasks/%s/cancel'><button class='ghost'>Cancel queued task</button></form><p class='meta'>只有 queued 可安全取消；running 不会被 HTTP 请求中断。</p>" % ui.esc(row[0])
    body += "<h2>错误</h2><p class='meta'>%s</p><p><a href='/tasks'>← 任务中心</a></p></div></aside></div>" % (ui.esc(row[10] or "—"))
    return page("Task detail", body, active="/tasks")


def tasks_page(conn):
    rows = conn.execute("""SELECT id,task_type,status,attempts,max_attempts,created_by,created_at,finished_at,
                                  error_class,error_message_redacted FROM task_runs ORDER BY created_at DESC LIMIT 200""").fetchall()
    body = ui.page_head("Task Center", "Task Center", "解析、提取、研究、备份等任务的统一运行记录；失败和待人工状态不隐藏。")
    body += "<div class='status-strip'>%s</div>" % "".join("<div class='item'><div class='n'>%s</div><div class='l'>%s</div></div>" % (
        sum(1 for r in rows if r[2] == s), s) for s in ("queued", "running", "succeeded", "failed", "canceled", "needs_review"))
    body += "<table><thead><tr><th>Task</th><th>Type</th><th>Status</th><th>Attempts</th><th>Created</th><th>Error</th><th>Action</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td class='mono'><a href='/tasks/%s'>%s</a></td><td>%s</td><td>%s</td><td>%s/%s</td><td class='meta'>%s</td><td class='meta'>%s</td><td>%s</td></tr>" % (
            ui.esc(r[0]), ui.esc(r[0]), ui.esc(r[1]), ui.status_tag(r[2]), ui.esc(r[3]), ui.esc(r[4]),
            ui.esc(str(r[6])[:19].replace("T", " ")), ui.esc(r[8] or r[9] or ""),
            ("<form method='post' action='/tasks/%s/retry' style='display:inline'><button class='small'>Retry parse</button></form>" % ui.esc(r[0])) if r[1] == "parse" and r[2] == "failed" else "") for r in rows)
        or "<tr><td colspan='7'>No task records.</td></tr>")
    files = conn.execute("""SELECT f.id,s.title,f.mime FROM source_files f JOIN sources s ON s.id=f.source_id
                            ORDER BY f.created_at DESC LIMIT 100""").fetchall()
    body += "<div class='panel'><h2>Create parse task</h2><form method='post' action='/tasks'><label>Source file<select name='source_file_id'>%s</select></label><label>Parser<select name='parser'><option value='pymupdf'>pymupdf</option><option value='pdfplumber'>pdfplumber</option></select></label><button>Start parse (synchronous)</button></form><p class='meta'>No background scheduler is installed; this action runs in the request and writes task_runs.</p></div>" % (
        "".join("<option value='%s'>%s · %s</option>" % (ui.esc(f[0]), ui.esc(f[1]), ui.esc(f[2])) for f in files) or "<option value=''>No source files</option>")
    return page("Task Center", body, active="/tasks")


def ai_gateway_page(conn):
    calls = conn.execute("""SELECT request_id,provider,model,status,http_status,total_tokens,
                                   cost_estimated,cost_currency,price_version,started_at,finished_at,error_code
                            FROM model_calls ORDER BY started_at DESC LIMIT 100""").fetchall()
    budget = conn.execute("""SELECT scope,period_kind,cap_usd,reserved_usd,spent_usd,period_start
                             FROM budget_periods ORDER BY period_start DESC,scope LIMIT 50""").fetchall()
    body = ui.page_head("AI Gateway", "AI / Model Gateway", "DeepSeek 调用、Token、费用估算、预算和审计；估算不是账单。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>calls</div></div><div class='item'><div class='n'>%s</div><div class='l'>unknown</div></div><div class='item'><div class='n'>%s</div><div class='l'>budget rows</div></div><div class='item'><div class='n'>%s</div><div class='l'>audit files</div></div></div>" % (
        len(calls), sum(1 for c in calls if c[3] == "outcome_unknown"), len(budget),
        len([x for x in os.listdir(os.environ.get("UNSHELTERED_AI_AUDIT_DIR", "data/ai_audit")) if x.endswith(".json")]) if os.path.isdir(os.environ.get("UNSHELTERED_AI_AUDIT_DIR", "data/ai_audit")) else 0)
    body += "<div class='grid'><section class='panel col-8'><h2>Recent calls</h2><table><thead><tr><th>Request</th><th>Model</th><th>Status</th><th>Tokens</th><th>Est. USD</th><th>Price</th><th>When</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s/%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (
            ui.esc(c[0]), ui.esc(c[1]), ui.esc(c[2]), ui.status_tag(c[3]), ui.esc(c[5]),
            ui.esc(c[6]), ui.esc(c[8]), ui.esc(str(c[9])[:19].replace("T", " "))) for c in calls)
        or "<tr><td colspan='7'>No model calls. Configure a key and use the candidate path; no mock spend is created here.</td></tr>")
    body += "</section><aside class='panel col-4'><h2>Budget</h2><table><thead><tr><th>Scope</th><th>Cap</th><th>Reserved</th><th>Spent</th></tr></thead><tbody>%s</tbody></table><p class='meta'>Prices: 2026-12-official-docs. Costs are program estimates, not invoices. Unknown calls remain held until manual resolution.</p></aside></div>" % (
        "".join("<tr><td class='mono'>%s<br>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (ui.esc(b[0]), ui.esc(b[1]), ui.esc(b[2]), ui.esc(b[3]), ui.esc(b[4])) for b in budget)
        or "<tr><td colspan='4'>No budget periods.</td></tr>")
    return page("AI Gateway", body, active="/ai")


def tools_page(conn):
    tools = [
        ("PyMuPDF", "PDF parsing", "installed", "mupdf / local library"),
        ("pdfplumber", "PDF layout", "installed", "local library"),
        ("pypdf", "PDF fallback", "available", "not wired in current parser"),
        ("Docling", "structured PDF", "evaluated", "adapter not enabled"),
        ("Trafilatura", "web extraction", "evaluated", "adapter not enabled"),
        ("Playwright", "web capture", "evaluated", "not enabled"),
        ("APScheduler", "scheduling", "evaluated", "DB task_runs used"),
        ("Tenacity", "retry", "evaluated", "bounded retry in Gateway"),
        ("pgvector", "vector index", "extension", "migration 009 only; no embeddings"),
        ("Instructor", "structured LLM", "evaluated", "JSON schema validated in service"),
        ("LangExtract", "structured LLM", "evaluated", "not enabled"),
    ]
    body = ui.page_head("Tools", "Tool management", "工具优先作为依赖库/适配器接入现有业务链；不复制完整产品，不建平行管线。")
    body += "<table><thead><tr><th>Tool</th><th>Function</th><th>Status</th><th>Integration note</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td><strong>%s</strong></td><td>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (
            ui.esc(t), ui.esc(f), ui.tag(s, "ok" if s == "installed" else "pending"), ui.esc(n)) for t, f, s, n in tools))
    body += "<div class='notice warn'><strong>No credentials or license claims are inferred.</strong> Installed libraries are used through existing adapters; evaluated tools require a separate install/license review.</div>"
    return page("Tools", body, active="/tools")




def search_page(conn, projects, query="", kind=""):
    from .services.search import search_chunks
    from .services.knowledge_search import search_knowledge
    q = (query or "").strip()
    valid_types = {"", "project", "document", "source", "chunk", "knowledge",
                   "evidence", "finding", "report", "conflict"}
    kind = kind if kind in valid_types else ""
    body = ui.page_head("Retrieval", "Search", "全文检索 Chunk 与 Knowledge；这是确定性的 LIKE 检索，不是向量语义检索。")
    body += "<form class='toolbar' method='get' action='/search'><input name='q' value='%s' placeholder='汉字 / 数字 / 术语' style='min-width:360px'><input type='hidden' name='type' value='%s'><button>Search</button><span class='meta'>当前类型：%s</span></form>" % (
        ui.esc(q), ui.esc(kind), ui.esc(kind or "全部"))
    tabs = [("", "全部"), ("project", "项目"), ("document", "文档"), ("source", "来源"),
            ("chunk", "Chunk"), ("knowledge", "知识卡"), ("evidence", "证据"),
            ("finding", "发现"), ("report", "报告"), ("conflict", "冲突")]
    body += "<div class='tabs'>%s</div>" % "".join(
        "<a href='?q=%s&type=%s'%s>%s</a>" % (ui.esc(q), ui.esc(t),
            " aria-current='page'" if kind == t else "", ui.esc(label)) for t, label in tabs)
    if q:
        from .services.search import search_all
        pids = [x["project_id"] for x in projects]
        try:
            scoped = conn.execute(
                "SELECT DISTINCT source_id FROM project_sources WHERE project_id = ANY(%s)",
                (pids,)).fetchall() if pids else []
            scoped_sids = [str(r[0]) for r in scoped]
            data = search_all(conn, q, limit=80, source_ids=scoped_sids)
        except Exception:
            data = {"chunks": [], "knowledge": [], "sources": [], "engine": "error", "fallback": []}
        chunks = data.get("chunks", [])
        k = {"records": data.get("knowledge", [])}
        pids = [x["project_id"] for x in projects]
        extra = {"project": [], "document": [], "evidence": [], "finding": [],
                 "conflict": [], "report": []}
        if pids:
            like = "%" + q + "%"
            extra["project"] = [{"id": p["project_id"], "title": p["name"],
                                 "sub": p.get("research_question") or ""}
                                for p in projects if q.lower() in (p.get("name") or "").lower()
                                or q.lower() in (p.get("research_question") or "").lower()]
            extra["document"] = [{"id": str(r[0]), "title": r[1], "project_id": str(r[2]),
                                  "sub": r[3] or ""} for r in conn.execute(
                """SELECT d.id,s.title,ps.project_id,d.status FROM documents d
                   JOIN sources s ON s.id=d.source_id
                   JOIN project_sources ps ON ps.source_id=d.source_id
                   WHERE d.is_current AND ps.project_id = ANY(%s) AND s.title ILIKE %s
                   ORDER BY d.created_at DESC LIMIT 20""", (pids, like)).fetchall()]
            extra["evidence"] = [{"id": str(r[0]), "quote": r[1], "project_id": str(r[2]),
                                  "locator": r[3], "source_id": str(r[4])} for r in conn.execute(
                """SELECT e.id,e.quote,ps.project_id,e.locator,u.source_id
                   FROM knowledge_evidence e JOIN knowledge_units u ON u.id=e.knowledge_unit_id
                   JOIN project_sources ps ON ps.source_id=u.source_id
                   WHERE ps.project_id = ANY(%s) AND (e.quote ILIKE %s OR u.statement ILIKE %s)
                   ORDER BY e.created_at DESC LIMIT 20""", (pids, like, like)).fetchall()]
            extra["finding"] = [{"id": str(r[0]), "statement": r[1], "project_id": str(r[2]),
                                 "status": r[3]} for r in conn.execute(
                """SELECT id,statement,project_id,status FROM research_findings
                   WHERE project_id = ANY(%s) AND statement ILIKE %s
                   ORDER BY updated_at DESC LIMIT 20""", (pids, like)).fetchall()]
            extra["conflict"] = [{"id": str(r[0]), "issue": r[1], "project_id": str(r[2]),
                                  "status": r[3]} for r in conn.execute(
                """SELECT id,issue,project_id,status FROM conflicts
                   WHERE project_id = ANY(%s) AND (issue ILIKE %s OR claim_a ILIKE %s OR claim_b ILIKE %s)
                   ORDER BY created_at DESC LIMIT 20""", (pids, like, like, like)).fetchall()]
            extra["report"] = [{"id": str(r[0]), "title": r[1], "project_id": str(r[2]),
                                "status": r[3], "version": r[4]} for r in conn.execute(
                """SELECT id,title,project_id,status,current_version FROM reports
                   WHERE project_id = ANY(%s) AND title ILIKE %s
                   ORDER BY updated_at DESC LIMIT 20""", (pids, like)).fetchall()]
            if kind:
                if kind != "chunk":
                    data["chunks"] = []
                if kind != "knowledge":
                    data["knowledge"] = []
                if kind != "source":
                    data["sources"] = []
                for key in extra:
                    if key != kind:
                        extra[key] = []
        def _hit_html(c):
            pid = _project_for_source(projects, c["source_id"])
            label = ui.esc(c["document_id"][:8])
            if pid:
                label = "<a href='/p/%s/doc/%s'>%s</a>" % (ui.esc(pid), ui.esc(c["document_id"]), label)
            return "<tr><td>%s</td><td>%s</td><td>%s</td><td class='serif'>%s</td></tr>" % (
                label, ui.esc(c["locator"]), ui.esc(c.get("obj_type") or ""),
                ui.esc((c.get("quote") or "")[:300]))
        rows = "".join(_hit_html(c) for c in chunks)
        body += "<div class='grid'><section class='panel col-7'><h2>Chunk hits / %d</h2><table><thead><tr><th>Locator</th><th>Type</th><th>Document</th><th>Text</th></tr></thead><tbody>%s</tbody></table></section>" % (
            len(chunks), rows or "<tr><td colspan='4'>No chunk hit.</td></tr>")
        krows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r.get("code")), ui.esc(r.get("kind")), ui.esc(r.get("review_state")), ui.esc(r.get("statement"))) for r in k.get("records", []))
        srows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r.get("title")), ui.esc(r.get("kind")), ui.esc(r.get("year"))) for r in data.get("sources", []))
        body += "<aside class='panel col-5'><h2>Knowledge hits / %d</h2><table><thead><tr><th>Code</th><th>Kind</th><th>Review</th><th>Statement</th></tr></thead><tbody>%s</tbody></table><h2>Source hits</h2><table><thead><tr><th>Title</th><th>Kind</th><th>Year</th></tr></thead><tbody>%s</tbody></table></aside></div>" % (
            len(k.get("records", [])), krows or "<tr><td colspan='4'>No knowledge hit.</td></tr>",
            srows or "<tr><td colspan='3'>No source hit.</td></tr>")
        body += "<div class='grid'><section class='panel col-6'><h2>Projects / Documents</h2><table><thead><tr><th>Type</th><th>Result</th><th>Project</th></tr></thead><tbody>%s</tbody></table></section>" % (
            "".join("<tr><td>project</td><td><a href='/p/%s'>%s</a><div class='meta'>%s</div></td><td class='meta'>%s</td></tr>" % (
                ui.esc(x["id"]), ui.esc(x["title"]), ui.esc(x["sub"][:120]), ui.esc(x["id"])) for x in extra["project"])
            + "".join("<tr><td>document</td><td><a href='/p/%s/doc/%s'>%s</a></td><td class='meta'>%s</td></tr>" % (
                ui.esc(x["project_id"]), ui.esc(x["id"]), ui.esc(x["title"]), ui.esc(x["project_id"])) for x in extra["document"])
            or "<tr><td colspan='3'>No project/document hit.</td></tr>")
        body += "</section><aside class='panel col-6'><h2>Evidence / Findings / Reports / Conflicts</h2><table><thead><tr><th>Type</th><th>Result</th><th>Project</th></tr></thead><tbody>%s</tbody></table></aside></div>" % (
            "".join("<tr><td>evidence</td><td><a href='/p/%s/review?status=all&evidence_id=%s'>%s</a><div class='meta'>%s</div></td><td class='meta'>%s</td></tr>" % (
                ui.esc(x["project_id"]), ui.esc(x["id"]), ui.esc(x["quote"][:140]), ui.esc(x["locator"] or ""), ui.esc(x["project_id"])) for x in extra["evidence"])
            + "".join("<tr><td>finding</td><td><a href='/findings/%s'>%s</a></td><td class='meta'>%s</td></tr>" % (
                ui.esc(x["id"]), ui.esc(x["statement"][:140]), ui.esc(x["project_id"])) for x in extra["finding"])
            + "".join("<tr><td>report</td><td><a href='/p/%s/reports/%s'>%s</a></td><td class='meta'>v%s · %s</td></tr>" % (
                ui.esc(x["project_id"]), ui.esc(x["id"]), ui.esc(x["title"]), ui.esc(x["version"]), ui.esc(x["status"])) for x in extra["report"])
            + "".join("<tr><td>conflict</td><td><a href='/conflicts/%s'>%s</a></td><td class='meta'>%s</td></tr>" % (
                ui.esc(x["id"]), ui.esc(x["issue"]), ui.esc(x["project_id"])) for x in extra["conflict"])
            or "<tr><td colspan='3'>No object hit.</td></tr>")
        body += "<p class='meta'>Engine: %s · fallback: %s · object hits: %s</p>" % (
            ui.esc(data.get("engine")), ui.esc(", ".join(data.get("fallback", [])) or "none"),
            ui.esc(len(extra["project"]) + len(extra["document"]) + len(extra["evidence"]) + len(extra["finding"]) + len(extra["conflict"]) + len(extra["report"])))
    else:
        body += "<div class='empty'>输入检索词。结果只来自已登记、已解析的本地材料。</div>"
    return page("Search", body, active="/search")


def monitoring_page(conn, projects):
    counts = {}
    for t in ("sources","documents","chunks","knowledge_units","knowledge_evidence","evidence_spans","evidence_reviews","model_calls","task_runs","extraction_candidates"):
        try: counts[t] = conn.execute("SELECT count(*) FROM " + t).fetchone()[0]
        except Exception: counts[t] = "n/a"
    mig = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    body = ui.page_head("System", "Monitoring", "本地运行、数据库、迁移和审计边界。")
    body += "<div class='grid'><section class='panel col-6'><h2>Database</h2><dl class='kv'>%s</dl></section><aside class='panel col-6'><h2>Boundary</h2><dl class='kv'><dt>Mode</dt><dd>local single workstation</dd><dt>Real AI</dt><dd>Gateway + BudgetGuard + AuditStore</dd><dt>Persistent DB writes</dt><dd>UI only through services; this page is read-only</dd><dt>Migrations</dt><dd>%s</dd></dl></aside></div>" % (
        "".join("<dt>%s</dt><dd>%s</dd>" % (ui.esc(k), ui.esc(v)) for k, v in counts.items()), mig)
    body += "<h2>Projects</h2><table><thead><tr><th>Project</th><th>Status</th><th>Sources</th><th>Evidence</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (ui.esc(p["name"]), ui.status_tag(p.get("status")), len(p.get("sources", [])), len(_evidence_rows(conn, p)) if _source_ids(p) else 0) for p in projects)
        or "<tr><td colspan='4'>No projects.</td></tr>")
    return page("Monitoring", body, active="/monitoring")


def project_knowledge(conn, p):
    sids = _source_ids(p)
    rows = conn.execute("""SELECT u.code,u.kind,u.statement,s.title,u.locator,u.review_state,u.evidence_status,
                                  (SELECT count(*) FROM knowledge_evidence e WHERE e.knowledge_unit_id=u.id)
                           FROM knowledge_units u JOIN sources s ON s.id=u.source_id
                           WHERE u.source_id=ANY(%s) AND u.deleted_at IS NULL ORDER BY u.code""", (sids,)).fetchall() if sids else []
    body = ui.page_head("Knowledge", "Knowledge cards", "当前项目的事实/概念/方法卡；审核状态与 Evidence 数量。")
    body += "<table><thead><tr><th>Code</th><th>Kind</th><th>Statement</th><th>Source / locator</th><th>Review</th><th>Evidence</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s<br><span class='meta'>%s</span></td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(r[0]), ui.esc(r[1]), ui.esc(r[2]), ui.esc(r[3]), ui.esc(r[4]),
            ui.status_tag(r[5]), ui.esc(r[7])) for r in rows) or "<tr><td colspan='6'>No knowledge cards.</td></tr>")
    return page("Knowledge", body, project=p, project_active="knowledge")


def project_tasks(conn, p):
    sids = _source_ids(p)
    rows = conn.execute("""SELECT id,task_type,status,attempts,created_at,error_class FROM task_runs
                           WHERE (input->>'project_id' = %s
                                  OR (task_type='parse' AND input->>'source_file_id' IN
                                      (SELECT id::text FROM source_files WHERE source_id = ANY(%s))))
                           ORDER BY created_at DESC LIMIT 100""", (p["project_id"], sids)).fetchall()
    body = ui.page_head("Task Center", "Project tasks", "当前本地任务记录；失败/需人工状态不被隐藏。")
    body += "<table><thead><tr><th>Task</th><th>Type</th><th>Status</th><th>Attempts</th><th>Created</th><th>Error</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='meta'>%s</td><td>%s</td></tr>" % (
            ui.esc(r[0]), ui.esc(r[1]), ui.status_tag(r[2]), ui.esc(r[3]), ui.esc(str(r[4])[:19]), ui.esc(r[5] or "")) for r in rows)
        or "<tr><td colspan='6'>No task records.</td></tr>")
    return page("Task Center", body, project=p, project_active="tasks")



def ai_synthesis_page(conn, p, *, result=None, error=None, selected_ids=None, title=""):
    """UI adapter for the existing ai_synthesis.synthesize workflow."""
    from .services.ai_synthesis import SynthesisError, build_input
    from .services.source_rights import get_rights
    selected_ids = list(selected_ids or [])
    try:
        data = build_input(conn, p["project_id"], selected_ids or None)
        input_error = None
    except Exception as exc:
        # A project with no confirmed findings / no bound source is a valid
        # empty state, not an internal 500.
        data = {"findings": [], "source_ids": []}
        input_error = str(exc)
    # Rights are shown, not changed. The service still re-checks them on submit.
    rights = []
    for sid in data.get("source_ids", []):
        r = get_rights(conn, sid)
        row = conn.execute("SELECT title FROM sources WHERE id=%s", (sid,)).fetchone()
        rights.append((sid, row[0] if row else sid, r))
    calls = conn.execute("""SELECT request_id,model,status,total_tokens,cost_estimated,
                                   price_version,started_at FROM model_calls
                            ORDER BY started_at DESC LIMIT 20""").fetchall()
    checked = set(selected_ids) if selected_ids else {f["finding_id"] for f in data["findings"]}
    options = "".join("<label class='check'><input type='checkbox' name='finding_ids' value='%s'%s> %s <span class='meta'>%s</span></label>" % (
        ui.esc(f["finding_id"]), " checked" if f["finding_id"] in checked else "",
        ui.esc(f["statement"][:180]), ui.esc(f["finding_type"])) for f in data["findings"])
    rows = "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(sid), ui.esc(title), ui.status_tag(r.get("rights_status")),
        ui.esc("external AI allowed" if r.get("external_ai_processing_allowed") else "external AI blocked"))
        for sid, title, r in rights)
    body = ui.page_head("AI Synthesis", "Research synthesis",
                        "只使用 confirmed Finding 中 accepted Evidence；真实调用经 Gateway、预算和 Rights Guard。")
    if error:
        body += "<div class='notice'><strong>AI Synthesis 失败</strong><p>%s</p></div>" % ui.esc(error)
    if result:
        body += "<div class='notice'><strong>已保存 AI 综合草稿</strong><p>request_id <span class='mono'>%s</span> · model %s · report <a href='/p/%s/reports/%s'>%s</a> · version %s</p></div>" % (
            ui.esc(result.get("request_id")), ui.esc(result.get("model")),
            p["project_id"], ui.esc(result.get("report_id")), ui.esc(result.get("report_id")),
            ui.esc(result.get("version")))
    body += "<div class='split'><section class='panel'><h2>输入依据</h2>"
    if input_error:
        body += ui.empty(input_error, "<p class='meta'>先确认 Finding 已 confirmed，且其 Evidence 已 accepted。</p>")
    else:
        body += "<p class='meta'>%d 个 Finding · %d 个独立 Source。只提交勾选的 Finding。</p>" % (
            len(data["findings"]), len(data["source_ids"]))
        body += "<table><thead><tr><th>Source</th><th>Title</th><th>Rights</th><th>External AI</th></tr></thead><tbody>%s</tbody></table>" % (
            rows or "<tr><td colspan='4'>No Source.</td></tr>")
    body += "</section><aside class='panel'><h2>执行配置</h2>"
    body += "<p class='meta'>Model: 以模型调用账本/Gateway 实际记录为准；本页不伪造 Token 或费用。</p>"
    body += "<p class='meta'>当前为同步调用：提交后等待 Gateway 返回，不创建假后台任务。</p>"
    body += "<p class='meta'>AI 输出只生成 draft Report Version，不会发布、不会改写 Evidence/Finding。</p>"
    body += "</aside></div>"
    body += "<section class='panel'><h2>新建 Synthesis</h2><form method='post' action='/p/%s/ai/synthesize'>" % p["project_id"]
    body += "<label>Report title<input name='title' value='%s' required maxlength='200'></label>" % ui.esc(title)
    body += "<div class='grid'><div class='col-8'><p class='meta'>选择输入 Findings</p>%s</div><div class='col-4'><label class='check'><input type='checkbox' name='confirm_paid' value='1'> 我确认会产生真实 API 费用</label><p class='meta'>未勾选不会调用 AI。</p></div></div>" % (
        options or "<p class='meta'>没有可选的 confirmed Finding。</p>")
    body += "<button>Run real synthesis</button><button class='alt' formaction='/p/%s/ai/enqueue' formmethod='post'>Queue for worker</button></form><p class='meta'>Queue only creates a durable queued task; the local worker claims it atomically. It does not call AI until claimed.</p></section>" % p["project_id"]
    body += "<section class='panel'><h2>最近 AI 调用</h2><table><thead><tr><th>Request</th><th>Model</th><th>Status</th><th>Tokens</th><th>USD</th><th>Price</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(c[0]), ui.esc(c[1]), ui.status_tag(c[2]), ui.esc(c[3]), ui.esc(c[4]), ui.esc(c[5])) for c in calls)
        or "<tr><td colspan='6'>No model calls.</td></tr>")
    return page("AI Synthesis", body, project=p, project_active="ai")

def project_ai(conn, p):
    calls = conn.execute("""SELECT request_id,model,status,total_tokens,cost_estimated,price_version,started_at
                            FROM model_calls ORDER BY started_at DESC LIMIT 50""").fetchall()
    body = ui.page_head("AI Gateway", "Project AI", "所有调用都经 Gateway；估算费用、价格版本和 unknown 状态可审计。")
    body += "<table><thead><tr><th>Request</th><th>Model</th><th>Status</th><th>Tokens</th><th>Est. USD</th><th>Price</th></tr></thead><tbody>%s</tbody></table>" % (
        "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(c[0]), ui.esc(c[1]), ui.status_tag(c[2]), ui.esc(c[3]), ui.esc(c[4]), ui.esc(c[5])) for c in calls)
        or "<tr><td colspan='6'>No model calls.</td></tr>")
    body += "<p class='meta'>No key value is displayed. Real calls require explicit provider authorization; mock tests never become billed calls.</p>"
    return page("AI Gateway", body, project=p, project_active="ai")


def project_findings(conn, p, q="", status=""):
    from .services.findings import list_findings
    rows = []
    try:
        rows = list_findings(conn, project_id=p["project_id"], limit=200)
    except Exception:
        rows = []
    counts = {k: sum(1 for f in rows if f["status"] == k)
              for k in ("pending_review", "confirmed", "rejected", "needs_evidence")}
    if status and status in counts:
        rows = [f for f in rows if f["status"] == status]
    if q:
        needle = q.lower()
        rows = [f for f in rows if needle in (f.get("statement") or "").lower()
                or needle in (f.get("reviewer") or "").lower()]
    evs = [e for e in _evidence_rows(conn, p)
           if e["decision"] == "accepted" and not e.get("superseded_by")]
    body = ui.page_head("Findings", "Project findings",
                        "Finding 是研究判断，不是 Evidence；确认必须由人工完成并通过 Q1–Q10 质量守卫。")
    body += "<div class='status-strip'>%s</div>" % "".join(
        "<div class='item'><div class='n'>%s</div><div class='l'>%s</div></div>" % (
            sum(1 for f in rows if f["status"] == s), s.replace("_", " "))
        for s in ("pending_review", "confirmed", "rejected", "needs_evidence"))
    body += "<div class='tabs'>%s</div>" % "".join(
        "<a href='?status=%s'%s>%s <span class='meta'>%s</span></a>" % (
            k, " aria-current='page'" if status == k else "", ui.esc(label), counts.get(k, 0))
        for k, label in (("", "全部"), ("pending_review", "待审"), ("confirmed", "已确认"),
                         ("rejected", "已拒绝"), ("needs_evidence", "需证据")))
    body += "<form class='toolbar' method='get'><input type='hidden' name='status' value='%s'><input name='q' value='%s' placeholder='搜索 Finding / reviewer'><button class='small'>筛选</button></form>" % (
        ui.esc(status), ui.esc(q))
    body += "<div class='grid'><section class='panel col-8'><h2>Findings</h2><table><thead><tr><th>Statement</th><th>Type</th><th>Status</th><th>Evidence</th><th>Reviewer</th></tr></thead><tbody>%s</tbody></table></section>" % (
        "".join("<tr><td><a href='/findings/%s'>%s</a><div class='meta mono'>%s</div></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            ui.esc(f["id"]), ui.esc(f["statement"][:160]), ui.esc(f["id"]),
            ui.esc(f["finding_type"]), ui.status_tag(f["status"]),
            ui.esc(f["supports_count"]), ui.esc(f["reviewer"] or "—")) for f in rows)
        or "<tr><td colspan='5'>No Findings. Create one from accepted Evidence.</td></tr>")
    body += "<aside class='panel col-4'><h2>New Finding</h2><form method='post' action='/findings'>"
    body += "<input type='hidden' name='research_id' value='%s'><input type='hidden' name='project_id' value='%s'>" % (
        ui.esc(p["project_id"]), ui.esc(p["project_id"]))
    body += "<label>Statement<textarea name='statement' rows='4' required></textarea></label>"
    body += "<label>Type<select name='finding_type'><option>evidence_lead</option><option>verified_fact</option><option>inference</option><option>research_hypothesis</option><option>unknown</option></select></label>"
    body += "<label>Accepted Evidence (optional)<select name='evidence_id'><option value=''>—</option>%s</select></label>" % (
        "".join("<option value='%s'>%s · %s</option>" % (
            ui.esc(e["evidence_id"]), ui.esc(e["code"]), ui.esc(e["quote"][:60])) for e in evs[:200]))
    body += "<button>Create pending Finding</button></form><p class='meta'>Created as pending_review. Confirmation happens on the Finding page and must pass Q1–Q10 (numbers, measures, years, geography, causality, model interpretation).</p></aside></div>"
    return page("Findings", body, project=p, project_active="findings")


def project_research(conn, p):
    body = ui.page_head("Research", "Project research", "项目级研究入口：资料、Evidence、冲突、报告通过现有项目工作区串联。")
    body += "<div class='module-grid'>%s</div>" % "".join(
        "<a class='module' href='%s'><div class='kicker'>%s</div><strong>%s</strong></a>" % (href, ui.esc(k), ui.esc(k)) for k, href in (
            ("Sources", "/p/%s/sources" % p["project_id"]), ("Documents", "/p/%s/documents" % p["project_id"]),
            ("Evidence", "/p/%s/review" % p["project_id"]), ("Analysis", "/p/%s/analysis" % p["project_id"]),
            ("Conflicts", "/p/%s/conflicts" % p["project_id"]), ("Reports", "/p/%s/reports" % p["project_id"]),
            ("Tasks", "/p/%s/tasks" % p["project_id"]), ("AI Gateway", "/p/%s/ai" % p["project_id"])))
    return page("Research", body, project=p, project_active="overview")



# ---------------------------------------------------------------------------
# FULL PRODUCT UI: global modules
# ---------------------------------------------------------------------------
RESEARCH_ROOT = os.environ.get("UNSHELTERED_RESEARCH_DIR", "data/research")
INBOX_ROOT = os.environ.get("UNSHELTERED_INBOX_DIR", "inbox")


def findings_db_page(conn, projects):
    from .services.findings import FindingError, list_findings, create_finding
    if conn.execute("SELECT to_regclass('public.research_findings')").fetchone()[0] is None:
        body = ui.page_head("Findings", "Findings", "独立 Findings 表尚未迁移到当前数据库。")
        body += "<div class='notice warn'><strong>Migration 028 not applied.</strong> This page is unavailable until an authorized migration run. Existing file-based research findings remain readable from Research.</div>"
        return page("Findings", body, active="/findings")
    findings = list_findings(conn, limit=200)
    evs = []
    for p in projects:
        try:
            evs.extend(_evidence_rows(conn, p))
        except Exception:
            pass
    ev_opts = "".join("<option value='%s'>%s · %s</option>" % (
        ui.esc(e["evidence_id"]), ui.esc(e["code"]), ui.esc(e["quote"][:50])) for e in evs[:200])
    rows = "".join("<tr><td><a href='/findings/%s'>%s</a><div class='meta'>%s</div></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(f["id"]), ui.esc(f["id"][:8]), ui.esc(f["research_id"]),
        ui.esc(f["finding_type"]), ui.esc(f["status"]), ui.esc(f["supports_count"]),
        ui.esc(f["reviewer"] or "—"), ui.esc(f["statement"][:160])) for f in findings)
    body = ui.page_head("Findings", "Findings", "独立的研究发现对象；确认需要 reviewer、human_note 和至少一条 supporting Evidence。")
    body += "<div class='grid'><section class='panel col-8'><h2>Research findings</h2><table><thead><tr><th>ID</th><th>Type</th><th>Status</th><th>Supports</th><th>Reviewer</th><th>Statement</th></tr></thead><tbody>%s</tbody></table></section>" % (
        rows or "<tr><td colspan='6'>No findings yet.</td></tr>")
    body += "<aside class='panel col-4'><h2>New finding</h2><form method='post' action='/findings'>" \
            "<label>Research ID<input name='research_id' placeholder='RES-...' required></label>" \
            "<label>Project<select name='project_id'><option value=''>—</option>%s</select></label>" \
            "<label>Type<select name='finding_type'><option>evidence_lead</option><option>verified_fact</option><option>inference</option><option>unknown</option><option>research_hypothesis</option></select></label>" \
            "<label>Statement<textarea name='statement' rows='4' required></textarea></label>" \
            "<label>Supporting Evidence<select name='evidence_id'><option value=''>— none —</option>%s</select></label>" \
            "<button>Create pending finding</button></form><p class='meta'>Created findings are pending_review. AI or UI cannot auto-confirm.</p></aside></div>" % (
                "".join("<option value='%s'>%s</option>" % (ui.esc(p["project_id"]), ui.esc(p["name"])) for p in projects),
                ev_opts)
    return page("Findings", body, active="/findings")


def finding_detail_page(conn, finding_id):
    from .services.findings import FindingError, finding_detail
    try:
        f = finding_detail(conn, finding_id)
    except Exception as exc:
        return page("Finding", "<h1>Finding not found</h1><div class='notice'>%s</div>" % ui.esc(exc), active="/findings"), 404
    evrows = "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        ui.esc(e["evidence_id"]), ui.esc(e["relation"]), ui.esc(e["source_title"]),
        ui.esc(e["locator"]), ui.esc(e["quote"][:180])) for e in f["evidences"])
    revisions = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td class='meta'>%s</td></tr>" % (
        ui.esc(r["status"]), ui.esc(r["reviewer"] or "—"), ui.esc(r["human_note"] or ""),
        ui.esc(str(r["created_at"]) or "")) for r in f["revisions"])
    body = ui.page_head("Finding", f["statement"][:100], "证据、来源、修订和审核状态。")
    body += "<div class='status-strip'><div class='item'><div class='n'>%s</div><div class='l'>type</div></div><div class='item'><div class='n'>%s</div><div class='l'>status</div></div><div class='item'><div class='n'>%s</div><div class='l'>evidence</div></div><div class='item'><div class='n'>%s</div><div class='l'>reviewer</div></div></div>" % (
        ui.esc(f["finding_type"]), ui.status_tag(f["status"]), len(f["evidences"]), ui.esc(f["reviewer"] or "—"))
    body += "<div class='grid'><section class='panel col-8'><h2>Statement</h2><p class='serif'>%s</p><h2>Evidence</h2><table><thead><tr><th>Evidence</th><th>Relation</th><th>Source</th><th>Locator</th><th>Quote</th></tr></thead><tbody>%s</tbody></table><h2>Revisions</h2><table><thead><tr><th>Status</th><th>Reviewer</th><th>Note</th><th>When</th></tr></thead><tbody>%s</tbody></table></section>" % (
        ui.esc(f["statement"]), evrows or "<tr><td colspan='5'>No evidence linked.</td></tr>",
        revisions or "<tr><td colspan='4'>No revisions.</td></tr>")
    try:
        from .services.claim_quality import evaluate_finding
        quality = evaluate_finding(conn, finding_id)
    except Exception:
        quality = {"issues": []}
    if quality.get("issues"):
        qrows = "".join("<li><strong>%s</strong> · %s · %s</li>" % (
            ui.esc(i["rule"]), ui.esc(i["severity"]), ui.esc(i["message"]))
            for i in quality["issues"])
        body += "<div class='notice %s'><strong>Q1–Q10 quality check</strong><ul>%s</ul></div>" % (
            "warn" if quality.get("blocked") else "", qrows)
    body += "<aside class='panel col-4'><h2>Actions</h2>"
    if f["status"] in ("pending_review", "needs_evidence"):
        body += "<form method='post' action='/findings/%s/confirm'><label>Reviewer<input name='reviewer' required></label><label>Human note<textarea name='human_note' rows='3'></textarea></label><button>Confirm finding</button></form>" % ui.esc(f["id"])
        body += "<form method='post' action='/findings/%s/reject'><label>Reviewer<input name='reviewer' required></label><label>Reason<input name='reason' required></label><button class='ghost'>Reject</button></form>" % ui.esc(f["id"])
    body += "<form method='post' action='/findings/%s/evidence'><label>Evidence ID<input name='evidence_id' required></label><label>Relation<select name='relation'><option>supports</option><option>refutes</option><option>context</option></select></label><button class='small'>Add evidence</button></form>" % ui.esc(f["id"])
    body += "<h2>Revise</h2><form method='post' action='/findings/%s/revise'><label>New statement<textarea name='statement' rows='4' required>%s</textarea></label><label>Reviewer<input name='reviewer' required></label><label>Reason<input name='reason' required></label><button class='alt'>Create revision</button></form><p class='meta'>Revision creates a new pending Finding; original evidence links are preserved and supersession is recorded.</p>" % (ui.esc(f["id"]), ui.esc(f["statement"]))
    body += "</aside></div>"
    return page("Finding", body, active="/findings")


class Handler(BaseHTTPRequestHandler):
    server_version = "UNSHELTERED/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

    def _send(self, body, status=200, ctype="text/html; charset=utf-8"):
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, value, status=200):
        self._send(json.dumps(value, ensure_ascii=False, indent=2), status,
                   "application/json; charset=utf-8")

    def _error(self, exc, status=400):
        detail = _safe_error(exc) if isinstance(exc, BaseException) else str(exc)
        self._send(page("Error", "<h1>Error</h1><div class='notice'><pre>%s</pre></div><p><a href='/'>Home</a></p>" % esc(detail)), status)

    def _parts(self):
        return [x for x in urlparse(self.path).path.split("/") if x]

    def _host_ok(self):
        host = (self.headers.get("Host") or "").lower()
        if ALLOWED_HOSTS and host not in ALLOWED_HOSTS:
            return False
        return True

    def _user(self):
        if not local_auth.enabled():
            return None
        raw = self.headers.get("Authorization", "")
        if not raw.startswith("Basic "):
            return None
        try:
            decoded = base64.b64decode(raw[6:]).decode("utf-8")
            username, password = decoded.split(":", 1)
        except Exception:
            return None
        return local_auth.authenticate(username, password)

    def _need_user(self):
        if not local_auth.enabled():
            return None
        user = self._user()
        if not user:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="UNSHELTERED"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return user

    def _admin_only(self, user):
        if user is None:
            return True
        return local_auth.is_admin(user["username"])

    def _reviewer(self, user):
        if user is None:
            return current_reviewer()["reviewer"]
        return "user:" + user["username"]

    def _projects(self, user):
        projects = proj.list_projects(PROJECTS_ROOT)
        if user is None:
            return projects
        return local_auth.readable_projects(user["username"], projects)

    def _csrf_ok(self, form):
        return fget(form, "csrf_token", "") == CSRF_TOKEN

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            host = urlparse(origin).netloc.lower()
        except ValueError:
            return False
        return (not ALLOWED_HOSTS) or host in ALLOWED_HOSTS

    def do_GET(self):
        if not self._host_ok():
            return self._error("非法 Host。只允许本机访问。", 421)
        user = self._need_user()
        if user is False:
            return
        parts = self._parts()
        if parts and parts[0] == "static":
            try:
                return self._static("/".join(parts[1:]))
            except Exception as exc:  # noqa: BLE001
                return self._error(exc, 404)
        if not parts:
            conn = conn_ctx()
            try:
                return self._send(home(conn, self._projects(user)))
            finally:
                conn.close()
        if parts == ["api", "health"]:
            return self._json({"status": "ok", "service": "unsheltered-web", "version": "1.0",
                               "projects_root": os.path.abspath(PROJECTS_ROOT)})
        if parts == ["api", "ready"]:
            try:
                conn = conn_ctx()
                try:
                    conn.execute("SELECT 1").fetchone()
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001
                return self._json({"status": "not_ready", "database": "unavailable",
                                   "error": type(exc).__name__}, 503)
            return self._json({"status": "ready", "database": "ok"})
        if parts == ["api", "projects"]:
            return self._json({"projects": self._projects(user)})
        if parts == ["api", "csrf"]:
            return self._json({"csrf_token": CSRF_TOKEN})
        if parts == ["projects"]:
            conn = conn_ctx()
            try:
                return self._send(home(conn, self._projects(user)))
            finally:
                conn.close()
        if parts == ["operations"]:
            conn = conn_ctx()
            try:
                return self._send(global_operations(conn, self._projects(user)))
            finally:
                conn.close()
        if parts == ["design"]:
            return self._send(design_page())
        if parts == ["settings"]:
            conn = conn_ctx()
            try:
                return self._send(settings_page(conn, self._projects(user)))
            finally:
                conn.close()
        admin_only = {"inbox", "sources", "documents", "reader", "search", "evidence",
                      "knowledge", "research", "findings", "conflicts", "reports",
                      "tasks", "ai", "settings", "monitoring"}
        if len(parts) == 1 and parts[0] in admin_only and not self._admin_only(user):
            return self._error("Forbidden", 403)
        if parts == ["operations"] and not self._admin_only(user):
            return self._error("Forbidden", 403)
        if parts == ["api", "diagnostics"] and not self._admin_only(user):
            return self._error("Forbidden", 403)
        global_pages = {
            "inbox": lambda c, ps: inbox_page(c, ps),
            "sources": lambda c, ps: global_sources(c, ps),
            "documents": lambda c, ps: global_documents(c, ps),
            "reader": lambda c, ps: global_reader(c, ps),
            "evidence": lambda c, ps: global_evidence(c, ps),
            "knowledge": lambda c, ps: global_knowledge(c, ps),
            "research": lambda c, ps: research_page(c, ps),
            "findings": lambda c, ps: findings_db_page(c, ps),
            "conflicts": lambda c, ps: conflicts_page(c, ps),
            "reports": lambda c, ps: reports_page_global(c, ps),
            "tasks": lambda c, ps: tasks_page(c),
            "ai": lambda c, ps: ai_gateway_page(c),
            "tools": lambda c, ps: tools_page(c),
            "monitoring": lambda c, ps: monitoring_page(c, ps),
            "search": lambda c, ps: search_page(c, ps, (parse_qs(urlparse(self.path).query).get("q") or [""])[0],
                                                  (parse_qs(urlparse(self.path).query).get("type") or [""])[0]),
        }
        if len(parts) == 1 and parts[0] in global_pages:
            conn = conn_ctx()
            try:
                return self._send(global_pages[parts[0]](conn, self._projects(user)))
            finally:
                conn.close()
        if len(parts) == 2 and parts[0] == "conflicts":
            conn = conn_ctx()
            try:
                from .services.conflicts import get_conflict
                c = get_conflict(conn, parts[1])
                if user is not None and not local_auth.can(user["username"], c["project_id"], "read"):
                    return self._error("Forbidden", 403)
                return self._send(conflict_detail_page(conn, parts[1]))
            finally:
                conn.close()
        if len(parts) == 2 and parts[0] == "tasks":
            if not self._admin_only(user):
                return self._error("Forbidden", 403)
            conn = conn_ctx()
            try:
                out = task_detail_page(conn, parts[1])
                if isinstance(out, tuple):
                    return self._send(out[0], out[1])
                return self._send(out)
            finally:
                conn.close()
        if len(parts) == 2 and parts[0] == "findings":
            conn = conn_ctx()
            try:
                from .services.findings import finding_detail
                f = finding_detail(conn, parts[1])
                if user is not None and not local_auth.can(user["username"], f["project_id"], "read"):
                    return self._error("Forbidden", 403)
                return self._send(finding_detail_page(conn, parts[1]))
            finally:
                conn.close()
        if parts == ["api", "diagnostics"]:
            from .services.diagnostics import health_report, human_report
            conn = conn_ctx()
            try:
                report = health_report(conn, root=os.path.join(os.path.dirname(__file__)))
            finally:
                conn.close()
            if (parse_qs(urlparse(self.path).query).get("format") or [""])[0] == "text":
                return self._send(human_report(report), 200, "text/plain; charset=utf-8")
            return self._json(report)
        if len(parts) >= 2 and parts[0] == "p":
            pid = parts[1]
            try:
                if user is not None and not local_auth.can(user["username"], pid, "read"):
                    return self._error("Forbidden", 403)
                p = proj.get_project(pid, PROJECTS_ROOT)
                q = parse_qs(urlparse(self.path).query)
                conn = conn_ctx()
                try:
                    if len(parts) == 2:
                        return self._send(dashboard(conn, p))
                    if parts[2] == "sources":
                        return self._send(sources_page(p))
                    if parts[2] in ("reader", "documents"):
                        return self._send(reader_index(conn, p))
                    if parts[2] == "knowledge":
                        return self._send(project_knowledge(conn, p))
                    if parts[2] == "tasks":
                        return self._send(project_tasks(conn, p))
                    if parts[2] == "ai":
                        if (q.get("ledger") or [""])[0] == "1":
                            return self._send(project_ai(conn, p))
                        return self._send(ai_synthesis_page(conn, p))
                    if parts[2] == "findings":
                        return self._send(project_findings(
                            conn, p, (q.get("q") or [""])[0], (q.get("status") or [""])[0]))
                    if parts[2] == "research":
                        return self._send(project_research(conn, p))
                    if parts[2] == "feeds":
                        return self._send(feeds_page(conn, p))
                    if parts[2] == "embeddings":
                        qv = (q.get("q") or [""])[0]
                        return self._send(embeddings_page(conn, p, qv))
                    if parts[2] == "retrieval":
                        qv = (q.get("q") or [""])[0]
                        return self._send(retrieval_page(conn, p, qv))
                    if parts[2] == "graph":
                        fmt = (q.get("format") or ["html"])[0]
                        if fmt in ("mermaid", "dot"):
                            from .services.argument_graph import build_graph, to_dot, to_mermaid
                            g = build_graph(p)
                            text = to_dot(g) if fmt == "dot" else to_mermaid(g)
                            ctype = "text/vnd.graphviz" if fmt == "dot" else "text/plain; charset=utf-8"
                            return self._send(text, 200, ctype)
                        return self._send(graph_page(conn, p))
                    if parts[2] == "review":
                        return self._send(review_page(
                            conn, p, (q.get("evidence_id") or [None])[0],
                            (q.get("status") or ["pending"])[0], (q.get("q") or [""])[0]))
                    if parts[2] == "evidence-integrity":
                        return self._send(evidence_integrity_page(conn, p))
                    if parts[2] in ("analysis", "conflicts"):
                        return self._send(analysis_page(conn, p))
                    if parts[2] == "candidates":
                        return self._send(candidates_page(conn, p))
                    if parts[2] == "rights":
                        return self._send(rights_page(conn, p))
                    if parts[2] == "operations":
                        return self._send(operations_page(conn, p))
                    if parts[2] == "reports" and len(parts) == 3:
                        return self._send(report_models_page(conn, p))
                    if parts[2] == "reports" and len(parts) == 4:
                        return self._send(report_model_detail(conn, p, parts[3]))
                    if parts[2] == "reports" and len(parts) == 6 and parts[4] == "version":
                        from .services.reports import get_report, get_version
                        v = get_version(conn, parts[5])
                        if v["report_id"] != parts[3]:
                            return self._error("Report version 不属于该 Report", 404)
                        try:
                            get_report(conn, parts[3], project_id=pid)
                        except Exception:
                            return self._error("Forbidden", 403)
                        return self._send(report_version_page(conn, p, parts[3], parts[5]))
                    if parts[2] == "reports" and len(parts) == 7 and parts[4] == "version" and parts[6] == "edit":
                        out = report_version_edit_page(conn, p, parts[3], parts[5])
                        if isinstance(out, tuple):
                            return self._send(out[0], out[1])
                        return self._send(out)
                    if parts[2] == "reports" and len(parts) == 7 and parts[4] == "version" and parts[6] == "export":
                        from .services.reports import get_report, get_version, render_version_markdown
                        v = get_version(conn, parts[5])
                        if v["report_id"] != parts[3]:
                            return self._error("Report version 不属于该 Report", 404)
                        get_report(conn, parts[3], project_id=pid)
                        return self._send(render_version_markdown(conn, parts[5]),
                                          ctype="text/markdown; charset=utf-8")
                    if parts[2] in ("report", "reports") and len(parts) == 3:
                        return self._send(reports_page(conn, p))
                    if parts[2] == "report" and len(parts) == 4 and parts[3] == "findings":
                        return self._send(reports_page(conn, p))
                    if parts[2] == "report" and len(parts) == 5 and parts[4] == "impact":
                        return self._send(report_impact_page(conn, p, int(parts[3])))
                    if parts[2] == "report" and len(parts) == 5 and parts[4] == "edit":
                        return self._send(report_edit_page(conn, p, int(parts[3])))
                    if parts[2] == "report" and len(parts) == 4:
                        if parts[3] == "compare":
                            return self._send(report_compare(conn, p,
                                                            int(q.get("a", ["1"])[0]),
                                                            int(q.get("b", ["2"])[0])))
                        return self._send(report_view(conn, p, int(parts[3])))
                    if parts[2] == "report" and len(parts) == 5 and parts[4] == "download":
                        r = proj.get_report(p["project_id"], int(parts[3]), PROJECTS_ROOT)
                        return self._send(r.get("markdown", ""), 200, "text/markdown; charset=utf-8")
                    if parts[2] == "doc" and len(parts) == 4:
                        return self._send(reader(conn, p, parts[3], (q.get("chunk") or [None])[0]))
                    if parts[2] == "file" and len(parts) == 4:
                        conn.close()
                        return self._source_file(pid, parts[3])
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001
                return self._error(exc)
        return self._error("Not found", 404)

    def do_POST(self):
        if not self._host_ok():
            return self._error("非法 Host。只允许本机访问。", 421)
        user = self._need_user()
        if user is False:
            return
        parts = self._parts()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._error("上传超过 40MB 限制", 413)
            if self.headers.get("Content-Type", "").startswith("multipart/form-data"):
                form = cgi.FieldStorage(fp=self.rfile, headers=self.headers,
                                        environ={"REQUEST_METHOD": "POST",
                                                 "CONTENT_TYPE": self.headers.get("Content-Type")})
            else:
                raw = self.rfile.read(length).decode("utf-8")
                form = MultiForm(parse_qs(raw, keep_blank_values=True))
            if not self._origin_ok():
                return self._error("非法 Origin。拒绝跨站请求。", 403)
            if not self._csrf_ok(form):
                return self._error("CSRF 校验失败。请刷新页面后重试。", 403)
            if len(parts) == 3 and parts[0] == "conflicts" and parts[2] in ("resolve", "reopen", "evidence"):
                from .services.conflicts import get_conflict
                conn = conn_ctx()
                try:
                    existing = get_conflict(conn, parts[1])
                    if user is not None and not local_auth.can(user["username"], existing["project_id"], "write"):
                        return self._error("Forbidden", 403)
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "conflicts" and parts[2] == "resolve":
                from .services.conflicts import resolve_conflict as resolve_db_conflict
                conn = conn_ctx()
                try:
                    resolve_db_conflict(conn, parts[1], status=fget(form, "status", "retained"),
                                        resolution=fget(form, "resolution", fget(form, "reason", "")),
                                        reviewer=fget(form, "reviewer", ""),
                                        reason=fget(form, "reason", ""), actor="web",
                                        project_id=fget(form, "project_id", ""))
                    return self._redirect("/conflicts/" + parts[1])
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "conflicts" and parts[2] == "reopen":
                from .services.conflicts import reopen_conflict
                conn = conn_ctx()
                try:
                    reopen_conflict(conn, parts[1], reason=fget(form, "reason", ""),
                                    reviewer=fget(form, "reviewer", ""), actor="web",
                                    project_id=fget(form, "project_id", ""))
                    return self._redirect("/conflicts/" + parts[1])
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "conflicts" and parts[2] == "evidence":
                from .services.conflicts import add_conflict_evidence
                conn = conn_ctx()
                try:
                    add_conflict_evidence(conn, parts[1], fget(form, "evidence_id", ""),
                                          side=fget(form, "side", "a"),
                                          finding_id=fget(form, "finding_id", "") or None,
                                          actor="web", project_id=fget(form, "project_id", ""))
                    return self._redirect("/conflicts/" + parts[1])
                finally:
                    conn.close()
            if parts == ["findings"]:
                from .services.findings import create_finding
                conn = conn_ctx()
                try:
                    target_project = fget(form, "project_id", "")
                    if user is not None and not local_auth.can(user["username"], target_project, "write"):
                        return self._error("Forbidden", 403)
                    f = create_finding(
                        conn, research_id=fget(form, "research_id", ""),
                        statement=fget(form, "statement", ""),
                        finding_type=fget(form, "finding_type", "evidence_lead"),
                        project_id=fget(form, "project_id", "") or None,
                        evidence_ids=[fget(form, "evidence_id", "")] if fget(form, "evidence_id", "") else [],
                        actor="web")
                    return self._redirect("/findings/" + f["id"])
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "findings" and parts[2] == "revise":
                from .services.findings import FindingError, revise_finding
                conn = conn_ctx()
                try:
                    finding_project = _finding_project(conn, parts[1])
                    if user is not None and not local_auth.can(user["username"],
                                                               finding_project, "write"):
                        return self._error("Forbidden", 403)
                    reviewer = (user["username"] if user is not None
                                else fget(form, "reviewer", ""))
                    f = revise_finding(conn, parts[1], statement=fget(form, "statement", ""),
                                       reviewer=reviewer, reason=fget(form, "reason", ""),
                                       actor="web", evidence_ids=None)
                    return self._redirect("/findings/" + f["id"])
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "findings" and parts[2] in ("confirm", "reject", "evidence"):
                from .services.findings import add_evidence, confirm_finding, set_status
                conn = conn_ctx()
                try:
                    fid = parts[1]
                    # 跨项目写入防线：确认/拒绝/挂证据都必须对 Finding 所属项目有 write 权限。
                    finding_project = _finding_project(conn, fid)
                    if user is not None and not local_auth.can(user["username"],
                                                               finding_project, "write"):
                        return self._error("Forbidden", 403)
                    if parts[2] == "confirm":
                        f = confirm_finding(conn, fid, reviewer=fget(form, "reviewer", ""),
                                            human_note=fget(form, "human_note", ""), actor="web")
                    elif parts[2] == "reject":
                        f = set_status(conn, fid, "rejected", reviewer=fget(form, "reviewer", ""),
                                       reason=fget(form, "reason", ""), actor="web")
                    else:
                        f = add_evidence(conn, fid, fget(form, "evidence_id", ""),
                                         relation=fget(form, "relation", "supports"), actor="web")
                    return self._redirect("/findings/" + f["id"])
                finally:
                    conn.close()
            if parts == ["tasks"]:
                if not self._admin_only(user):
                    return self._error("Forbidden", 403)
                from .services.parse import parse_document
                conn = conn_ctx()
                try:
                    parse_document(conn, fget(form, "source_file_id", ""),
                                   parser=fget(form, "parser", "pymupdf"), actor="web-task")
                    return self._redirect("/tasks")
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "tasks" and parts[2] == "cancel":
                if not self._admin_only(user):
                    return self._error("Forbidden", 403)
                conn = conn_ctx()
                try:
                    row = conn.execute("SELECT status FROM task_runs WHERE id=%s", (parts[1],)).fetchone()
                    if not row:
                        raise ValueError("task 不存在")
                    if row[0] != "queued":
                        return self._error("只有 queued 任务可以安全取消；running 任务不提供伪取消。", 400)
                    conn.execute("UPDATE task_runs SET status='canceled',finished_at=now() WHERE id=%s", (parts[1],))
                    return self._redirect("/tasks/%s" % parts[1])
                finally:
                    conn.close()
            if len(parts) == 3 and parts[0] == "tasks" and parts[2] == "retry":
                if not self._admin_only(user):
                    return self._error("Forbidden", 403)
                from .services.parse import parse_document
                conn = conn_ctx()
                try:
                    row = conn.execute("SELECT input FROM task_runs WHERE id=%s", (parts[1],)).fetchone()
                    if not row:
                        raise ValueError("task 不存在")
                    sfid = (row[0] or {}).get("source_file_id")
                    if not sfid:
                        raise ValueError("该任务没有可重试的 source_file_id")
                    parse_document(conn, sfid, parser=(row[0] or {}).get("parser") or "pymupdf",
                                   actor="web-task", new_run=True)
                    return self._redirect("/tasks")
                finally:
                    conn.close()
            if parts == ["inbox"]:
                pid = fget(form, "project_id", "")
                if user is not None and not local_auth.can(user["username"], pid, "write"):
                    return self._error("Forbidden", 403)
                p = proj.get_project(pid, PROJECTS_ROOT)
                conn = conn_ctx()
                try:
                    return self._upload(conn, p, form)
                finally:
                    conn.close()
            if parts == ["projects"]:
                if user is not None and user.get("role") != "admin":
                    return self._error("只有 admin 可以创建项目", 403)
                p = proj.create_project(name=fget(form, "name", ""), research_question=fget(form, "research_question", ""),
                                        goals=fget(form, "goals", ""), scope=fget(form, "scope", ""),
                                        method=fget(form, "method", ""), root=PROJECTS_ROOT, actor="web")
                return self._redirect("/p/" + p["project_id"])
            if len(parts) >= 3 and parts[0] == "p":
                pid = parts[1]
                if user is not None and not local_auth.can(user["username"], pid, "write"):
                    return self._error("Forbidden", 403)
                p = proj.get_project(pid, PROJECTS_ROOT)
                conn = conn_ctx()
                try:
                    if parts[2] == "feeds":
                        from .services.feeds import add_feed
                        add_feed(FEEDS_ROOT, fget(form, "url", ""), project_id=pid,
                                 title=fget(form, "title", ""))
                        return self._redirect("/p/%s/feeds" % pid)
                    if len(parts) == 4 and parts[2] == "feeds" and parts[3] == "poll":
                        from .services.feeds import poll_all
                        poll_all(FEEDS_ROOT, INBOX_DIR, project_id=pid)
                        return self._redirect("/p/%s/feeds" % pid)
                    if len(parts) == 5 and parts[2] == "retrieval" and parts[4] in ("accept", "reject"):
                        from .services.retrieval_candidates import set_candidate_status
                        if parts[4] == "reject":
                            set_candidate_status(conn, pid, parts[3], "rejected")
                        else:
                            from .services.evidence_store import promote_candidate
                            # promotion 与 candidate 状态必须同一事务：否则状态更新失败会留下
                            # 已提升的 Evidence（跨项目或重复操作时的数据污染）。
                            with conn.transaction():
                                promote_candidate(conn, parts[3],
                                                  unit_code=fget(form, "unit_code", ""),
                                                  reviewer=self._reviewer(user),
                                                  reason=fget(form, "reason", ""),
                                                  project_id=pid)
                                set_candidate_status(conn, pid, parts[3], "accepted")
                            proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/retrieval" % pid)
                    if parts[2] == "retrieval":
                        from .services.retrieval_candidates import create_retrieval_candidate
                        hit = {"chunk_id": fget(form, "chunk_id", ""),
                               "source_id": fget(form, "source_id", ""),
                               "document_id": fget(form, "document_id", ""),
                               "source_title": fget(form, "source_title", ""),
                               "locator": fget(form, "locator", ""),
                               "distance": float(fget(form, "score", "0") or 0)}
                        create_retrieval_candidate(conn, project_id=pid,
                                                   query=fget(form, "q", ""),
                                                   hit=hit, rank=int(fget(form, "rank", "1") or 1),
                                                   method="hybrid", actor="web")
                        return self._redirect("/p/%s/retrieval?q=%s" % (pid, __import__("urllib.parse").parse.quote(fget(form, "q", ""))))
                    if len(parts) == 4 and parts[2] == "embeddings" and parts[3] == "sync":
                        from .services.embeddings import sync_project_embeddings
                        try:
                            limit = int(fget(form, "limit", "100") or 100)
                        except ValueError:
                            limit = 100
                        limit = max(1, min(limit, 1000))
                        sync_project_embeddings(conn, pid, limit=limit)
                        return self._redirect("/p/%s/embeddings" % pid)
                    if parts[2] == "ocr":
                        from .services.ocr import persist_ocr_document
                        sfid = fget(form, "source_file_id", "")
                        sf = conn.execute("SELECT source_id FROM source_files WHERE id=%s",
                                          (sfid,)).fetchone()
                        if not sf:
                            raise ValueError("source file 不存在")
                        from .services.project_sources import ProjectBindingError, assert_source
                        try:
                            assert_source(conn, pid, str(sf[0]))
                        except ProjectBindingError:
                            raise ValueError("source file 不属于当前研究项目") from None
                        out = persist_ocr_document(conn, sfid, actor="web")
                        src = conn.execute("SELECT source_id FROM source_files WHERE id=%s", (sfid,)).fetchone()
                        if src:
                            proj.set_document(pid, str(src[0]), out["document_id"],
                                              parse_status="parsed", actor="web", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/reader" % pid)
                    if parts[2] == "arguments":
                        from .services.research_report import add_argument
                        add_argument(pid, claim=fget(form, "claim", ""),
                                     finding_ids=[x.strip() for x in fget(form, "finding_ids", "").split(",") if x.strip()],
                                     evidence_ids=[x.strip() for x in fget(form, "evidence_ids", "").split(",") if x.strip()],
                                     relation=fget(form, "relation", "supports"),
                                     parent_id=fget(form, "parent_id", "") or None,
                                     uncertainty=fget(form, "uncertainty", ""),
                                     root=PROJECTS_ROOT, actor="web", conn=conn)
                        return self._redirect("/p/%s/report" % pid)
                    if parts[2] == "sources":
                        return self._upload(conn, p, form)
                    if len(parts) == 3 and parts[2] == "bind-sources":
                        from .services.project_sources import backfill_preview, backfill_project
                        if fget(form, "dry_run", "") == "1":
                            result = backfill_preview(conn, p)
                        else:
                            result = backfill_preview(conn, p)
                            n = backfill_project(conn, p, actor="web")
                            result["bound_now"] = n
                            result["dry_run"] = False
                        body = ui.page_head("A1 backfill", "Project-Source binding",
                                            "只绑定项目 JSON 中已登记的 source_id；不创建 Source，不修改原始资料。")
                        body += "<div class='notice'><strong>%s</strong> · total=%s already_bound=%s would_bind=%s</div>" % (
                            "DRY RUN" if result["dry_run"] else "APPLIED", result["total"],
                            result["already_bound"], result["would_bind"])
                        body += "<table><thead><tr><th>Source</th><th>Title</th><th>State</th></tr></thead><tbody>%s</tbody></table>" % (
                            "".join("<tr><td class='mono'>%s</td><td>%s</td><td>%s</td></tr>" % (
                                ui.esc(x["source_id"]), ui.esc(x["title"] or ""),
                                "bound" if x["already_bound"] else "will bind") for x in result["items"])
                            or "<tr><td colspan='3'>No source in project metadata.</td></tr>")
                        body += "<p><a href='/p/%s/sources'>← Sources</a></p>" % p["project_id"]
                        return self._send(page("A1 backfill", body, project=p, project_active="sources"))
                    if parts[2] == "edit":
                        proj.update_project(pid, name=fget(form, "name", p.get("name")),
                                            research_question=fget(form, "research_question", p.get("research_question")),
                                            goals=fget(form, "goals", p.get("goals", "")),
                                            scope=fget(form, "scope", p.get("scope", "")),
                                            method=fget(form, "method", p.get("method", "")),
                                            actor="web", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s" % pid)
                    if parts[2] == "archive":
                        proj.archive_project(pid, actor="web", reason=fget(form, "reason", ""),
                                             root=PROJECTS_ROOT)
                        return self._redirect("/projects")
                    if parts[2] == "restore":
                        proj.restore_project(pid, actor="web", reason=fget(form, "reason", ""),
                                             root=PROJECTS_ROOT)
                        return self._redirect("/p/%s" % pid)
                    if parts[2] == "reparse":
                        from .services.parse import parse_document
                        doc_id = fget(form, "document_id", "")
                        sfid = fget(form, "source_file_id", "")
                        row = conn.execute("""SELECT d.source_id FROM documents d
                                              WHERE d.id=%s AND d.source_file_id=%s""",
                                           (doc_id, sfid)).fetchone()
                        if not row:
                            return self._error("Document/Source 不属于该项目或不存在", 404)
                        try:
                            from .services.project_sources import assert_source
                            assert_source(conn, pid, str(row[0]))
                        except Exception:
                            return self._error("Document 不属于该项目", 403)
                        out = parse_document(conn, sfid, parser=fget(form, "parser", "pymupdf"),
                                             actor="web-reparse", new_run=True)
                        return self._redirect("/p/%s/doc/%s" % (pid, out["document_id"]))
                    if parts[2] == "evidence-integrity":
                        from .services.evidence_integrity import repair_spans
                        dry = fget(form, "action", "dry") != "repair"
                        out = repair_spans(conn, pid, dry_run=dry, actor="web")
                        return self._redirect("/p/%s/evidence-integrity" % pid)
                    if parts[2] == "manual":
                        return self._manual(conn, p, form)
                    if parts[2] == "ai" and len(parts) == 4 and parts[3] == "enqueue":
                        title = fget(form, "title", "").strip()
                        fids = form.getlist("finding_ids") if isinstance(form, MultiForm) else []
                        if fget(form, "confirm_paid", "") != "1":
                            return self._send(ai_synthesis_page(conn, p, error="必须确认真实 API 费用；未入队。", selected_ids=fids, title=title))
                        if not title:
                            return self._send(ai_synthesis_page(conn, p, error="Report title 不能为空。", selected_ids=fids))
                        import hashlib as _hashlib
                        key = "ai-synth-" + _hashlib.sha256(
                            (pid + "|" + title + "|" + ",".join(sorted(fids))).encode("utf-8")).hexdigest()[:40]
                        prior = conn.execute("SELECT id,status FROM task_runs WHERE idempotency_key=%s", (key,)).fetchone()
                        if prior:
                            return self._redirect("/tasks/%s" % prior[0])
                        task_id = conn.execute(
                            """INSERT INTO task_runs (task_type,status,idempotency_key,input,created_by)
                               VALUES ('produce','queued',%s,%s::jsonb,%s) RETURNING id""",
                            (key, json.dumps({"project_id": pid, "title": title,
                                              "finding_ids": fids}, ensure_ascii=False),
                             self._reviewer(user))).fetchone()[0]
                        return self._redirect("/tasks/%s" % task_id)
                    if parts[2] == "ai" and len(parts) == 4 and parts[3] == "synthesize":
                        from .services.ai_synthesis import SynthesisError, synthesize
                        title = fget(form, "title", "").strip()
                        fids = form.getlist("finding_ids") if isinstance(form, MultiForm) else []
                        if fget(form, "confirm_paid", "") != "1":
                            return self._send(ai_synthesis_page(
                                conn, p, error="必须明确确认会产生真实 API 费用；未发起调用。",
                                selected_ids=fids, title=title))
                        if not title:
                            return self._send(ai_synthesis_page(
                                conn, p, error="Report title 不能为空。", selected_ids=fids))
                        # Server-side idempotency: a stable key prevents a
                        # double-click/network retry from paying twice. It is
                        # scoped by project, title and selected findings.
                        import hashlib as _hashlib
                        key = "ai-synth-" + _hashlib.sha256(
                            (pid + "|" + title + "|" + ",".join(sorted(fids))).encode("utf-8")
                        ).hexdigest()[:40]
                        prior = conn.execute(
                            """SELECT id,status,output,error_message_redacted,started_at
                               FROM task_runs WHERE idempotency_key=%s""", (key,)).fetchone()
                        if prior:
                            task_id, status, output, err, started = prior
                            if output and isinstance(output, dict) and output.get("report_id"):
                                result = dict(output)
                                result["idempotent"] = True
                                return self._send(ai_synthesis_page(conn, p, result=result,
                                                                    selected_ids=fids, title=title))
                            if status == "running":
                                return self._send(ai_synthesis_page(
                                    conn, p, error="同一 Synthesis 已在运行（task %s）；未重复调用。" % task_id,
                                    selected_ids=fids, title=title))
                            return self._send(ai_synthesis_page(
                                conn, p, error="同一 Synthesis 已执行且未产生可复用结果（%s）；请修改输入或标题后重试。" % (err or status),
                                selected_ids=fids, title=title))
                        try:
                            task_id = conn.execute(
                                """INSERT INTO task_runs (task_type,status,idempotency_key,input,created_by,
                                                          started_at,heartbeat_at)
                                   VALUES ('produce','running',%s,%s::jsonb,%s,now(),now())
                                   RETURNING id""",
                                (key, json.dumps({"project_id": pid, "title": title,
                                                  "finding_ids": fids}, ensure_ascii=False),
                                 self._reviewer(user))).fetchone()[0]
                            result = synthesize(conn, project_id=pid, title=title,
                                                finding_ids=fids or None,
                                                actor=self._reviewer(user))
                            conn.execute("""UPDATE task_runs SET status='succeeded',output=%s::jsonb,
                                            finished_at=now(),heartbeat_at=now() WHERE id=%s""",
                                         (json.dumps(result, ensure_ascii=False, default=str), task_id))
                        except Exception as exc:
                            # Record failure; do not auto-retry a paid call.
                            try:
                                conn.execute("""UPDATE task_runs SET status='failed',error_class=%s,
                                                error_message_redacted=%s,finished_at=now(),
                                                heartbeat_at=now() WHERE idempotency_key=%s""",
                                             (type(exc).__name__, str(exc)[:500], key))
                            except Exception:
                                pass
                            return self._send(ai_synthesis_page(
                                conn, p, error=str(exc), selected_ids=fids, title=title))
                        proj.update_status(pid, "reporting", root=PROJECTS_ROOT)
                        return self._send(ai_synthesis_page(conn, p, result=result,
                                                            selected_ids=fids, title=title))
                    if parts[2] == "rights":
                        from .services.source_rights import set_rights
                        sid = fget(form, "source_id", "")
                        if sid not in {x["source_id"] for x in p.get("sources", [])}:
                            return self._error("Source 不属于当前项目", 403)
                        set_rights(conn, sid,
                                   rights_status=fget(form, "rights_status", "unknown"),
                                   external_ai_processing_allowed=fget(form, "external_ai_processing_allowed", "") == "1",
                                   external_publish_allowed=fget(form, "external_publish_allowed", "") == "1",
                                   basis=fget(form, "basis", ""),
                                   notes=fget(form, "notes", ""),
                                   retrieved_at=date.today().isoformat(),
                                   actor=self._reviewer(user))
                        return self._redirect("/p/%s/rights" % pid)
                    if parts[2] == "review":
                        _assert_evidence_project(conn, p, fget(form, "evidence_id"))
                        current = latest_review(conn, fget(form, "evidence_id"))
                        if current and current.get("decision") == fget(form, "decision") and current.get("reason") == fget(form, "reason"):
                            return self._redirect("/p/%s/review" % pid)
                        record_review(conn, fget(form, "evidence_id"), fget(form, "decision"),
                                      self._reviewer(user), fget(form, "reason", ""))
                        proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/review" % pid)
                    if parts[2] == "revise":
                        _assert_evidence_project(conn, p, fget(form, "evidence_id"))
                        revised = revise_evidence(conn, fget(form, "evidence_id"), quote=fget(form, "quote", ""),
                                                   reviewer=self._reviewer(user),
                                                   reason=fget(form, "reason", ""))
                        old_meta = dict(p.get("evidence_meta", {}).get(fget(form, "evidence_id"), {}))
                        if old_meta:
                            proj.add_evidence_meta(pid, revised["evidence_id"], root=PROJECTS_ROOT, **old_meta)
                        proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/review" % pid)
                    if parts[2] == "conflicts":
                        from .services.conflicts import create_conflict
                        evidence = []
                        for side, key in (("a", "evidence_a_id"), ("b", "evidence_b_id")):
                            eid = fget(form, key, "")
                            if eid:
                                evidence.append({"evidence_id": eid, "side": side})
                        create_conflict(conn, project_id=pid, issue=fget(form, "issue", ""),
                                        claim_a=fget(form, "claim_a", ""),
                                        claim_b=fget(form, "claim_b", ""),
                                        conflict_type=fget(form, "type", "definition"),
                                        status=fget(form, "status", "unresolved"),
                                        resolution_reason=fget(form, "note", ""),
                                        actor="web", evidence=evidence)
                        proj.update_status(pid, "cross_checking", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/analysis" % pid)
                    if len(parts) == 7 and parts[2] == "reports" and parts[4] == "version" and parts[6] == "edit":
                        from .services.reports import ReportError, create_version, get_report, get_version
                        try:
                            v = get_version(conn, parts[5])
                            if v["report_id"] != parts[3]:
                                raise ReportError("Report version 不属于该 Report")
                            get_report(conn, parts[3], project_id=p["project_id"])
                            sections = []
                            for sec in v["sections"]:
                                title = fget(form, "section_" + sec["id"], sec["title"]).strip()
                                paragraphs = []
                                for par in sec["paragraphs"]:
                                    body_text = fget(form, "body_" + par["id"], par["body"])
                                    if not body_text.strip():
                                        raise ReportError("段落不能为空")
                                    paragraphs.append({"body": body_text,
                                                       "finding_id": par.get("finding_id"),
                                                       "evidence_id": par.get("evidence_id"),
                                                       "relation": par.get("relation"),
                                                       "locator": par.get("locator")})
                                sections.append({"title": title, "paragraphs": paragraphs})
                            new = create_version(conn, parts[3], sections=sections,
                                                 actor=self._reviewer(user),
                                                 change_summary=fget(form, "change_summary", "") or ("Edit from v%s" % v["version"]),
                                                 parent_version_id=parts[5], status="draft")
                        except ReportError as exc:
                            out = report_version_edit_page(conn, p, parts[3], parts[5], error=str(exc))
                            if isinstance(out, tuple):
                                return self._send(out[0], out[1])
                            return self._send(out)
                        return self._redirect("/p/%s/reports/%s/version/%s" % (pid, parts[3], new["id"]))
                    if len(parts) == 3 and parts[2] == "reports":
                        from .services.reports import create_report
                        r = create_report(conn, project_id=pid, title=fget(form, "title", ""),
                                          report_type=fget(form, "report_type", "research"),
                                          actor="web")
                        return self._redirect("/p/%s/reports/%s" % (pid, r["id"]))
                    if len(parts) == 4 and parts[2] == "reports" and parts[3] == "import-legacy":
                        from .services.reports import import_legacy_project
                        dry = fget(form, "dry_run", "") == "1"
                        result = import_legacy_project(conn, p, actor="web", dry_run=dry)
                        body = ui.page_head("Report import", "Legacy → formal report",
                                            "把项目 JSON 历史报告导入统一 Report 模型；原 JSON 不改动。")
                        body += "<div class='notice'><strong>%s</strong> · created=%s skipped=%s failures=%s</div>" % (
                            "DRY RUN" if dry else "IMPORTED", result["created"],
                            result["skipped"], len(result["failures"]))
                        body += "<pre>%s</pre><p><a href='/p/%s/reports'>← Formal reports</a></p>" % (
                            ui.esc(json.dumps(result, ensure_ascii=False, indent=2)), p["project_id"])
                        return self._send(page("Report import", body, project=p, project_active="reports"))
                    if len(parts) == 4 and parts[2] == "reports" and parts[3] == "generate":
                        from .services.reports import create_report, generate_from_findings
                        r = create_report(conn, project_id=pid,
                                          title=fget(form, "title", "") or (p["name"] + " 研究报告"),
                                          report_type="research", actor="web")
                        ids = form.getlist("finding_id") if hasattr(form, "getlist") else []
                        ids = [x for x in ids if x]
                        try:
                            vid, _ = _generate_report_idempotent(
                                conn, project_id=pid, report_id=r["id"],
                                title=fget(form, "title", "") or r["title"],
                                finding_ids=ids, project=p, actor="web",
                                change_summary="generated from confirmed findings")
                        except ValueError as exc:
                            return self._error(str(exc), 409)
                        return self._redirect("/p/%s/reports/%s/version/%s" % (pid, r["id"], vid))
                    if len(parts) == 5 and parts[2] == "reports" and parts[4] == "generate":
                        from .services.reports import get_report
                        try:
                            get_report(conn, parts[3], project_id=pid)
                        except Exception:
                            return self._error("Forbidden", 403)
                        ids = form.getlist("finding_id") if hasattr(form, "getlist") else []
                        ids = [x for x in ids if x]
                        try:
                            vid, idem = _generate_report_idempotent(
                                conn, project_id=pid, report_id=parts[3], title=p["name"],
                                finding_ids=ids, project=p, actor="web",
                                change_summary=fget(form, "change_summary", "") or "generated from confirmed findings")
                        except ValueError as exc:
                            return self._error(str(exc), 409)
                        return self._redirect("/p/%s/reports/%s/version/%s" % (pid, parts[3], vid))
                    if len(parts) == 4 and parts[2] == "reports" and parts[3] != "versions":
                        return self._redirect("/p/%s/reports/%s" % (pid, parts[3]))
                    if len(parts) == 5 and parts[2] == "reports" and parts[4] == "versions":
                        from .services.reports import create_version, get_report
                        try:
                            get_report(conn, parts[3], project_id=pid)
                        except Exception:
                            return self._error("Forbidden", 403)
                        body = fget(form, "body", "")
                        sections = [{"title": fget(form, "section_title", "Section"),
                                     "paragraphs": [{"body": body,
                                                     "finding_id": fget(form, "finding_id", "") or None,
                                                     "evidence_id": fget(form, "evidence_id", "") or None,
                                                     "relation": fget(form, "relation", "claim") or None}]}]
                        create_version(conn, parts[3], sections=sections, actor="web",
                                       change_summary=fget(form, "change_summary", ""))
                        return self._redirect("/p/%s/reports/%s" % (pid, parts[3]))
                    if len(parts) == 6 and parts[2] == "reports" and parts[4] == "restore":
                        from .services.reports import get_report, get_version, restore_version
                        try:
                            get_report(conn, parts[3], project_id=pid)
                        except Exception:
                            return self._error("Forbidden", 403)
                        old_v = get_version(conn, parts[5])
                        if old_v["report_id"] != parts[3]:
                            raise ValueError("Report version 不属于该 Report")
                        restore_version(conn, parts[5], actor="web")
                        return self._redirect("/p/%s/reports/%s" % (pid, parts[3]))
                    if len(parts) == 5 and parts[2] == "report" and parts[4] == "edit":
                        from .services.research_report import edit_report_markdown
                        edit_report_markdown(pid, int(parts[3]), markdown=fget(form, "markdown", ""),
                                             actor="web", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/report" % pid)
                    if len(parts) == 4 and parts[2] == "report" and parts[3] == "findings":
                        from .services.research_report import build_findings_report
                        ids = form.getlist("finding_id") if hasattr(form, "getlist") else [fget(form, "finding_id")]
                        ids = [x for x in ids if x]
                        result = build_findings_report(conn, pid, research_id=pid,
                                                       title=fget(form, "title", p["name"]),
                                                       finding_ids=ids, actor="web", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/report/%s" % (pid, result["version"]))
                    if parts[2] == "report":
                        md, structured = compose_report(conn, p)
                        proj.save_report(pid, markdown=md, structured=structured, root=PROJECTS_ROOT)
                        after = _summarize(conn, proj.get_project(pid, PROJECTS_ROOT))
                        if after["pending"] + after.get("needs_revision", 0):
                            proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/report" % pid)
                    if parts[2] == "extract":
                        return self._extract(conn, p, form)
                    if len(parts) == 4 and parts[2] == "candidate" and parts[3] == "promote":
                        _assert_candidate_project(conn, p, fget(form, "candidate_key"))
                        with conn.transaction():
                            promote_candidate(conn, fget(form, "candidate_key"),
                                              unit_code=fget(form, "unit_code"),
                                              reviewer=self._reviewer(user),
                                              reason=fget(form, "reason", ""),
                                              project_id=pid)
                        proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/review" % pid)
                finally:
                    conn.close()
        except Exception as exc:  # noqa: BLE001
            return self._error(exc)
        return self._error("Not found", 404)

    def _static(self, rel):
        root = os.path.realpath(STATIC_ROOT)
        path = os.path.realpath(os.path.join(root, rel))
        if not (path == root or path.startswith(root + os.sep)) or not os.path.isfile(path):
            raise ValueError("static file 不存在")
        ext = path.rsplit(".", 1)[-1] if "." in os.path.basename(path) else ""
        ctype = {"js": "application/javascript; charset=utf-8",
                 "mjs": "application/javascript; charset=utf-8",
                 "css": "text/css; charset=utf-8",
                 "map": "application/json", "txt": "text/plain; charset=utf-8",
                 "LICENSE": "text/plain; charset=utf-8"}.get(
                     ext, "text/plain; charset=utf-8" if os.path.basename(path) == "LICENSE"
                     else "application/octet-stream")
        with open(path, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def _source_file(self, pid, source_file_id):
        p = proj.get_project(pid, PROJECTS_ROOT)
        conn = conn_ctx()
        try:
            row = conn.execute("""SELECT f.storage_path,f.mime,f.size_bytes
                                  FROM source_files f JOIN sources s ON s.id=f.source_id
                                  WHERE f.id=%s""", (source_file_id,)).fetchone()
            if not row:
                raise ValueError("source file 不存在")
            source_id = conn.execute(
                "SELECT source_id FROM source_files WHERE id=%s", (source_file_id,)).fetchone()[0]
            bound = conn.execute(
                "SELECT 1 FROM project_sources WHERE project_id=%s AND source_id=%s",
                (pid, source_id)).fetchone()
            legacy = any(str(s.get("source_id")) == str(source_id) for s in p.get("sources", []))
            if not bound and not legacy:
                raise ValueError("source file 不属于本项目")
            path = os.path.realpath(row[0])
            allowed = [os.path.realpath(STORAGE_ROOT), os.path.realpath("managed_storage")]
            if not any(path == root or path.startswith(root + os.sep) for root in allowed):
                raise ValueError("文件路径不在受控存储目录")
            if not os.path.isfile(path):
                raise ValueError("原始文件不存在")
            ctype = row[1] or "application/octet-stream"
            with open(path, "rb") as fh:
                data = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", "inline; filename=%s" % os.path.basename(path))
            self.end_headers()
            self.wfile.write(data)
        finally:
            conn.close()

    def _redirect(self, path):
        self.send_response(303)
        self.send_header("Location", path)
        self.end_headers()

    def _upload(self, conn, p, form):
        file_item = form["file"] if "file" in form else None
        if file_item is None or not getattr(file_item, "filename", ""):
            raise ValueError("请选择文件")
        title = fget(form, "title", "").strip() or os.path.basename(file_item.filename)
        kind = fget(form, "kind", "report")
        language = fget(form, "language", "zh")
        page_count = int(fget(form, "page_count")) if fget(form, "page_count") else None
        year_raw = (fget(form, "year", "") or "").strip()
        try:
            year = int(year_raw) if year_raw else None
        except ValueError:
            raise ValueError("Year 必须是整数")
        tmpdir = os.path.join(proj._path(PROJECTS_ROOT, p["project_id"]), "uploads")
        os.makedirs(tmpdir, exist_ok=True)
        suffix = os.path.splitext(file_item.filename)[1] or ".bin"
        path = os.path.join(tmpdir, uuid.uuid4().hex + suffix)
        with open(path, "wb") as fh:
            shutil.copyfileobj(file_item.file, fh)
        spec = SourceSpec(kind=kind, title=title, language=language, page_count=page_count,
                          year=year, access="internal")
        try:
            result = ingest(conn, STORAGE_ROOT, path, spec, actor="web")
            from .services.project_sources import bind_source
            bind_source(conn, p["project_id"], result["source_id"], actor="web")
            proj.add_source(p["project_id"], source_id=result["source_id"],
                            source_file_id=result["source_file_id"], title=title, kind=kind,
                            root=PROJECTS_ROOT)
            if fget(form, "parse", "1") == "1":
                try:
                    parsed = parse_document(conn, result["source_file_id"], actor="web")
                    proj.set_document(p["project_id"], result["source_id"],
                                      parsed["document_id"], parse_status="parsed", root=PROJECTS_ROOT)
                except Exception as exc:  # noqa: BLE001
                    proj.set_document(p["project_id"], result["source_id"], None,
                                      parse_status="failed:%s" % str(exc)[:120], root=PROJECTS_ROOT)
                    p = proj.get_project(p["project_id"], PROJECTS_ROOT)
                    return self._send(page("Parse failed", "<h1>Parse failed</h1><div class='notice'><pre>%s</pre></div><p><a href='/p/%s'>Project</a></p>" % (esc(exc), p["project_id"])), 400)
            return self._redirect("/p/%s" % p["project_id"])
        finally:
            # 上传的临时副本已进入内容寻址存储，失败时也不能留在项目目录里。
            try:
                os.remove(path)
            except OSError:
                pass

    def _manual(self, conn, p, form):
        chunk_id = fget(form, "chunk_id", "")
        row = conn.execute(
            """SELECT c.id,c.document_id,c.body,c.locator,d.source_id
               FROM chunks c JOIN documents d ON d.id=c.document_id
               WHERE c.id=%s""", (chunk_id,)).fetchone()
        if not row:
            raise ValueError("chunk 不存在")
        from .services.project_sources import ProjectBindingError, assert_source
        try:
            assert_source(conn, p["project_id"], str(row[4]))
        except ProjectBindingError:
            # 没有正式绑定的 legacy 项目才回退到 JSON 文档列表。
            if str(row[1]) not in [str(x) for x in p.get("documents", [])]:
                raise ValueError("chunk 不在本项目文档中") from None
        body, locator = row[2] or "", row[3]
        quote = (fget(form, "quote") or "").strip()
        if not quote:
            quote = body[:200]
        if quote not in body:
            raise ValueError("quote 不是 chunk 原文连续子串")
        if len(quote) > 200:
            raise ValueError("quote 超过 200 字")
        statement = (fget(form, "statement") or "").strip()
        if not statement:
            raise ValueError("statement 不能为空")
        fingerprint = hashlib.sha256(("%s|%s|%s|%s" % (p["project_id"], chunk_id, quote, statement)).encode("utf-8")).hexdigest()
        code = "MAN-%s-%s" % (p["project_id"].split("-")[-1], fingerprint[:8])
        source_id = str(row[4])
        item = {
            "item_id": str(uuid.uuid4()),
            "source_id": source_id,
            "document_id": str(row[1]), "chunk_id": str(row[0]), "code": code,
            "kind": "fact", "provenance": "imported",
            "statement": statement, "review_state": "ai_extracted",
            "source_quality": fget(form, "source_quality", "primary"),
            "freshness": fget(form, "freshness", "period"),
            "quote": quote, "locator": locator,
            "evidence": [{"chunk_id": str(row[0]), "stance": "supports",
                          "quote": quote, "locator": locator}],
        }
        result = import_items(conn, [item], actor="web-manual")
        if result.get("inserted") != 1 and not result.get("skipped"):
            raise ValueError("手工入证据失败：%s" % result.get("failures"))
        ev = conn.execute(
            """SELECT e.id FROM knowledge_evidence e JOIN knowledge_units u
               ON u.id=e.knowledge_unit_id WHERE u.code=%s LIMIT 1""", (code,)).fetchone()
        if ev:
            proj.add_evidence_meta(p["project_id"], str(ev[0]),
                                   root=PROJECTS_ROOT,
                                   claim_type=fget(form, "claim_type", "direct_quote"),
                                   entry="manual")
        proj.update_status(p["project_id"], "reviewing", root=PROJECTS_ROOT)
        return self._redirect("/p/%s/review" % p["project_id"])

    def _extract(self, conn, p, form):
        try:
            gateway = build_gateway(conn, actor="web", project_id=p["project_id"],
                                    audit_dir=os.environ.get("UNSHELTERED_AI_AUDIT_DIR", "data/ai_audit"))
        except ModelConfigError as exc:
            return self._send(page("AI extraction", "<h1>AI extraction unavailable</h1><div class='notice'>%s</div><p class='meta'>No API call was made. Configure DEEPSEEK_API_KEY to enable real extraction.</p><p><a href='/p/%s/candidates'>Back</a></p>" % (esc(exc), p["project_id"])), 503)
        doc = fget(form, "document_id", "")
        _assert_document_project(conn, p, doc)
        max_chunks = int(fget(form, "max_chunks") or 3)
        import hashlib as _hashlib
        prompt_sha = _hashlib.sha256(BUILTIN_PROMPT.encode("utf-8")).hexdigest()
        task_key = extraction_task_key(
            conn, project_id=p["project_id"], document_id=doc,
            model=gateway.model_name, prompt_version=BUILTIN_PROMPT_VERSION,
            prompt_sha256=prompt_sha, max_chunks=max_chunks,
            max_chunk_chars=16000, max_output_tokens=4096,
            config_version=EXTRACT_CONFIG_VERSION)
        result = extract_evidence(
            conn, gateway, document_id=doc,
            options=ExtractOptions(actor="web", max_chunks=max_chunks,
                                   persist_candidates=True),
            task_key=task_key)
        proj.update_status(p["project_id"], "extracting", root=PROJECTS_ROOT)
        return self._redirect("/p/%s/candidates" % p["project_id"])

def preflight(host="127.0.0.1", port=8765):
    """启动前检查；返回清晰的用户可读错误，不泄露连接密码。"""
    from .db import connect
    settings = load_settings()
    try:
        conn = connect(settings, autocommit=True)
        try:
            conn.execute("SELECT 1").fetchone()
            conn.execute("SELECT count(*) FROM schema_migrations").fetchone()
        finally:
            conn.close()
    except Exception as exc:
        return "数据库检查失败：%s。请确认 PostgreSQL 已启动，并检查 .env 的 POSTGRES_* 设置。" % type(exc).__name__
    for path, label in ((PROJECTS_ROOT, "项目目录"), (STORAGE_ROOT, "存储目录")):
        try:
            os.makedirs(path, exist_ok=True)
            probe = os.path.join(path, ".write_probe")
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(probe)
        except OSError as exc:
            return "%s不可写：%s（%s）" % (label, path, type(exc).__name__)
    return None


def serve(host="127.0.0.1", port=8765):
    global ALLOWED_HOSTS
    problem = preflight(host, port)
    if problem:
        print("UNSHELTERED 启动失败：%s" % problem, flush=True)
        return 1
    os.makedirs(STORAGE_ROOT, exist_ok=True)
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    try:
        httpd = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        print("UNSHELTERED 启动失败：端口 %s 不可用（%s）。请改用 --port 或停止占用进程。" % (port, type(exc).__name__), flush=True)
        return 1
    ALLOWED_HOSTS = {"%s:%s" % (host, port), "127.0.0.1:%s" % port, "localhost:%s" % port}
    print("UNSHELTERED Web: http://%s:%s" % (host, port), flush=True)
    print("Projects: %s" % os.path.abspath(PROJECTS_ROOT), flush=True)
    print("Storage: %s" % os.path.abspath(STORAGE_ROOT), flush=True)
    worker_handle = None
    if os.environ.get("UNSHELTERED_DISABLE_WORKER", "") != "1":
        from .worker import start_background
        worker_handle = start_background()
        print("Worker: started (task_runs produce queue)", flush=True)

    def _graceful(signum, frame):
        from .worker import stop_background
        print("Shutdown: stopping worker claim loop", flush=True)
        stopped = stop_background(worker_handle, timeout=10)
        print("Shutdown: worker stopped=%s" % stopped, flush=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _graceful)
        signal.signal(signal.SIGINT, _graceful)
    except (ValueError, OSError):
        pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        from .worker import stop_background
        stop_background(worker_handle, timeout=5)
        httpd.server_close()
    return 0
