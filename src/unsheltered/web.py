"""UNSHELTERED v1 Web 工作台（标准库实现，无新增框架依赖）。

边界：
- 只把现有 services 暴露成最小 Web 流程；
- 项目元数据文件化；资料/解析/证据仍走现有 PostgreSQL 服务；
- 无 DeepSeek Key 时 AI 提取按钮 fail-closed，不伪造候选；
- 不写持久库以外的任何新表，不执行 Migration。
"""
from __future__ import annotations

import cgi
import html
import json
import os
import re
import shutil
import tempfile
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import load_settings
from .db import connect
from .services import projects as proj
from .services.evidence_store import (
    EvidenceStoreError, latest_review, list_candidates, persist_candidates,
    promote_candidate, record_review, revise_evidence,
)
from .services.evidence_extract import (
    ExtractOptions, build_gateway, extract_evidence,
)
from .services.ingest import ExternalId, SourceSpec, ingest
from .services.knowledge_import import import_items
from .services.parse import parse_document
from .services.reviewer_identity import current_reviewer
from .modelconfig import ModelConfigError

PROJECTS_ROOT = os.environ.get("UNSHELTERED_PROJECTS_DIR", "data/projects")
STORAGE_ROOT = os.environ.get("UNSHELTERED_STORAGE_DIR", "managed_storage")
MAX_BODY = 40 * 1024 * 1024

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

def page(title, body, nav=""):
    return ("<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>%s · UNSHELTERED</title><style>%s</style></head><body>"
            "<header><a class='brand' href='/'>UNSHELTERED / RESEARCH OS</a>"
            "<nav>%s<a href='/'>Projects</a><a href='/api/health'>API</a></nav></header>"
            "<main>%s</main></body></html>" % (esc(title), CSS, nav, body))

def conn_ctx():
    return connect(load_settings(), autocommit=True)

def _source_ids(project):
    return [x["source_id"] for x in project.get("sources", []) if x.get("source_id")]

def _summarize(conn, project):
    sids = _source_ids(project)
    result = {"sources": len(project.get("sources", [])),
              "documents": len(project.get("documents", [])),
              "units": 0, "evidence": 0, "pending": 0, "accepted": 0,
              "rejected": 0, "needs_revision": 0, "candidates": 0}
    if not sids:
        return result
    result["units"] = conn.execute(
        "SELECT count(*) FROM knowledge_units WHERE source_id = ANY(%s)", (sids,)).fetchone()[0]
    result["evidence"] = conn.execute(
        """SELECT count(*) FROM knowledge_evidence e JOIN knowledge_units u
           ON u.id=e.knowledge_unit_id WHERE u.source_id = ANY(%s)""", (sids,)).fetchone()[0]
    rows = conn.execute(
        """SELECT coalesce(r.decision,'pending_review'),count(*) FROM knowledge_evidence e
           JOIN knowledge_units u ON u.id=e.knowledge_unit_id
           LEFT JOIN v_evidence_latest_review r ON r.evidence_id=e.id
           WHERE u.source_id = ANY(%s) GROUP BY 1""", (sids,)).fetchall()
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
                  s.title,d.id,r.decision,r.reviewer,r.reason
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
                    "reason": r[11], "meta": meta.get(str(r[0]), {})})
    return out

def _documents(conn, project):
    dids = [x for x in project.get("documents", []) if x]
    if not dids: return []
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
        """SELECT candidate_key,quote,statement,evidence_type,validation_status,created_at
           FROM extraction_candidates WHERE source_id = ANY(%s)
           ORDER BY created_at DESC""", (sids,)).fetchall()
    return [{"candidate_key": r[0], "quote": r[1], "statement": r[2],
             "evidence_type": r[3], "validation_status": r[4],
             "created_at": r[5].isoformat() if r[5] else ""} for r in rows]

