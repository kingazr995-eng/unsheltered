"""UNSHELTERED UI-1 设计系统与页面壳（标准库 HTML/CSS，无外部依赖）。"""
from __future__ import annotations

import html
from html.parser import HTMLParser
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


LABEL_ZH = {
    "Skip to content": "跳到正文", "research operations / materials, not performance": "研究工作台 / 材料优先，不做表演",
    "Dark": "深色", "Light": "浅色", "Product modules": "产品模块",
    "Research Dashboard": "研究工作台", "Projects": "项目", "Project": "项目",
    "projects": "项目", "sources": "资料", "documents": "文档", "evidence": "证据",
    "pending review": "待审核", "accepted": "已接受", "rejected": "已拒绝",
    "reviewing": "审核中", "pending": "待处理", "draft": "草稿",
    "confirmed": "已确认", "needs evidence": "需要证据", "needs_revision": "需修订",
    "queued": "排队中", "running": "执行中", "succeeded": "成功", "failed": "失败",
    "canceled": "已取消", "needs_review": "需要复核", "partial": "部分完成",
    "Name": "名称", "Research question": "研究问题", "Goals": "目标", "Scope": "范围",
    "Method": "方法", "New project": "新建项目", "Create research project": "创建研究项目",
    "Question": "问题", "Created": "创建于", "updated": "更新于", "NEXT ACTION": "下一步",
    "Open": "打开", "open": "打开", "Open reader": "打开阅读器", "Reader": "阅读器",
    "Source": "来源", "Sources": "资料来源", "Document": "文档", "Documents": "文档",
    "ID": "编号", "Kind": "类型", "Parse": "解析", "Status": "状态", "Type": "类型",
    "Title": "标题", "File": "文件", "Version": "版本", "Action": "操作",
    "Report": "报告", "Reports": "报告", "Findings": "研究发现", "Finding": "研究发现",
    "Statement": "陈述", "Evidence": "证据", "Reviewer": "审核人", "Evidence Review": "证据审核",
    "Research synthesis": "研究综合", "AI Synthesis": "AI 综合", "AI Gateway": "AI 记录",
    "Task Center": "任务中心", "Task": "任务", "Attempts": "尝试次数", "Error": "错误",
    "Registered sources": "已登记来源", "Ingest source": "登记资料来源",
    "Source Library": "资料来源库", "Read": "阅读", "Reader index": "阅读索引",
    "Search": "全局搜索", "Chunk": "文本块", "Chunks": "文本块", "Knowledge": "知识卡",
    "Learn more": "了解更多", "Create report": "创建报告", "Create report": "创建报告",
    "Run real synthesis": "运行真实综合", "Queue for worker": "加入后台队列",
    "Reason": "原因", "Decision": "决定", "Revise Evidence": "修订证据",
    "Create revision": "创建修订", "Record review": "记录审核", "Review history": "审核历史",
    "Source file": "来源文件", "Parser": "解析器", "Start parse (synchronous)": "开始解析（同步）",
    "No task records.": "没有任务记录。", "No documents. Parse a source first.": "没有文档，请先解析资料。",
    "No projects yet.": "还没有项目。", "No sources.": "没有来源。", "No Evidence.": "没有证据。",
    "No chunk hit.": "没有文本块命中。", "No knowledge hit.": "没有知识卡命中。",
    "No source hit.": "没有来源命中。", "No project/document hit.": "没有项目或文档命中。",
    "No object hit.": "没有对象命中。", "No readable document.": "没有可读文档。",
    "Currently no source.": "当前没有来源。", "Open original PDF": "打开原始 PDF",
    "Evidence library": "证据库", "DOCUMENT / CHUNKS": "文档 / 文本块",
    "CHUNKS / PAGE": "文本块 / 页", "Current chunk": "当前文本块",
    "Document Evidence": "文档证据", "Create Evidence": "创建证据",
    "Create Evidence candidate": "创建证据候选", "Clear": "清除", "Fit width": "适合宽度",
    "Fit page": "适合页面", "Next": "下一个", "Previous": "上一个",
    "Dark": "深色", "Light": "浅色", "AI": "AI", "PDF": "PDF",
    "Project graph": "项目知识图谱", "Knowledge relations": "知识关系",
    "Source rights": "来源权限", "Evidence Integrity": "证据定位完整性",
    "Evidence Analysis": "证据分析", "Cross-source analysis": "跨来源分析",
    "AI candidates": "AI 候选", "Report models": "报告模型", "Report Studio": "报告工作台",
    "Task detail": "任务详情", "Edit report": "编辑报告", "Report version": "报告版本",
    "Report compare": "报告比较", "Impact analysis": "影响分析",
    "Legacy evidence digest": "历史证据摘要", "Legacy report (JSON)": "历史报告（JSON）",
    "Semantic index": "语义索引", "Retrieval": "检索", "Locator": "定位",
    "Open reader": "打开阅读器", "No chunks": "没有文本块", "No chunks.": "没有文本块。",
    "No model calls.": "没有模型调用。", "No pending evidence.": "没有待审核证据。",
    "Queue empty.": "队列为空。", "Project findings": "项目研究发现",
    "Project tasks": "项目任务", "Project AI": "项目 AI", "Project research": "项目研究",
    "Research brief": "研究简报", "Operations": "运营", "Research operations": "研究运营",
    "Claims": "主张", "History": "历史", "Side": "立场", "From": "从", "To": "到",
    "Resolution": "处理", "At": "时间", "Add evidence": "添加证据", "Resolve": "裁决",
    "Reopen": "重新打开", "Record adjudication": "记录裁决",
    "No evidence linked.": "没有关联证据。", "No history.": "没有历史。",
    "No formal report.": "没有正式报告。", "No legacy report versions.": "没有历史报告版本。",
    "Generate from confirmed findings": "从已确认研究发现生成",
    "Generate new formal version": "生成新的正式版本",
    "Create version (manual)": "创建版本（手工）",
    "Save new version": "保存新版本", "Versions": "版本",
    "Affected paragraphs": "受影响段落", "stale": "已过期",
    "Current version": "当前版本", "Updated": "更新时间",
    "Create report": "创建报告", "Create version": "创建版本",
    "Project tasks": "项目任务", "Task detail": "任务详情",
    "Evidence library": "证据库", "Open original PDF": "打开原始 PDF",
    "No task records.": "没有任务记录。", "No model calls.": "没有模型调用。",
    "No pending evidence.": "没有待审核证据。", "Queue empty.": "队列为空。",
    "No chunks.": "没有文本块。", "No documents. Parse a source first.": "没有文档，请先解析资料。",
    "No readable document.": "没有可读文档。", "Current type: ": "当前类型：",
    "Chunk hits / ": "文本块命中 / ", "Knowledge hits / ": "知识卡命中 / ",
}
LABEL_ZH.update({
    "pending_review": "待审核", "evidence_lead": "证据线索", "verified_fact": "已验证事实",
    "research_hypothesis": "研究假设", "inference": "推断", "unknown": "未知",
    "single_source": "单一来源", "period": "期间", "primary": "一手来源",
    "direct_quote": "直接引用", "report": "报告", "book": "书籍", "paper": "论文",
    "parsed": "已解析", "external_ai_processing_allowed": "允许外部 AI",
    "external_publish_allowed": "允许对外发布", "processing_allowed": "允许处理",
    "Chunk hits / ": "文本块命中 / ", "Knowledge hits / ": "知识卡命中 / ",
    "reviewer ": "审核人 ", "条 · reviewer": "条 · 审核人",
    "Created ": "创建于 ", "updated ": "更新于 ",
    "Current type: ": "当前类型：", "当前类型：project": "当前类型：项目",
    "Chunk hits": "文本块命中", "Knowledge hits": "知识卡命中",
})
LABEL_ZH.update({
    "Recent activity": "最近活动", "When": "时间", "Actor": "操作者",
    "New Finding": "新建研究发现", "Accepted Evidence (optional)": "已接受证据（可选）",
    "New project": "新建项目", "Source Library →": "资料来源库 →",
    "Reader index →": "阅读索引 →", "Analysis →": "分析 →", "0 unresolved": "0 个未解决",
    "status": "状态", "review queue": "审核队列", "conflicts": "冲突",
    "formal reports": "正式报告", "pages": "页", "page": "页",
    "Language": "语言", "Year": "年份", "Page count (book only)": "页数（仅书籍）",
    "Parse now": "立即解析", "yes": "是", "no": "否", "Ingest and parse": "登记并解析",
    "A1 Project-Source binding": "A1 项目—来源绑定",
    "Preview backfill (dry run)": "预览回填（试运行）",
    "Existing ingest/parse services. No OCR for scanned files.": "使用现有登记/解析服务；扫描件不走 OCR。",
    "application/pdf": "PDF 文件", "task_runs": "任务记录", "local:researcher": "本地研究人员",
    "Backfill 只处理项目 JSON 中已有 source_id 的条目；dry-run 不写数据库。": "回填只处理项目 JSON 中已有 source_id 的条目；试运行不写数据库。",
    "Parse and failure policy": "解析与失败策略",
    "Create parse task": "创建解析任务", "Create report": "创建报告",
    "Legacy JSON reports": "历史 JSON 报告", "Preview / import legacy reports": "预览 / 导入历史报告",
    "dry run": "试运行", "Open legacy evidence digest →": "打开历史证据摘要 →",
    "Rights": "权限", "External AI": "外部 AI", "Report title": "报告标题",
    "Request": "请求", "Model": "模型", "Tokens": "Token", "USD": "美元", "Price": "价格",
    "Synthesis": "综合", "Report models": "报告模型", "Report Studio": "报告工作台",
    "Current type: ": "当前类型：", "当前类型：project": "当前类型：项目",
    "Text": "文本", "Code": "编号", "Review": "审核", "research": "研究",
    "findings": "研究发现", "other": "其他", "extract": "提取", "parse": "解析",
    "fact": "事实", "ai_extracted": "AI 提取", "owner": "所有者",
    "external AI allowed": "允许外部 AI", "external_ai_processing_allowed": "允许外部 AI",
    "research operations / local workstation": "研究工作台 / 本地工作站",
    "evidence → review → synthesis": "证据 → 审核 → 综合",
    "research operations / materials, not performance": "研究工作台 / 材料优先，不做表演",
    "Project metadata is stored as JSON; sources/evidence remain in the existing database.": "项目元数据保存在 JSON；来源与证据仍保存在现有数据库。",
    "Legacy is imported into the formal model explicitly; original JSON files are never modified.": "历史报告通过显式操作导入正式模型；原始 JSON 文件永不修改。",
    "Project": "项目", "Source / Rights": "来源 / 权限", "Evidence 台账": "证据台账",
})
LABEL_ZH.update({
    "01 / INBOX": "01 / 收件箱", "02 / SOURCES": "02 / 资料来源",
    "03 / DOCUMENTS": "03 / 文档", "04 / READER": "04 / 阅读器",
    "04b / SEARCH": "04b / 检索", "05 / EVIDENCE": "05 / 证据",
    "06 / KNOWLEDGE": "06 / 知识卡", "07 / RESEARCH": "07 / 研究",
    "08 / FINDINGS": "08 / 研究发现", "09 / CONFLICTS": "09 / 冲突",
    "10 / REPORTS": "10 / 报告", "11 / TASKS": "11 / 任务",
    "12 / AI GATEWAY": "12 / AI 记录", "13 / TOOLS": "13 / 工具",
    "14 / SETTINGS": "14 / 设置", "15 / SYSTEM": "15 / 系统",
    "Conflicts": "冲突", "Formal reports": "正式报告", "Formal reports →": "正式报告 →",
    "Legacy digest": "历史摘要", "Edit project metadata": "编辑项目元数据",
    "Save metadata": "保存元数据", "Archive project": "归档项目",
    "Non-destructive; data and reports remain.": "非破坏性操作；数据与报告保留。",
    "Recent project activity": "最近项目活动", "project.status": "项目状态",
    "web": "网页", "project.evidence.meta": "项目证据元数据",
    "Apply binding for registered sources": "为已登记来源应用绑定",
    "Parse failures are recorded on the source row; a source with no document cannot be read or reviewed. Re-parse is available through the existing service.": "解析失败会记录在来源行；没有文档的来源不能阅读或审核。可通过现有服务重新解析。",
    "OCR an image-only PDF": "对纯图片 PDF 做 OCR",
    "Source file ID": "来源文件编号", "Run macOS Vision OCR": "运行 macOS Vision OCR",
    "Uses the local macOS Vision framework and PyMuPDF rasterization; no OCR model is downloaded. Page/chunk records enter the same review chain.": "使用本机 macOS Vision 框架与 PyMuPDF 光栅化；不下载 OCR 模型。页/文本块进入同一审核链。",
    "No background scheduler is installed; this action runs in the request and writes task_runs.": "未安装后台调度器；此操作在请求内执行并写入 task_runs。",
    "news": "新闻", "data": "数据", "interview": "访谈",
    "Formal report(s)": "正式报告", "legacy version(s)": "历史版本",
    "Report / Version": "报告 / 版本", "ReportVersion": "报告版本",
    "Section": "章节", "Paragraph": "段落", "Legacy JSON reports": "历史 JSON 报告",
    "Preview / import legacy reports": "预览 / 导入历史报告",
    "dry run": "试运行", "Open legacy evidence digest →": "打开历史证据摘要 →",
    "AI Synthesis": "AI 综合", "AI 记录": "AI 记录", "External AI": "外部 AI",
    "Model:": "模型：", "Queue only creates a durable queued task; the local worker claims it atomically. It does not call AI until claimed.": "加入队列只创建持久任务；本地 Worker 原子领取后才调用 AI。",
    "New Synthesis": "新建综合", "选择输入 Findings": "选择输入研究发现",
    "Report title": "报告标题", "Request": "请求", "Model": "模型",
    "Tokens": "Token", "Price": "价格", "Status": "状态", "Created": "创建时间",
    "Formal reports →": "正式报告 →", "Legacy digest": "历史摘要",
})
LABEL_ZH.update({
    "UNSHELTERED / v1 / local workstation": "UNSHELTERED / v1 / 本地工作站",
    "local workstation": "本地工作站", "stage2": "第二阶段", "stage1c": "第一阶段C",
    "stage2-reviewer": "第二阶段审核人", "project.source.added": "项目来源已添加",
    "stage1c-reviewed": "第一阶段C已审核", "application/pdf": "PDF 文件",
    "research": "研究", "findings": "研究发现", "other": "其他",
    "Evidence": "证据", "Report": "报告", "Finding": "研究发现", "Source": "来源",
    "Chunk": "文本块", "Knowledge": "知识卡", "Reader": "阅读器",
    "Gateway": "网关", "Rights Guard": "权限守卫", "Token": "Token",
    "draft": "草稿", "accepted": "已接受", "confirmed": "已确认",
    "Report Version": "报告版本", "ReportVersion": "报告版本",
    "Section": "章节", "Paragraph": "段落", "Formal reports": "正式报告",
    "Open": "打开", "No background scheduler is installed; this action runs in the request and writes task_runs.": "未安装后台调度器；此操作在请求内执行并写入 task_runs。",
    "Parse failures are recorded on the source row; a source with no document cannot be read or reviewed. Re-parse is available through the existing service.": "解析失败会记录在来源行；没有文档的来源不能阅读或审核。可通过现有服务重新解析。",
    "Uses the local macOS Vision framework and PyMuPDF rasterization; no OCR model is downloaded. Page/chunk records enter the same review chain.": "使用本机 macOS Vision 框架与 PyMuPDF 光栅化；不下载 OCR 模型。页/文本块进入同一审核链。",
    "AI Synthesis": "AI 综合", "New Synthesis": "新建综合",
})
LABEL_ZH.update({
    "Parse and failure policy": "解析与失败策略",
    "Parse failures are recorded on the source row; a source with no document cannot be read or reviewed. Re-parse is available through the existing parse service, not through an auto-retry loop.": "解析失败会记录在来源行；没有文档的来源不能阅读或审核。重新解析通过现有解析服务执行，不自动重试。",
    "A1 Project-Source binding": "A1 项目—来源绑定",
    "Apply binding for registered sources": "为已登记来源应用绑定",
    "OCR an image-only PDF": "对纯图片 PDF 做 OCR",
    "Source file ID": "来源文件编号",
    "Run macOS Vision OCR": "运行 macOS Vision OCR",
    "Uses the local macOS Vision framework and PyMuPDF rasterization; no OCR model is downloaded. Page/chunk records enter the existing Document model.": "使用本机 macOS Vision 框架与 PyMuPDF 光栅化；不下载 OCR 模型。页/文本块进入现有文档模型。",
    "Start parse (synchronous)": "开始解析（同步）",
    "No background scheduler is installed; this action runs in the request and writes task_runs.": "未安装后台调度器；此操作在请求内执行并写入 task_runs。",
    "Formal reports": "正式报告", "Legacy digest": "历史摘要",
    "reader": "阅读器", "evidence": "证据", "source": "来源",
})
LABEL_ZH.update({
    "Source Library": "资料来源库", "Source Library · UNSHELTERED": "资料来源库 · UNSHELTERED",
    "Findings · UNSHELTERED": "研究发现 · UNSHELTERED",
    "Research Dashboard · UNSHELTERED": "研究工作台 · UNSHELTERED",
    "Reports · UNSHELTERED": "报告 · UNSHELTERED",
    "Evidence Review · UNSHELTERED": "证据审核 · UNSHELTERED",
    "Backfill 只处理项目 JSON 中已有 source_id 的条目；dry-run 不写数据库。": "回填只处理项目 JSON 中已有 source_id 的条目；试运行不写数据库。",
    "Backfill 只处理项目 JSON 中已有 source_id 的条目；dry-run 不写数据库。 ": "回填只处理项目 JSON 中已有 source_id 的条目；试运行不写数据库。",
    "Document": "文档", "task_runs": "任务记录", "pymupdf": "PyMuPDF",
    "pdfplumber": "pdfplumber", "application/pdf": "PDF 文件",
    "Research": "研究", "Sources": "资料来源", "Documents": "文档",
    "Formal reports": "正式报告", "Legacy digest": "历史摘要",
    "Report models": "报告模型", "Report Studio": "报告工作台",
    "AI Synthesis": "AI 综合", "AI Gateway": "AI 记录",
    "No background scheduler is installed; this action runs in the request and writes task_runs.": "未安装后台调度器；此操作在请求内执行并写入任务记录。",
})
LABEL_ZH.update({
    "Report models": "报告模型", "Report models · UNSHELTERED": "报告模型 · UNSHELTERED",
    "正式 Report → ReportVersion → Section → Paragraph；版本不可覆盖。": "正式报告 → 报告版本 → 章节 → 段落；版本不可覆盖。",
    "只使用 confirmed Finding 中 accepted Evidence；真实调用经 Gateway、预算和 Rights Guard。": "只使用已确认研究发现中的已接受证据；真实调用经网关、预算和权限守卫。",
    "2 个 Finding · 2 个独立 Source。只提交勾选的 Finding。": "2 个研究发现 · 2 个独立来源。只提交勾选的研究发现。",
    "AI 输出只生成 draft Report Version，不会发布、不会改写 Evidence/Finding。": "AI 输出只生成草稿报告版本，不会发布、不会改写证据或研究发现。",
    "Model: 以模型调用账本/Gateway 实际记录为准；本页不伪造 Token 或费用。": "模型：以模型调用账本/网关实际记录为准；本页不伪造 Token 或费用。",
    "使用本机 macOS Vision 框架与 PyMuPDF 光栅化；不下载 OCR 模型。页/文本块进入现有 Document 模型。": "使用本机 macOS Vision 框架与 PyMuPDF 光栅化；不下载 OCR 模型。页/文本块进入现有文档模型。",
    "一个本地研究工作台：项目、材料、Evidence 审核、冲突和报告版本在同一处可见。": "一个本地研究工作台：项目、材料、证据审核、冲突和报告版本在同一处可见。",
    "Finding 是研究判断，不是 Evidence；确认必须由人工完成并通过 Q1–Q10 质量守卫。": "研究发现是研究判断，不是证据；确认必须由人工完成并通过 Q1–Q10 质量守卫。",
    "2 个 Finding · 2 个独立 Source。只提交勾选的 Finding。": "2 个研究发现 · 2 个独立来源。只提交勾选的研究发现。",
    "Model:": "模型：", "Report / Version": "报告 / 版本",
    "原始 PDF / 文本": "原始 PDF / 文本", "Source / Rights": "来源 / 权限",
    "Evidence 台账": "证据台账", "task_runs": "任务记录",
    "正式 报告": "正式报告", "报告 models": "报告模型",
})
LABEL_ZH.update({
    "审核或修订待处理的 Evidence": "审核或修订待处理的证据",
    "local:researcher": "本地研究人员",
})








