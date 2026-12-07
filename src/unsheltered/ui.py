"""UNSHELTERED UI-1 设计系统与页面壳（标准库 HTML/CSS，无外部依赖）。"""
from __future__ import annotations

import html
from typing import Any, Dict, Optional

CSS = r"""
:root{
  --paper:#f1eee4; --paper-2:#e5e0d2; --white:#fff;
  --ink:#11110f; --steel:#343835; --muted:#625e54;
  --line:#11110f; --line-soft:#9d998d;
  --signal:#b3261e; --ochre:#a77b20; --moss:#3f5a43; --concrete:#cfcabc;
  --grid:20px; --max:1440px;
}
[data-theme="dark"]{
  --paper:#191919; --paper-2:#242422; --white:#2b2b28;
  --ink:#f0efe8; --steel:#c7c3b8; --muted:#a5a49e;
  --line:#e4e2dc; --line-soft:#555653;
  --signal:#d46a4a; --ochre:#d6ad43; --moss:#7fa383; --concrete:#3a3a36;
}
*{box-sizing:border-box}
html{background:var(--paper)}
body{margin:0;color:var(--ink);background:var(--paper);
  font:14px/1.55 "Helvetica Neue","PingFang SC","Noto Sans SC",Arial,sans-serif}
a{color:var(--signal);text-decoration:none;border-bottom:1px solid transparent}
a:hover{border-bottom-color:var(--signal)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.serif{font-family:"Iowan Old Style","Songti SC",Georgia,serif}
.skip{position:absolute;left:-9999px}
.site-header{border-bottom:3px solid var(--line);background:var(--paper);
  display:grid;grid-template-columns:1fr auto;gap:24px;padding:16px 26px;align-items:end}
.brand{font-size:22px;font-weight:900;letter-spacing:.08em;line-height:1;color:var(--ink);
  border:0;text-transform:uppercase}
.brand small{display:block;font:11px/1.4 ui-monospace,monospace;letter-spacing:.14em;font-weight:600;margin-top:5px;color:var(--steel)}
.global-nav{display:flex;gap:2px;flex-wrap:wrap;font:11px/1.2 ui-monospace,monospace;
  text-transform:uppercase;letter-spacing:.08em}
.global-nav a{border:1px solid var(--line);padding:7px 9px;background:var(--white);color:var(--ink)}
.global-nav a[aria-current=page]{background:var(--ink);color:var(--paper)}
.global-nav a:hover{border-bottom-color:var(--line)}
.global-search{display:flex;gap:4px;align-items:center;grid-column:1/-1;margin-top:8px}
.global-search input{min-width:320px;margin:0;padding:6px}
.cc-overlay{position:fixed;inset:0;z-index:80;background:rgba(17,17,15,.55);display:flex;align-items:flex-start;justify-content:center;padding-top:12vh}
.cc-overlay[hidden]{display:none}
.cc{width:min(680px,92vw);background:var(--paper);border:3px solid var(--line);box-shadow:10px 10px 0 rgba(0,0,0,.35);padding:14px}
.cc input{width:100%;font-size:18px;padding:10px;margin:0 0 10px}
.cc-list{display:grid;gap:2px;max-height:52vh;overflow:auto}
.cc-list a{padding:8px;border:1px solid transparent;color:var(--ink);display:flex;justify-content:space-between;gap:12px}
.cc-list a:hover,.cc-list a:focus{border-color:var(--line);background:var(--white)}
.cc-list .meta{color:var(--muted)}
.cc-help{font:11px ui-monospace,monospace;color:var(--muted);margin-top:10px}
.nav-more{position:relative;display:inline-block}
.nav-more summary{border:1px solid var(--line);padding:7px 9px;background:var(--white);color:var(--ink);cursor:pointer;list-style:none}
.nav-more summary::-webkit-details-marker{display:none}
.nav-more[open] summary{background:var(--ink);color:var(--paper)}
.nav-more .nav-sub{position:absolute;right:0;z-index:20;min-width:210px;background:var(--paper);border:2px solid var(--line);padding:6px;display:grid;gap:2px}
.nav-more .nav-sub a{padding:7px 8px;border:1px solid transparent}
.nav-more .nav-sub a:hover{border-color:var(--line);background:var(--white)}
.crumb{font:10px/1.4 ui-monospace,monospace;color:var(--muted);margin:0 0 10px;text-transform:uppercase;letter-spacing:.08em}
.crumb a{color:var(--muted);border-bottom:1px solid var(--line-soft)}
.graph-wrap{overflow:auto;background:var(--paper)}
.graph-wrap svg{min-width:1100px;width:100%;height:auto;display:block}
.g-node{fill:var(--white);stroke:var(--line);stroke-width:1.5}
.g-node.source{fill:var(--paper-2)}.g-node.evidence{fill:var(--white)}.g-node.finding{fill:#f3ead8}.g-node.report{fill:#e8eee5}
.g-label{font:11px ui-monospace,monospace;fill:var(--ink);pointer-events:none}
.g-edge{stroke:var(--line-soft);stroke-width:1}
.reader3{display:grid;grid-template-columns:260px minmax(0,1fr) 300px;gap:0;border:2px solid var(--line);background:var(--paper)}
.reader3 .reader-toc{border-right:2px solid var(--line);padding:12px;max-height:78vh;overflow:auto;background:var(--paper-2)}
.reader3 .reader-center{min-width:0;padding:10px;overflow:auto;max-height:78vh;background:var(--concrete)}
.reader-toolbar{display:flex;gap:4px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.reader-toolbar input[type=number]{width:58px;margin:0;padding:4px}
.reader-toolbar input#pdf-search{width:190px;margin:0;padding:4px}
.reader3 .reader-side{border-left:2px solid var(--line);padding:12px;max-height:78vh;overflow:auto;background:var(--white)}
.pdf-stage{position:relative;background:var(--steel);margin:0 auto;box-shadow:4px 4px 0 rgba(0,0,0,.25)}
.pdf-stage canvas{display:block}
.textLayer{position:absolute;left:0;top:0;overflow:hidden;line-height:1;user-select:text;transform-origin:0 0}
.textLayer span{position:absolute;color:transparent;white-space:pre;transform-origin:0 0;cursor:text}
.textLayer span::selection{background:rgba(179,38,30,.35);color:transparent}
.textLayer span::-moz-selection{background:rgba(179,38,30,.35);color:transparent}
.pdf-error{background:var(--signal);color:var(--white);padding:16px;margin:20px;font-family:ui-monospace,monospace}
.selection-bar{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:40;display:flex;gap:8px;align-items:center;background:var(--ink);color:var(--paper);border:2px solid var(--ink);padding:8px 10px;max-width:90vw}
.selection-bar[hidden]{display:none}
.selection-bar span{max-width:50ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:12px ui-monospace,monospace}
.chunk-link{display:block;padding:5px 6px;border:1px solid transparent;color:var(--ink);font-size:11px;line-height:1.3}
.chunk-link:hover{border-color:var(--line);background:var(--white)}
.reader3 .list-link{display:block;padding:6px;border-bottom:1px solid var(--line-soft)}
.modal-note{font:11px/1.5 ui-monospace,monospace;color:var(--muted)}
[data-theme="dark"] .panel,[data-theme="dark"] .evidence-item,[data-theme="dark"] .reader,
[data-theme="dark"] table,[data-theme="dark"] pre,[data-theme="dark"] input,
[data-theme="dark"] select,[data-theme="dark"] textarea{background:var(--white)}
[data-theme="dark"] .notice{background:var(--white)}
[data-theme="dark"] .tag.ok{background:#2f4633;color:#d7efd9}
[data-theme="dark"] .tag.pending{background:#4b3c1d;color:#f4dfac}
[data-theme="dark"] .tag.bad{background:#4d2824;color:#ffd2cc}
[data-theme="dark"] .g-node.source,[data-theme="dark"] .g-node.finding,[data-theme="dark"] .g-node.report{fill:var(--paper-2)}
[data-theme="dark"] .pdf-stage{background:var(--concrete)}
[data-theme="dark"] .site-header,[data-theme="dark"] .sidebar,[data-theme="dark"] .reader3 .reader-toc{background:var(--paper)}
[data-theme="dark"] .reader3 .reader-center{background:var(--concrete)}
[data-theme="dark"] .reader3 .reader-side{background:var(--white)}
.theme-toggle{border:1px solid var(--line);background:var(--white);color:var(--ink);font:10px ui-monospace,monospace;padding:7px 8px;cursor:pointer;text-transform:uppercase;grid-column:2;justify-self:end;width:auto}
.shell{max-width:var(--max);margin:0 auto;display:grid;grid-template-columns:230px minmax(0,1fr);gap:0;min-height:calc(100vh - 84px)}
.shell.no-sidebar{grid-template-columns:minmax(0,1fr)}
.sidebar{border-right:3px solid var(--line);padding:20px 18px 40px;background:var(--paper-2)}
.sidebar .kicker{font:10px/1.2 ui-monospace,monospace;letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin:0 0 8px}
.sidebar .project-code{font:12px/1.3 ui-monospace,monospace;word-break:break-all;margin:0 0 18px;padding-bottom:14px;border-bottom:1px solid var(--line-soft)}
.project-nav{display:flex;flex-direction:column;gap:2px}
.project-nav a{border:1px solid transparent;padding:8px 8px;color:var(--ink);font:12px/1.3 ui-monospace,monospace;text-transform:uppercase;letter-spacing:.05em}
.project-nav a[aria-current=page]{border-color:var(--line);background:var(--white);font-weight:800}
.project-nav a:hover{border-color:var(--line)}
.sidebar .side-meta{font:10px/1.6 ui-monospace,monospace;color:var(--muted);margin-top:24px;border-top:1px solid var(--line-soft);padding-top:14px}
.main{padding:26px 30px 80px;min-width:0}
.page-head{border-bottom:3px solid var(--line);padding-bottom:14px;margin-bottom:22px}
.page-head .eyebrow{font:10px/1.2 ui-monospace,monospace;letter-spacing:.16em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
h1{font-size:clamp(28px,3vw,46px);line-height:.98;letter-spacing:-.035em;margin:0 0 10px;max-width:22ch;text-transform:uppercase}
h2{font-size:20px;line-height:1.1;letter-spacing:-.01em;margin:30px 0 12px;padding-bottom:7px;border-bottom:2px solid var(--line);text-transform:uppercase}
h3{font-size:14px;line-height:1.2;margin:18px 0 8px;text-transform:uppercase;letter-spacing:.04em}
p{margin:0 0 12px}
.lede{font-size:18px;line-height:1.45;max-width:70ch;color:var(--steel)}
.meta{font:11px/1.5 ui-monospace,monospace;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(12,1fr);gap:16px}
.col-3{grid-column:span 3}.col-4{grid-column:span 4}.col-5{grid-column:span 5}.col-6{grid-column:span 6}.col-7{grid-column:span 7}.col-8{grid-column:span 8}.col-12{grid-column:span 12}
.panel{border:2px solid var(--line);background:var(--white);padding:16px;min-width:0;overflow-x:auto}
.panel.tight{padding:12px}.panel.ink{background:var(--ink);color:var(--paper);border-color:var(--ink)}
.panel.ink .meta,.panel.ink a{color:#e6e0d2}.panel.ink a{color:#ffb4ad}
.metric{font-size:34px;line-height:1;font-weight:900;letter-spacing:-.04em;margin:8px 0 2px}
.rule{border:0;border-top:1px solid var(--line-soft);margin:18px 0}
.button,button{display:inline-block;font:700 11px/1.1 ui-monospace,monospace;text-transform:uppercase;letter-spacing:.06em;
  border:2px solid var(--line);background:var(--signal);color:var(--white);padding:10px 13px;cursor:pointer;border-radius:0}
.button:hover,button:hover{background:var(--ink);border-color:var(--ink);color:var(--paper);border-bottom-color:var(--ink)}
.button.alt,button.alt{background:var(--white);color:var(--ink)}
.button.ghost,button.ghost{background:transparent;color:var(--ink);border-width:1px}
.button.small,button.small{padding:6px 8px;font-size:10px}
input,select,textarea{display:block;width:100%;border:2px solid var(--line);background:var(--white);color:var(--ink);
  font:14px/1.4 "Helvetica Neue","PingFang SC",Arial,sans-serif;padding:8px 9px;margin:4px 0 12px;border-radius:0}
textarea{min-height:70px;resize:vertical}
label{display:block;font:10px/1.3 ui-monospace,monospace;text-transform:uppercase;letter-spacing:.08em;margin:0 0 2px}
input:focus,select:focus,textarea:focus,button:focus,a:focus{outline:3px solid var(--ochre);outline-offset:2px}
table{width:100%;border-collapse:collapse;background:var(--white);font-size:12px}
th,td{border:1px solid var(--line);padding:7px 8px;text-align:left;vertical-align:top}
th{background:var(--ink);color:var(--paper);font:10px/1.2 ui-monospace,monospace;text-transform:uppercase;letter-spacing:.07em}
tr:nth-child(even) td{background:var(--paper-2)}
.tag{display:inline-block;border:1px solid var(--line);padding:2px 5px;font:10px/1.2 ui-monospace,monospace;letter-spacing:.04em;background:var(--paper-2);margin:1px 3px 1px 0;white-space:nowrap}
.tag.ok{background:#d8e6d4}.tag.pending{background:#f1dfae}.tag.bad{background:#f0c7c2}
.tag.ink{background:var(--ink);color:var(--paper)}
.notice{border-left:9px solid var(--signal);background:var(--white);padding:11px 14px;margin:14px 0}
.notice.warn{border-left-color:var(--ochre)}.notice.ok{border-left-color:var(--moss)}
blockquote{margin:10px 0;padding:10px 14px;border-left:5px solid var(--line);background:var(--paper-2);font:16px/1.55 "Iowan Old Style","Songti SC",Georgia,serif}
code,pre,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
pre{margin:0;padding:14px;border:2px solid var(--line);background:var(--white);white-space:pre-wrap;overflow:auto;font-size:12px;line-height:1.5}
.reader{display:grid;grid-template-columns:minmax(180px,240px) minmax(0,1fr) minmax(220px,300px);gap:0;border:2px solid var(--line);background:var(--white);min-height:70vh}
.reader-toc{border-right:2px solid var(--line);background:var(--paper-2);padding:12px;overflow:auto;max-height:78vh}
.reader-toc a{display:block;border:0;padding:7px 5px;border-bottom:1px solid var(--line-soft);font:11px/1.3 ui-monospace,monospace;color:var(--ink)}
.reader-toc a:hover{background:var(--white)}
.reader-main{padding:22px 26px;overflow:auto;max-height:78vh}
.reader-main .quote{font:17px/1.7 "Iowan Old Style","Songti SC",Georgia,serif;max-width:72ch}
.reader-side{border-left:2px solid var(--line);padding:12px;background:var(--paper-2);overflow:auto;max-height:78vh}
.reader-side .panel{border-width:1px}
.evidence-item{border:2px solid var(--line);background:var(--white);padding:12px;margin:0 0 10px}
.evidence-item[aria-selected=true]{border-left:10px solid var(--signal)}
.evidence-item .quote{font:15px/1.6 "Iowan Old Style","Songti SC",Georgia,serif}
.split{display:grid;grid-template-columns:minmax(220px,300px) minmax(0,1fr);gap:16px}
.list-link{display:block;border:1px solid var(--line);background:var(--white);padding:8px;margin:0 0 5px;color:var(--ink)}
.list-link[aria-current=true]{background:var(--ink);color:var(--paper)}
.list-link .meta{color:inherit;opacity:.8}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:0 0 16px}
.toolbar form{display:inline;}
.empty{border:2px dashed var(--line-soft);padding:26px;text-align:center;color:var(--muted);background:var(--white)}
.loading{border:2px solid var(--line);background:var(--white);padding:16px;font:11px/1.4 ui-monospace,monospace;text-transform:uppercase;letter-spacing:.08em}
.loading:before{content:'LOADING / ';color:var(--signal);font-weight:800}
.status-strip{display:flex;gap:0;border:2px solid var(--line);background:var(--white);margin:0 0 16px;flex-wrap:wrap}
.status-strip .item{padding:10px 14px;border-right:2px solid var(--line);min-width:120px}
.status-strip .item:last-child{border-right:0}
.status-strip .n{font-size:23px;font-weight:900;line-height:1}
.status-strip .l{font:10px/1.2 ui-monospace,monospace;text-transform:uppercase;color:var(--muted)}
.form-row{display:grid;grid-template-columns:1fr 1fr;gap:0 14px}
.form-row .wide{grid-column:1/-1}
details{border:1px solid var(--line);background:var(--white);margin:8px 0;padding:9px}
summary{cursor:pointer;font-weight:800;font-size:12px}
dialog{border:3px solid var(--line);background:var(--paper);padding:20px;max-width:620px;width:90vw;border-radius:0}
dialog::backdrop{background:rgba(17,17,15,.45)}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
.footer{border-top:3px solid var(--line);margin-top:40px;padding:16px 30px;display:flex;justify-content:space-between;gap:20px;font:10px/1.4 ui-monospace,monospace;color:var(--muted);text-transform:uppercase}
.module-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.module{border:2px solid var(--line);background:var(--white);padding:14px;min-height:100px;color:var(--ink)}
.module:hover{background:var(--ink);color:var(--paper);border-bottom-color:var(--line)}
.module .kicker{font:10px/1.2 ui-monospace,monospace;letter-spacing:.12em;color:var(--muted);text-transform:uppercase}
.module strong{display:block;font-size:15px;margin:8px 0 4px;text-transform:uppercase;letter-spacing:.03em}
.timeline{border-left:3px solid var(--line);margin:0 0 0 8px;padding:0 0 0 16px}
.timeline .item{padding:0 0 14px;margin:0 0 0 -22px;position:relative}
.timeline .item:before{content:'';position:absolute;left:0;top:4px;width:10px;height:10px;background:var(--signal);border:2px solid var(--line)}
.timeline .meta{margin-left:18px}
.tabs{display:flex;gap:2px;border-bottom:3px solid var(--line);margin:0 0 18px;flex-wrap:wrap}
.tabs a{border:1px solid var(--line);border-bottom:0;padding:7px 10px;background:var(--white);color:var(--ink);font:10px/1.2 ui-monospace,monospace;text-transform:uppercase}
.tabs a[aria-current=page]{background:var(--ink);color:var(--paper)}
.kv{display:grid;grid-template-columns:160px minmax(0,1fr);border-top:1px solid var(--line-soft)}
.kv dt{font:10px/1.4 ui-monospace,monospace;text-transform:uppercase;color:var(--muted);padding:7px 0;border-bottom:1px solid var(--line-soft)}
.kv dd{margin:0;padding:7px 0;border-bottom:1px solid var(--line-soft);word-break:break-word}
.status-dot{display:inline-block;width:8px;height:8px;border:1px solid var(--line);background:var(--moss);margin-right:5px}
.status-dot.bad{background:var(--signal)}.status-dot.pending{background:var(--ochre)}
@media(max-width:1100px){.module-grid{grid-template-columns:repeat(2,1fr)}}
@media(max-width:760px){.module-grid{grid-template-columns:1fr}.global-nav a{font-size:10px;padding:5px 6px}}
@media(max-width:1100px){.shell{grid-template-columns:180px minmax(0,1fr)}.main{padding:22px 20px 60px}.reader{grid-template-columns:200px minmax(0,1fr)}.reader-side{grid-column:1/-1;border-left:0;border-top:2px solid var(--line);max-height:none}.col-4,.col-3,.col-5,.col-7{grid-column:span 6}}
@media(max-width:760px){.site-header{display:block;padding:14px 16px}.global-nav{margin-top:12px}.shell{display:block}.sidebar{border-right:0;border-bottom:3px solid var(--line);padding:12px 16px}.project-nav{flex-direction:row;flex-wrap:wrap}.main{padding:18px 16px 50px}.grid{gap:10px}.col-3,.col-4,.col-5,.col-6,.col-7,.col-8,.col-12{grid-column:1/-1}.reader{grid-template-columns:1fr}.reader-toc{border-right:0;border-bottom:2px solid var(--line);max-height:none}.reader-main{max-height:none}.form-row{grid-template-columns:1fr}.split{grid-template-columns:1fr}.status-strip .item{flex:1 1 45%}h1{font-size:30px}}
@media print{.site-header,.sidebar,.global-nav,.toolbar,form,button,.footer{display:none!important}.shell{display:block}.main{padding:0}body{background:#fff}}
"""

def esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)

def tag(text: Any, kind: str = "") -> str:
    return "<span class='tag %s'>%s</span>" % (kind, esc(text))

def status_tag(status: str) -> str:
    s = (status or "").lower()
    kind = "ok" if s in ("accepted", "completed", "parsed", "approved") else \
           "pending" if s in ("pending_review", "reviewing", "draft", "collecting", "parsing", "extracting", "reporting") else \
           "bad" if s in ("rejected", "needs_revision", "failed", "blocked", "unresolved") else ""
    return tag(status, kind)


def _command_links():
    items = [
        ("/", "工作台", "项目组合"),
        ("/inbox", "收件箱", "登记资料"),
        ("/sources", "资料", "Source / Rights"),
        ("/documents", "文档", "解析文档"),
        ("/reader", "阅读器", "原始 PDF / 文本"),
        ("/evidence", "证据", "Evidence 台账"),
        ("/review", "证据审核", "项目内审核"),
        ("/analysis", "分析", "跨来源 / 冲突"),
        ("/findings", "研究发现", "Finding"),
        ("/reports", "报告", "Report / Version"),
        ("/tasks", "任务中心", "task_runs"),
        ("/ai", "AI 记录", "调用 / 费用"),
        ("/settings", "设置", "系统信息"),
        ("/search", "全局搜索", "对象检索"),
    ]
    return "".join("<a href='%s'>%s<span class='meta'>%s</span></a>" % (
        esc(h), esc(t), esc(d)) for h, t, d in items)