def dashboard(conn, p):
    s = _summarize(conn, p)
    sources = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            esc(x.get("title")), esc(x.get("source_id")), esc(x.get("parse_status")),
            esc(x.get("document_id"))) for x in p.get("sources", []))
    docs = _documents(conn, p)
    doclinks = "".join("<li><a href='/p/%s/doc/%s'>%s</a> <span class='meta'>%s pages</span></li>" % (
        p["project_id"], d["document_id"], esc(d["title"]), esc(d["pages"])) for d in docs)
    body = "<h1>%s</h1><div class='grid'><div class='card'><div class='meta'>STATUS</div><h2 style='margin-top:0'>%s</h2><div class='meta'>%s</div></div>" % (
        esc(p["name"]), esc(p["status"]).upper(), esc(p["research_question"]))
    for label, value in [("Sources", s["sources"]), ("Documents", s["documents"]),
                         ("Evidence", s["evidence"]), ("Pending review", s["pending"]),
                         ("Accepted", s["accepted"]), ("Candidates", s["candidates"])]:
        body += "<div class='card'><div class='meta'>%s</div><div style='font-size:28px;font-weight:800'>%s</div></div>" % (label, value)
    body += "</div><div class='grid'><div class='card wide'><h2>Sources</h2><p><a href='/p/%s/sources'>＋ Add / parse source</a></p><table><tr><th>Title</th><th>Source ID</th><th>Parse</th><th>Document</th></tr>%s</table>" % (
        p["project_id"], sources or "<tr><td colspan=4>No sources</td></tr>")
    body += "</div><div class='card'><h2>Documents</h2><ul>%s</ul></div></div>" % (doclinks or "<li>No documents</li>")
    body += "<div class='grid'><div class='card wide'><h2>Research controls</h2><p><a href='/p/%s/review'>Evidence review</a> · <a href='/p/%s/conflicts'>Conflicts</a> · <a href='/p/%s/candidates'>Candidates</a> · <a href='/p/%s/report'>Reports</a></p>" % (
        p["project_id"], p["project_id"], p["project_id"], p["project_id"])
    body += "<p class='meta'>AI extraction requires DEEPSEEK_API_KEY and is fail-closed when missing. Manual evidence is available in document reader.</p></div></div>"
    body += "<p><a href='/'>← All projects</a></p>"
    return page(p["name"], body)

def home(projects):
    cards = "".join(
        "<div class='card'><div class='meta'>%s</div><h2><a href='/p/%s'>%s</a></h2><p>%s</p><span class='tag'>%s</span></div>" % (
            esc(p["project_id"]), esc(p["project_id"]), esc(p["name"]),
            esc(p["research_question"]), esc(p["status"])) for p in projects)
    form = """<div class='card full'><h2>Create research project</h2>
    <form method='post' action='/projects'>
    <label>Name<input name='name' required></label>
    <label>Research question<textarea name='research_question' rows='3' required></textarea></label>
    <label>Goals<input name='goals'></label>
    <label>Scope<input name='scope'></label>
    <label>Method<input name='method'></label>
    <button>Create project</button></form></div>"""
    return page("Projects", "<h1>Research Projects</h1><div class='grid'>%s%s</div>" % (form, cards))

def sources_page(p):
    body = "<h1>%s / Sources</h1><div class='card full'><h2>Upload source</h2>" % esc(p["name"])
    body += "<form method='post' action='/p/%s/sources' enctype='multipart/form-data'>" % p["project_id"]
    body += """<label>File<input type='file' name='file' required></label>
    <label>Title<input name='title' required></label>
    <label>Kind<select name='kind'><option>report</option><option>book</option><option>paper</option><option>news</option><option>data</option><option>interview</option></select></label>
    <label>Language<input name='language' value='zh'></label>
    <label>Page count (book only)<input name='page_count' type='number'></label>
    <label>Parse now<select name='parse'><option value='1'>yes</option><option value='0'>no</option></select></label>
    <button>Ingest &amp; parse</button></form>
    <p class='meta'>File storage and parsing use existing ingest/parse services. No OCR for scanned files.</p></div>"""
    rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        esc(x.get("title")), esc(x.get("source_id")), esc(x.get("source_file_id")),
        esc(x.get("parse_status"))) for x in p.get("sources", []))
    body += "<h2>Registered sources</h2><table><tr><th>Title</th><th>Source</th><th>File</th><th>Parse</th></tr>%s</table>" % (rows or "<tr><td colspan=4>No sources</td></tr>")
    body += "<p><a href='/p/%s'>← Project</a></p>" % p["project_id"]
    return page(p["name"] + " / Sources", body)