def _zh_text(text):
    if not text.strip():
        return text
    lead = text[:len(text) - len(text.lstrip())]
    tail = text[len(text.rstrip()):]
    core = text.strip()
    if core in LABEL_ZH:
        core = LABEL_ZH[core]
    else:
        for a, b in (("条 · reviewer", "条 · 审核人"),
                     ("Chunk hits / ", "文本块命中 / "), ("Knowledge hits / ", "知识卡命中 / "),
                     ("当前类型：project", "当前类型：项目"), ("Created ", "创建于 "),
                     ("updated ", "更新于 "), ("reviewer ", "审核人 "),
                     (" pages", " 页"), (" page", " 页"),
                     ("open reader", "打开阅读器"), ("Project metadata", "项目元数据"),
                     ("formal report(s)", "正式报告"), ("legacy version(s)", "历史版本"),
                     ("Formal reports", "正式报告"), ("Legacy digest", "历史摘要"),
                     ("正式 Report →", "正式报告 →"), ("ReportVersion", "报告版本"),
                     ("Section", "章节"), ("Paragraph", "段落"),
                     ("Model: ", "模型："), ("draft Report Version", "草稿报告版本"),
                     ("application/pdf", "PDF 文件"), ("task_runs", "任务记录")):
            core = core.replace(a, b)
        # localized document titles keep the product brand at the end
        if core.endswith(" · UNSHELTERED"):
            prefix = core[:-len(" · UNSHELTERED")]
            prefix = LABEL_ZH.get(prefix, prefix)
            core = prefix + " · UNSHELTERED"
    return lead + core + tail