def _command_js():
    return r"""
(function(){
  const overlay=document.getElementById('command-center');
  const input=document.getElementById('cc-input');
  const list=document.getElementById('cc-list');
  if(!overlay||!input||!list) return;
  let items=[...list.querySelectorAll('a')], idx=0;
  function visible(){return items.filter(a=>a.style.display!=='none');}
  function paint(){items.forEach(a=>a.setAttribute('aria-selected','false'));const v=visible();if(v[idx])v[idx].setAttribute('aria-selected','true');}
  function filter(){const q=input.value.toLowerCase();items.forEach(a=>{a.style.display=a.textContent.toLowerCase().includes(q)?'':'none';});idx=0;paint();}
  function open(){overlay.hidden=false;input.value='';filter();input.focus();}
  function close(){overlay.hidden=true;}
  input.addEventListener('input',filter);
  input.addEventListener('keydown',e=>{
    const v=visible();
    if(e.key==='ArrowDown'){e.preventDefault();idx=Math.min(idx+1,v.length-1);paint();}
    else if(e.key==='ArrowUp'){e.preventDefault();idx=Math.max(idx-1,0);paint();}
    else if(e.key==='Enter'){e.preventDefault();if(v[idx])location.href=v[idx].getAttribute('href');}
    else if(e.key==='Escape'){e.preventDefault();close();}
  });
  overlay.addEventListener('click',e=>{if(e.target===overlay)close();});
  document.addEventListener('keydown',e=>{
    const tag=(e.target&&e.target.tagName||'').toLowerCase();
    if(tag==='input'||tag==='textarea'||tag==='select')return;
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();open();}
    else if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='p'){e.preventDefault();open();}
    else if((e.metaKey||e.ctrlKey)&&e.key==='/'){e.preventDefault();open();}
    else if(e.key==='Escape'){close();}
  });
})();
"""