def reader(conn, p, document_id):
    chunks = _chunks(conn, document_id)
    rows = []
    for c in chunks[:300]:
        body = c["body"]
        quote = body[:200]
        form = """<form method='post' action='/p/%s/manual'>
        <input type='hidden' name='document_id' value='%s'>
        <input type='hidden' name='chunk_id' value='%s'>
        <label>Quote (exact substring, <=200 chars)<textarea name='quote' rows='2' maxlength='200'>%s</textarea></label>
        <label>Statement<input name='statement' required maxlength='500'></label>
        <label>Type<select name='claim_type'><option>direct_quote</option><option>author_claim</option><option>author_cited_data</option><option>inference</option><option>normative_judgment</option></select></label>
        <label>Source quality<select name='source_quality'><option>primary</option><option>peer_reviewed</option><option>academic_book</option><option>official_stats</option><option>reliable_news</option><option>commentary</option></select></label>
        <label>Freshness<select name='freshness'><option>long_term</option><option>period</option><option>short_term</option><option>realtime</option></select></label>
        <button class='small'>Add as candidate evidence (manual)</button></form>""" % (
            p["project_id"], esc(document_id), esc(c["chunk_id"]), esc(quote))
        rows.append("<details><summary>%s · %s · %s</summary><pre>%s</pre>%s</details>" % (
            esc(c["locator"]), esc(c["kind"]), c["chunk_id"][:8], esc(body), form))
    body = "<h1>Document reader</h1><p class='meta'>Document %s · %d chunks (showing max 300)</p>%s<p><a href='/p/%s'>← Project</a></p>" % (
        esc(document_id), len(chunks), "".join(rows) or "<p>No chunks</p>", p["project_id"])
    return page("Reader", body)

def review_page(conn, p):
    rows = _evidence_rows(conn, p)
    html_rows = []
    for e in rows:
        if e["decision"] not in ("pending_review", "needs_revision"):
            continue
        html_rows.append("""<div class='card full'><div class='meta'>%s · %s · %s · <span class='tag pending'>%s</span></div>
        <blockquote>%s</blockquote><div class='meta'>Statement: %s</div>
        <form method='post' action='/p/%s/review'><input type='hidden' name='evidence_id' value='%s'>
        <label>Decision<select name='decision'><option>accepted</option><option>rejected</option><option>needs_revision</option></select></label>
        <label>Reason<input name='reason' required></label><button class='small'>Record review</button></form>
        <form method='post' action='/p/%s/revise'><input type='hidden' name='evidence_id' value='%s'>
        <label>Revision quote (exact)<input name='quote' maxlength='200' required></label>
        <label>Reason<input name='reason' required></label><button class='small alt'>Create revision</button></form></div>""" % (
            esc(e["code"]), esc(e["source_title"]), esc(e["locator"]),
            esc(e["decision"]), esc(e["quote"]), esc(e["statement"]),
            p["project_id"], esc(e["evidence_id"]), p["project_id"], esc(e["evidence_id"])))
    body = "<h1>Evidence review</h1><p class='meta'>Reviewer identity: %s · AI candidates are not auto-accepted.</p>" % esc(current_reviewer()["reviewer"])
    body += "".join(html_rows) or "<div class='notice'>No pending evidence.</div>"
    body += "<p><a href='/p/%s'>← Project</a></p>" % p["project_id"]
    return page("Review", body)

def conflicts_page(p):
    rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        esc(c.get("id")), esc(c.get("issue")), esc(c.get("claim_a")),
        esc(c.get("claim_b")), esc(c.get("status"))) for c in p.get("conflicts", []))
    form = """<div class='card full'><h2>Add conflict</h2><form method='post' action='/p/%s/conflicts'>
    <label>Issue<input name='issue' required></label><label>Claim A<textarea name='claim_a' rows='2' required></textarea></label>
    <label>Claim B<textarea name='claim_b' rows='2' required></textarea></label>
    <label>Type<select name='type'><option>definition</option><option>period</option><option>unit</option><option>source_dependency</option><option>causal_interpretation</option></select></label>
    <label>Status<select name='status'><option>unresolved</option><option>partially_resolved</option><option>not_comparable</option></select></label>
    <label>Note<textarea name='note' rows='2'></textarea></label><button>Record conflict</button></form></div>""" % p["project_id"]
    body = "<h1>Cross-source conflicts</h1><div class='grid'>%s</div><table><tr><th>ID</th><th>Issue</th><th>A</th><th>B</th><th>Status</th></tr>%s</table><p><a href='/p/%s'>← Project</a></p>" % (
        form, rows or "<tr><td colspan=5>No conflicts</td></tr>", p["project_id"])
    return page("Conflicts", body)