class _ZhParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False); self.out=[]; self.skip=0
    def handle_starttag(self, tag, attrs):
        self.out.append(self.get_starttag_text())
        if tag in ("script", "style", "pre", "textarea"): self.skip += 1
    def handle_startendtag(self, tag, attrs):
        self.out.append(self.get_starttag_text())
    def handle_endtag(self, tag):
        if tag in ("script", "style", "pre", "textarea"): self.skip = max(0, self.skip - 1)
        self.out.append("</%s>" % tag)
    def handle_data(self, data): self.out.append(data if self.skip else _zh_text(data))
    def handle_entityref(self, name): self.out.append("&%s;" % name)
    def handle_charref(self, name): self.out.append("&#%s;" % name)
    def handle_comment(self, data): self.out.append("<!--%s-->" % data)
    def handle_decl(self, decl): self.out.append("<!%s>" % decl)

def localize_html(value: str) -> str:
    try:
        p = _ZhParser(); p.feed(value); p.close(); return "".join(p.out)
    except Exception:
        return value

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
    return localize_html(("<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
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
            "</body></html>") % (esc(title), CSS, global_nav, shell_body, _command_links(), _command_js(), _theme_js()))

TITLE_ZH = {
    "Research Dashboard": "研究工作台", "Review queue": "证据审核队列",
    "审核或修订待处理的 Evidence": "审核或修订待处理的证据",
    "local:researcher": "本地研究人员", "UNSHELTERED v1": "UNSHELTERED v1",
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