def _theme_js():
    return r"""
(function(){
  const key='unsheltered.theme', root=document.documentElement, btn=document.getElementById('theme-toggle');
  function apply(v){root.setAttribute('data-theme',v);if(btn)btn.textContent=v==='dark'?'浅色':'深色';}
  let saved='light';try{saved=localStorage.getItem(key)||'light';}catch(e){}
  apply(saved);
  if(btn)btn.addEventListener('click',()=>{const v=root.getAttribute('data-theme')==='dark'?'light':'dark';apply(v);try{localStorage.setItem(key,v);}catch(e){}});
})();
"""

def shell(*, title: str, body: str, active: str = "", project: Optional[Dict[str, Any]] = None,
          project_active: str = "") -> str:
    # Primary navigation follows the research workflow, not the internal module
    # list. Legacy pages stay reachable through "更多" and direct URLs.
    nav = [
        ("/", "工作台"),
        ("/inbox", "收件箱"),
        ("/sources", "资料"),
        ("/evidence", "证据"),
        ("/research", "分析"),
        ("/findings", "发现"),
        ("/reports", "报告"),
        ("/settings", "系统"),
    ]
    sub = [
        ("资料", [("/documents", "文档"), ("/reader", "阅读器"), ("/search", "检索")]),
        ("证据", [("/knowledge", "知识卡"), ("/conflicts", "冲突")]),
        ("系统", [("/tasks", "任务"), ("/ai", "AI 记录"), ("/tools", "工具"),
                  ("/monitoring", "监控"), ("/operations", "运营"), ("/design", "设计系统")]),
    ]
    sub_map = dict(sub)
    nav_parts = []
    for href, label in nav:
        nav_parts.append("<a href='%s'%s>%s</a>" % (
            href, " aria-current='page'" if active == href else "", esc(label)))
        if label in sub_map:
            sub_links = "".join("<a href='%s'>%s</a>" % (h, esc(t)) for h, t in sub_map[label])
            nav_parts.append(
                "<details class='nav-more'><summary>%s更多</summary><div class='nav-sub'>%s</div></details>"
                % (esc(label), sub_links))
    global_nav = "".join(nav_parts)
    side = ""
    if project:
        pid = project["project_id"]
        links = [("overview", "/p/" + pid, "项目总览"),
                 ("sources", "/p/" + pid + "/sources", "资料库"),
                 ("documents", "/p/" + pid + "/documents", "文档"),
                 ("review", "/p/" + pid + "/review", "证据审核"),
                 ("evidence-integrity", "/p/" + pid + "/evidence-integrity", "证据定位"),
                 ("knowledge", "/p/" + pid + "/knowledge", "知识卡"),
                 ("analysis", "/p/" + pid + "/analysis", "跨来源分析"),
                 ("graph", "/p/" + pid + "/graph", "知识图谱"),
                 ("findings", "/p/" + pid + "/findings", "研究发现"),
                 ("conflicts", "/p/" + pid + "/conflicts", "冲突"),
                 ("reports", "/p/" + pid + "/reports", "研究报告"),
                 ("tasks", "/p/" + pid + "/tasks", "任务"),
                 ("ai", "/p/" + pid + "/ai", "AI 综合"),
                 ("rights", "/p/" + pid + "/rights", "来源权限"),
                 ("operations", "/p/" + pid + "/operations", "运营")]
        side = "<aside class='sidebar'><p class='kicker'>Project</p><p class='project-code'>%s</p><nav class='project-nav'>%s</nav><div class='side-meta'>UNSHELTERED v1<br>research operations / local workstation</div></aside>" % (
            esc(pid), "".join("<a href='%s'%s>%s</a>" % (href, " aria-current='page'" if project_active == key else "", esc(label)) for key, href, label in links))
    main = "<div class='main'>%s</div>" % body
    shell_body = "<main class='shell%s' id='content'>%s%s</main>" % ('' if side else ' no-sidebar', side, main)
    return ("<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta name='description' content='UNSHELTERED research operations system'>"
            "<title>%s · UNSHELTERED</title><style>%s</style></head><body>"
            "<a class='skip' href='#content'>Skip to content</a>"
            "<header class='site-header'><a class='brand' href='/'>UNSHELTERED<small>research operations / materials, not performance</small></a>"
            "<nav class='global-nav' aria-label='Global'>%s</nav><button class='theme-toggle' id='theme-toggle' type='button'>Dark</button><form class='global-search' method='get' action='/search'><input name='q' placeholder='搜索项目 / 资料 / 证据 / 发现 / 报告' aria-label='Global search'><button class='small'>搜索</button></form></header>%s"
            "<footer class='footer'><span>UNSHELTERED / v1 / local workstation</span><span>evidence → review → synthesis</span></footer>"
            "<div class='cc-overlay' id='command-center' hidden><div class='cc' role='dialog' aria-modal='true' aria-label='Command center'>"
            "<input id='cc-input' placeholder='输入命令或对象名称；Enter 打开' autocomplete='off'>"
            "<div class='cc-list' id='cc-list'>%s</div>"
            "<p class='cc-help'>⌘/Ctrl K 命令 · ⌘/Ctrl P 快速定位 · ⌘/Ctrl / 快捷键 · ↑↓ 选择 · Enter 打开 · Esc 关闭</p>"
            "</div></div><script>%s</script><script>%s</script>"
            "</body></html>") % (esc(title), CSS, global_nav, shell_body, _command_links(), _command_js(), _theme_js())