def candidates_page(conn, p):
    candidates = _candidates(conn, p)
    rows = []
    for c in candidates:
        rows.append("""<div class='card full'><div class='meta'>%s · %s · <span class='tag'>%s</span></div>
        <blockquote>%s</blockquote><p>%s</p>
        <form method='post' action='/p/%s/candidate/promote'><input type='hidden' name='candidate_key' value='%s'>
        <label>Unit code<input name='unit_code' required></label><label>Reason<input name='reason' required></label>
        <button class='small'>Promote after review</button></form></div>""" % (
            esc(c["candidate_key"]), esc(c["evidence_type"]), esc(c["validation_status"]),
            esc(c["quote"]), esc(c["statement"]), p["project_id"], esc(c["candidate_key"])))
    body = "<h1>AI candidates</h1><p class='meta'>Candidates are not Evidence until a named reviewer promotes them. No Key means extraction fails closed.</p>"
    body += "<form method='post' action='/p/%s/extract'><label>Document ID<input name='document_id' required></label><label>Max chunks<input name='max_chunks' type='number' value='3'></label><button>Run AI extraction (requires key)</button></form>" % p["project_id"]
    body += "".join(rows) or "<div class='notice'>No candidates in this project.</div>"
    body += "<p><a href='/p/%s'>← Project</a></p>" % p["project_id"]
    return page("Candidates", body)

def reports_page(p):
    rows = "".join("<tr><td>v%s</td><td>%s</td><td>%s</td><td><a href='/p/%s/report/%s'>open</a></td></tr>" % (
        x.get("version"), esc(x.get("status")), esc(x.get("created_at")),
        p["project_id"], x.get("version")) for x in p.get("report_versions", []))
    body = "<h1>Reports</h1><form method='post' action='/p/%s/report'><button>Generate report version</button></form><p><a href='/p/%s/report/compare?a=1&b=2'>Compare v1 vs v2</a></p><table><tr><th>Version</th><th>Status</th><th>Created</th><th></th></tr>%s</table><p><a href='/p/%s'>← Project</a></p>" % (
        p["project_id"], p["project_id"], rows or "<tr><td colspan=4>No reports</td></tr>", p["project_id"])
    return page("Reports", body)

def report_view(conn, p, version):
    r = proj.get_report(p["project_id"], version, PROJECTS_ROOT)
    body = "<h1>%s · Report v%s</h1><p class='meta'>status: %s · generated: %s</p><pre>%s</pre><p><a href='/p/%s/report/%s/download'>Download Markdown</a> · <a href='/p/%s/report'>← Reports</a></p>" % (
        esc(p["name"]), esc(version), esc(r.get("structured", {}).get("status")),
        esc(r.get("created_at")), esc(r.get("markdown")), p["project_id"], version, p["project_id"])
    return page("Report v%s" % version, body)

def compose_report(conn, p):
    s = _summarize(conn, p)
    ev = _evidence_rows(conn, p)
    accepted = [e for e in ev if e["decision"] == "accepted"]
    pending = [e for e in ev if e["decision"] == "pending_review"]
    rejected = [e for e in ev if e["decision"] == "rejected"]
    needs = [e for e in ev if e["decision"] == "needs_revision"]
    lines = ["# " + p["name"], "", "## 研究问题", p["research_question"], "",
             "## 方法与范围", p.get("method") or "文件化项目流程；资料入库、解析、手工/模型候选、人工审核、冲突记录、报告版本。", p.get("scope") or "", "",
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
    lines += ["", "## 跨来源争议", ""]
    lines += ["- [%s] %s：%s ↔ %s（%s）" % (c.get("id"), c.get("issue"), c.get("claim_a"), c.get("claim_b"), c.get("status")) for c in p.get("conflicts", [])] or ["- 无"]
    lines += ["", "## 未解决问题", ""]
    lines += ["- " + (u.get("text") if isinstance(u, dict) else str(u)) for u in p.get("unresolved", [])] or ["- 无"]
    lines += ["", "## 限制", "- 报告由系统按项目内已审核 Evidence 汇总；AI 候选不是正式 Evidence。",
              "- 未解决的统计口径/因果争议不自动合并。", "- 本版本未经真实基金/评审机构审阅。"]
    lines += ["", "## 统计", "- sources=%s documents=%s evidence=%s accepted=%s pending=%s rejected=%s needs_revision=%s conflicts=%s" % (
        s["sources"], s["documents"], s["evidence"], s["accepted"], s["pending"], s["rejected"], s["needs_revision"], len(p.get("conflicts", [])))]
    return "\n".join(lines) + "\n", {"status": "draft", "summary": s,
                                      "accepted_ids": [e["evidence_id"] for e in accepted],
                                      "pending_ids": [e["evidence_id"] for e in pending]}

def report_compare(conn, p, a, b):
    ra = proj.get_report(p["project_id"], a, PROJECTS_ROOT)
    rb = proj.get_report(p["project_id"], b, PROJECTS_ROOT)
    body = "<h1>Report compare</h1><div class='grid'><div class='card full'><h2>v%s → v%s</h2><p class='meta'>same project; content shown side by side, no automatic semantic diff.</p></div>" % (esc(a), esc(b))
    body += "<div class='card' style='grid-column:span 6'><h2>v%s</h2><pre>%s</pre></div><div class='card' style='grid-column:span 6'><h2>v%s</h2><pre>%s</pre></div>" % (
        esc(a), esc(ra.get("markdown")), esc(b), esc(rb.get("markdown")))
    body += "</div><p><a href='/p/%s/report'>← Reports</a></p>" % p["project_id"]
    return page("Report compare", body)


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
        self._send(page("Error", "<h1>Error</h1><div class='notice'><pre>%s</pre></div><p><a href='/'>Home</a></p>" % esc(exc)), status)

    def _parts(self):
        return [x for x in urlparse(self.path).path.split("/") if x]

    def do_GET(self):
        parts = self._parts()
        if not parts:
            return self._send(home(proj.list_projects(PROJECTS_ROOT)))
        if parts == ["api", "health"]:
            return self._json({"status": "ok", "service": "unsheltered-web", "version": "1.0",
                               "projects_root": os.path.abspath(PROJECTS_ROOT)})
        if parts == ["api", "projects"]:
            return self._json({"projects": proj.list_projects(PROJECTS_ROOT)})
        if len(parts) >= 2 and parts[0] == "p":
            pid = parts[1]
            try:
                p = proj.get_project(pid, PROJECTS_ROOT)
                conn = conn_ctx()
                try:
                    if len(parts) == 2:
                        return self._send(dashboard(conn, p))
                    if parts[2] == "sources":
                        return self._send(sources_page(p))
                    if parts[2] == "review":
                        return self._send(review_page(conn, p))
                    if parts[2] == "conflicts":
                        return self._send(conflicts_page(p))
                    if parts[2] == "candidates":
                        return self._send(candidates_page(conn, p))
                    if parts[2] == "report" and len(parts) == 3:
                        return self._send(reports_page(p))
                    if parts[2] == "report" and len(parts) == 4:
                        if parts[3] == "compare":
                            q = parse_qs(urlparse(self.path).query)
                            return self._send(report_compare(conn, p,
                                                            int(q.get("a", ["1"])[0]),
                                                            int(q.get("b", ["2"])[0])))
                        return self._send(report_view(conn, p, int(parts[3])))
                    if parts[2] == "report" and len(parts) == 5 and parts[4] == "download":
                        r = proj.get_report(p["project_id"], int(parts[3]), PROJECTS_ROOT)
                        return self._send(r.get("markdown", ""), 200, "text/markdown; charset=utf-8")
                    if parts[2] == "doc" and len(parts) == 4:
                        return self._send(reader(conn, p, parts[3]))
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001
                return self._error(exc)
        return self._error("Not found", 404)

    def do_POST(self):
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
                form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
            if parts == ["projects"]:
                p = proj.create_project(name=fget(form, "name", ""), research_question=fget(form, "research_question", ""),
                                        goals=fget(form, "goals", ""), scope=fget(form, "scope", ""),
                                        method=fget(form, "method", ""), root=PROJECTS_ROOT, actor="web")
                return self._redirect("/p/" + p["project_id"])
            if len(parts) >= 3 and parts[0] == "p":
                pid = parts[1]
                p = proj.get_project(pid, PROJECTS_ROOT)
                conn = conn_ctx()
                try:
                    if parts[2] == "sources":
                        return self._upload(conn, p, form)
                    if parts[2] == "manual":
                        return self._manual(conn, p, form)
                    if parts[2] == "review":
                        record_review(conn, fget(form, "evidence_id"), fget(form, "decision"),
                                      current_reviewer()["reviewer"], fget(form, "reason", ""))
                        proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/review" % pid)
                    if parts[2] == "revise":
                        revise_evidence(conn, fget(form, "evidence_id"), quote=fget(form, "quote", ""),
                                        reviewer=current_reviewer()["reviewer"],
                                        reason=fget(form, "reason", ""))
                        proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/review" % pid)
                    if parts[2] == "conflicts":
                        proj.add_conflict(pid, issue=fget(form, "issue", ""),
                                          claim_a=fget(form, "claim_a", ""), claim_b=fget(form, "claim_b", ""),
                                          conflict_type=fget(form, "type", "definition"),
                                          status=fget(form, "status", "unresolved"),
                                          note=fget(form, "note", ""), root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/conflicts" % pid)
                    if parts[2] == "report":
                        md, structured = compose_report(conn, p)
                        proj.save_report(pid, markdown=md, structured=structured, root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/report" % pid)
                    if parts[2] == "extract":
                        return self._extract(conn, p, form)
                    if len(parts) == 4 and parts[2] == "candidate" and parts[3] == "promote":
                        promote_candidate(conn, fget(form, "candidate_key"), unit_code=fget(form, "unit_code"),
                                          reviewer=current_reviewer()["reviewer"],
                                          reason=fget(form, "reason", ""))
                        proj.update_status(pid, "reviewing", root=PROJECTS_ROOT)
                        return self._redirect("/p/%s/review" % pid)
                finally:
                    conn.close()
        except Exception as exc:  # noqa: BLE001
            return self._error(exc)
        return self._error("Not found", 404)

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
        tmpdir = os.path.join(proj._path(PROJECTS_ROOT, p["project_id"]), "uploads")
        os.makedirs(tmpdir, exist_ok=True)
        suffix = os.path.splitext(file_item.filename)[1] or ".bin"
        path = os.path.join(tmpdir, uuid.uuid4().hex + suffix)
        with open(path, "wb") as fh:
            shutil.copyfileobj(file_item.file, fh)
        spec = SourceSpec(kind=kind, title=title, language=language, page_count=page_count,
                          access="internal")
        result = ingest(conn, STORAGE_ROOT, path, spec, actor="web")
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

    def _manual(self, conn, p, form):
        chunk_id = fget(form, "chunk_id", "")
        row = conn.execute(
            """SELECT c.id,c.document_id,c.body,c.locator
               FROM chunks c JOIN documents d ON d.id=c.document_id
               WHERE c.id=%s AND d.id = ANY(%s)""",
            (chunk_id, p.get("documents", []))).fetchone()
        if not row:
            raise ValueError("chunk 不在本项目文档中")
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
        code = "MAN-%s-%s" % (p["project_id"].split("-")[-1], uuid.uuid4().hex[:8])
        item = {
            "item_id": str(uuid.uuid4()),
            "source_id": str(conn.execute("SELECT source_id FROM documents WHERE id=%s",
                                           (row[1],)).fetchone()[0]),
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
        if result.get("inserted") != 1:
            raise ValueError("手工入证据失败：%s" % result.get("failures"))
        ev = conn.execute(
            """SELECT e.id FROM knowledge_evidence e JOIN knowledge_units u
               ON u.id=e.knowledge_unit_id WHERE u.code=%s LIMIT 1""", (code,)).fetchone()
        if ev:
            proj.add_evidence_meta(p["project_id"], str(ev[0]),
                                   claim_type=fget(form, "claim_type", "direct_quote"),
                                   entry="manual")
        proj.update_status(p["project_id"], "reviewing", root=PROJECTS_ROOT)
        return self._redirect("/p/%s/review" % p["project_id"])

    def _extract(self, conn, p, form):
        try:
            gateway = build_gateway(conn, actor="web")
        except ModelConfigError as exc:
            return self._send(page("AI extraction", "<h1>AI extraction unavailable</h1><div class='notice'>%s</div><p class='meta'>No API call was made. Configure DEEPSEEK_API_KEY to enable real extraction.</p><p><a href='/p/%s/candidates'>Back</a></p>" % (esc(exc), p["project_id"])), 503)
        doc = fget(form, "document_id", "")
        max_chunks = int(fget(form, "max_chunks") or 3)
        result = extract_evidence(conn, gateway, document_id=doc,
                                  options=ExtractOptions(actor="web", max_chunks=max_chunks))
        persist_candidates(conn, result, actor="web")
        proj.update_status(p["project_id"], "extracting", root=PROJECTS_ROOT)
        return self._redirect("/p/%s/candidates" % p["project_id"])

def serve(host="127.0.0.1", port=8765):
    os.makedirs(STORAGE_ROOT, exist_ok=True)
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    httpd = ThreadingHTTPServer((host, port), Handler)
    print("UNSHELTERED Web: http://%s:%s" % (host, port))
    print("Projects: %s" % os.path.abspath(PROJECTS_ROOT))
    print("Storage: %s" % os.path.abspath(STORAGE_ROOT))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