TITLE_ZH = {
    "Research Dashboard": "研究工作台", "Review queue": "证据审核队列",
    "Cross-source analysis": "跨来源分析", "Source rights": "来源权限",
    "Project graph": "项目知识图谱", "Knowledge cards": "知识卡",
    "Sources": "资料来源", "Documents": "文档", "Reader index": "阅读索引",
    "Evidence ledger": "证据台账", "Evidence Analysis": "证据分析",
    "AI candidates": "AI 候选", "Report models": "报告模型",
    "Report Studio": "报告工作台", "Task Center": "任务中心",
    "Settings": "系统设置", "Monitoring": "系统监控", "Search": "全局搜索",
    "INBOX": "收件箱", "Findings": "研究发现", "Conflicts": "冲突",
    "Reports": "报告", "Evidence Review": "证据审核", "Document Reader": "研究阅读器",
    "Operations": "运营", "Research operations": "研究运营", "Research operations": "研究运营",
    "Project findings": "项目研究发现", "Project tasks": "项目任务",
    "Project AI": "项目 AI", "Project research": "项目研究",
    "Task detail": "任务详情", "Edit report": "编辑报告", "Report version": "报告版本",
    "Report compare": "报告比较", "Impact analysis": "影响分析",
    "Legacy evidence digest": "历史证据摘要", "Legacy report (JSON)": "历史报告（JSON）",
    "Semantic index": "语义索引", "Retrieval → Evidence Review": "检索 → 证据审核",
    "Locator completeness": "定位完整性", "Source Library": "资料来源库",
    "PDF / Text Reader": "PDF / 文本阅读器", "Evidence": "证据",
    "Knowledge": "知识卡", "Research": "研究", "Reports": "报告",
}
EYEBROW_ZH = {
    "Portfolio": "项目组合", "Project Workspace": "项目工作区",
    "Document Reader": "研究阅读器", "Evidence Review": "证据审核",
    "Evidence Analysis": "证据分析", "Source Library": "资料来源库",
    "Retrieval": "检索", "Evidence Integrity": "证据定位完整性",
    "Task Center": "任务中心", "System": "系统", "Source rights": "来源权限",
    "Knowledge relations": "知识关系", "Report Studio": "报告工作台",
    "Report version": "报告版本", "Finding": "研究发现", "Report": "报告",
    "Document reader": "研究阅读器",
}

def page_head(eyebrow: str, title: str, lede: str = "") -> str:
    return "<div class='page-head'><div class='eyebrow'>%s</div><h1>%s</h1>%s</div>" % (
        esc(EYEBROW_ZH.get(eyebrow, eyebrow)), esc(TITLE_ZH.get(title, title)),
        "<p class='lede'>%s</p>" % esc(lede) if lede else "")

def empty(text: str, action: str = "") -> str:
    return "<div class='empty'>%s%s</div>" % (esc(text), action)

def metric(label: str, value: Any, note: str = "") -> str:
    return "<div class='panel'><div class='meta'>%s</div><div class='metric'>%s</div>%s</div>" % (
        esc(label), esc(value), "<div class='meta'>%s</div>" % esc(note) if note else "")
