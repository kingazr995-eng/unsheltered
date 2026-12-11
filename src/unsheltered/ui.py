"""UNSHELTERED UI-1 设计系统与页面壳（标准库 HTML/CSS，无外部依赖）。"""
from __future__ import annotations

import html
from html.parser import HTMLParser
from typing import Any, Dict, Optional

CSS = r""":root{
  --graphite:#191919; --concrete:#555653; --paper:#f0efea;
  --oxide:#b65332; --ochre:#d6ad43; --patina:#526b54;
  --bg:var(--paper); --surface:#f7f6f2; --surface-2:#e7e4dc;
  --ink:#191919; --muted:#6f6c64; --line:#c9c6bc; --line-strong:#191919;
  --signal:var(--oxide); --ok:var(--patina); --warn:#9a711d;
  --radius:2px; --grid:4px; --max:1600px;
  --sans:"IBM Plex Sans","Noto Sans SC","PingFang SC","Helvetica Neue",Arial,sans-serif;
  --mono:"IBM Plex Mono","SFMono-Regular",Menlo,Consolas,monospace;
  --serif:"Iowan Old Style","Songti SC","Noto Serif SC",Georgia,serif;
  --rail:232px; --topbar:64px;
}
[data-theme="dark"]{
  --graphite:#f0efea; --concrete:#a5a19a; --paper:#121212;
  --oxide:#d16a4a; --ochre:#e1bd58; --patina:#7f9b7b;
  --bg:#121212; --surface:#191919; --surface-2:#222220;
  --ink:#f0efea; --muted:#a5a19a; --line:#3a3a38; --line-strong:#f0efea;
  --signal:var(--oxide); --ok:var(--patina); --warn:var(--ochre);
}
*{box-sizing:border-box}
html{background:var(--bg);color-scheme:light}
[data-theme="dark"]{color-scheme:dark}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 var(--sans);font-feature-settings:"ss01" 1,"cv11" 1}
::selection{background:var(--oxide);color:#fff}
a{color:var(--ink);text-decoration:none;border-bottom:1px solid transparent}
a:hover{border-bottom-color:var(--oxide);color:var(--oxide)}
.mono{font-family:var(--mono)} .serif{font-family:var(--serif)}
.skip{position:absolute;left:-9999px;top:0;z-index:999;background:var(--ink);color:var(--bg);padding:8px 12px}
.skip:focus{left:8px}
/* ---------- desktop shell ---------- */
.app-shell{display:grid;grid-template-columns:var(--rail) minmax(0,1fr);min-height:100vh}
.rail{position:sticky;top:0;height:100vh;display:flex;flex-direction:column;background:var(--surface);border-right:1px solid var(--line);overflow:hidden}
.rail-head{padding:22px 18px 18px;border-bottom:1px solid var(--line);display:flex;gap:12px;align-items:center}
.brand-mark{width:28px;height:28px;display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:3px;flex:0 0 auto}
.brand-mark i{display:block;background:var(--ink)}
.brand-mark i:nth-child(2){background:var(--oxide)}
.brand-mark i:nth-child(3){background:var(--ochre)}
.brand{font-family:var(--sans);font-size:15px;font-weight:700;letter-spacing:.1em;line-height:1;text-transform:uppercase;border:0}
.brand small{display:block;margin-top:5px;font:9px/1.3 var(--mono);letter-spacing:.08em;color:var(--muted);text-transform:uppercase}
.rail-scroll{overflow:auto;padding:16px 10px;flex:1}
.rail-label{font:9px/1.3 var(--mono);letter-spacing:.16em;color:var(--muted);text-transform:uppercase;padding:12px 10px 6px}
.rail-nav{display:grid;gap:2px}
.rail-nav a{display:flex;align-items:center;gap:10px;padding:8px 10px;border:1px solid transparent;border-bottom:0;border-radius:var(--radius);font-size:12px;line-height:1.25;letter-spacing:.02em}
.rail-nav a:hover{background:var(--surface-2);border-color:var(--line)}
.rail-nav a[aria-current=page]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.rail-nav a[aria-current=page] .icon{stroke:var(--bg)}
.icon{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linecap:square;stroke-linejoin:miter;flex:0 0 auto}
.rail-group{border-top:1px solid var(--line);margin-top:14px;padding-top:6px}
.rail-group summary{list-style:none;cursor:pointer;display:flex;justify-content:space-between;align-items:center;padding:8px 10px;font:10px/1.3 var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.rail-group summary::-webkit-details-marker{display:none}
.rail-group summary:after{content:"+";font-size:13px}
.rail-group[open] summary:after{content:"−"}
.rail-sub{display:grid;gap:1px;padding:2px 0 6px 10px}
.rail-sub a{padding:6px 10px;font-size:11px;color:var(--concrete);border:0}
.rail-sub a:hover{color:var(--ink);background:var(--surface-2)}
.project-context{border-top:1px solid var(--line);margin-top:14px;padding-top:12px}
.project-code{font:10px/1.4 var(--mono);color:var(--muted);word-break:break-all;padding:0 10px 8px}
.project-nav{display:grid;grid-template-columns:1fr 1fr;gap:1px}
.project-nav a{padding:6px 10px;font:11px/1.35 var(--mono);color:var(--concrete);border-left:2px solid transparent}
.project-nav a:hover{color:var(--ink);background:var(--surface-2)}
.project-nav a[aria-current=page]{color:var(--ink);border-left-color:var(--oxide);font-weight:600;background:var(--surface-2)}
.rail-foot{padding:14px 18px;border-top:1px solid var(--line);font:9px/1.6 var(--mono);letter-spacing:.06em;color:var(--muted);text-transform:uppercase}
.rail-foot .dot{display:inline-block;width:6px;height:6px;background:var(--patina);margin-right:6px;border-radius:50%}
.workspace{min-width:0;display:flex;flex-direction:column}
.topbar{height:var(--topbar);display:grid;grid-template-columns:minmax(0,1fr) minmax(220px,380px) auto;align-items:center;gap:20px;padding:0 28px;border-bottom:1px solid var(--line);background:color-mix(in srgb,var(--bg) 92%,transparent);position:sticky;top:0;z-index:30;backdrop-filter:blur(6px)}
.crumb{font:10px/1.4 var(--mono);letter-spacing:.08em;color:var(--muted);text-transform:uppercase;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.crumb b{color:var(--ink);font-weight:600}
.top-actions{display:flex;align-items:center;gap:8px;justify-self:end}
.top-kbd{border:1px solid var(--line);background:var(--surface);color:var(--muted);font:10px/1 var(--mono);padding:7px 9px;border-radius:var(--radius);cursor:pointer}
.top-kbd:hover{border-color:var(--ink);color:var(--ink)}
.theme-toggle{border:1px solid var(--line);background:transparent;color:var(--muted);font:10px/1 var(--mono);padding:8px 9px;cursor:pointer;border-radius:var(--radius);text-transform:uppercase;letter-spacing:.06em}
.theme-toggle:hover{border-color:var(--ink);color:var(--ink)}
.global-search{display:flex;align-items:center;gap:4px;min-width:0}
.global-search input{min-width:0;width:100%;margin:0;border:1px solid var(--line);background:transparent;color:var(--ink);font:12px/1.4 var(--sans);padding:9px 10px;border-radius:var(--radius)}
.global-search button{border:1px solid var(--ink);background:var(--ink);color:var(--bg);padding:9px 12px;font:10px/1 var(--mono);border-radius:var(--radius)}
.page-main{width:100%;max-width:var(--max);margin:0 auto;padding:34px 34px 80px;min-width:0}
.page-main.no-rail{padding-left:34px}
/* ---------- pages ---------- */
.page-head{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:end;gap:20px;padding:0 0 18px;margin:0 0 24px;border-bottom:1px solid var(--line)}
.page-head .eyebrow{font:10px/1.2 var(--mono);letter-spacing:.16em;color:var(--oxide);text-transform:uppercase;margin:0 0 10px}
h1{font:600 clamp(30px,3.2vw,54px)/.98 var(--sans);letter-spacing:-.045em;margin:0 0 12px;max-width:24ch;text-transform:uppercase}
.page-head .lede{font-size:14px;line-height:1.55;max-width:72ch;color:var(--muted);margin:0}
h2{font:600 16px/1.2 var(--sans);letter-spacing:.02em;margin:32px 0 14px;padding:0 0 8px;border-bottom:1px solid var(--line);text-transform:uppercase}
h3{font:600 13px/1.3 var(--sans);letter-spacing:.02em;margin:16px 0 8px;text-transform:uppercase}
p{margin:0 0 12px}
.meta{font:10px/1.5 var(--mono);color:var(--muted);letter-spacing:.02em}
.grid{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:16px;align-items:start}
.col-3{grid-column:span 3}.col-4{grid-column:span 4}.col-5{grid-column:span 5}.col-6{grid-column:span 6}.col-7{grid-column:span 7}.col-8{grid-column:span 8}.col-12{grid-column:span 12}
.panel{background:var(--surface);border:1px solid var(--line);padding:18px;min-width:0;overflow-x:auto;border-radius:var(--radius)}
.panel.tight{padding:12px}.panel.ink{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.panel.ink h2,.panel.ink a,.panel.ink .button{color:var(--bg);border-color:var(--bg)}
.panel.ink .meta{color:color-mix(in srgb,var(--bg) 65%,transparent)}
.status-strip{display:flex;flex-wrap:wrap;gap:0;border-top:1px solid var(--line);border-bottom:1px solid var(--line);margin:0 0 24px}
.status-strip .item{padding:12px 18px 12px 0;margin-right:18px;border-right:1px solid var(--line);min-width:96px}
.status-strip .item:last-child{border-right:0}
.status-strip .n{font:600 22px/1 var(--mono);letter-spacing:-.04em}
.status-strip .l{font:9px/1.4 var(--mono);color:var(--muted);text-transform:uppercase;letter-spacing:.08em;margin-top:5px}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 16px}
.button,button{display:inline-block;font:600 10px/1.1 var(--mono);letter-spacing:.06em;text-transform:uppercase;border:1px solid var(--ink);background:var(--ink);color:var(--bg);padding:10px 13px;cursor:pointer;border-radius:var(--radius)}
.button:hover,button:hover{background:var(--oxide);border-color:var(--oxide);color:#fff}
.button.alt{background:transparent;color:var(--ink);border-color:var(--line)}
.button.alt:hover{background:var(--surface-2);border-color:var(--ink);color:var(--ink)}
.button.ghost,button.ghost{background:transparent;color:var(--muted);border-color:var(--line)}
.button.small,button.small{font-size:9px;padding:7px 9px}
button:disabled,.button:disabled{opacity:.45;cursor:not-allowed}
input,textarea,select{display:block;width:100%;margin:5px 0 12px;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:var(--radius);font:13px/1.4 var(--sans);padding:9px 10px}
input:focus,textarea:focus,select:focus{outline:1px solid var(--oxide);border-color:var(--oxide)}
input::placeholder,textarea::placeholder{color:var(--muted)}
label{display:block;font:9px/1.3 var(--mono);color:var(--muted);letter-spacing:.08em;text-transform:uppercase;margin:0}
label.check{display:flex;align-items:center;gap:7px;text-transform:none;font:12px/1.4 var(--sans);letter-spacing:0;color:var(--ink)}
label.check input{width:auto;margin:0}
.form-row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
table{width:100%;border-collapse:collapse;font-size:12px;border-top:1px solid var(--line)}
th{text-align:left;vertical-align:bottom;padding:9px 8px;border-bottom:1px solid var(--line-strong);font:9px/1.2 var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
td{padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top}
tbody tr:hover{background:var(--surface-2)}
.tag{display:inline-block;border:1px solid var(--line);padding:2px 6px;font:9px/1.3 var(--mono);letter-spacing:.04em;background:transparent;margin:1px 4px 1px 0;white-space:nowrap;text-transform:uppercase;border-radius:1px}
.tag.ok{border-color:var(--patina);color:var(--patina)}.tag.pending{border-color:var(--ochre);color:#7b5b13}.tag.bad{border-color:var(--oxide);color:var(--oxide)}
[data-theme="dark"] .tag.pending{color:var(--ochre)}
.notice{border-left:2px solid var(--oxide);background:var(--surface);padding:12px 14px;margin:0 0 16px;font-size:12px}
.notice.warn{border-left-color:var(--ochre)}
.notice strong{font-weight:600}
.empty{border:1px dashed var(--line);padding:28px;text-align:center;color:var(--muted);font:12px/1.6 var(--sans)}
.metric{border-top:1px solid var(--line);padding-top:10px}
.metric .n{font:600 28px/1 var(--mono)}
.metric .l{font:9px/1.3 var(--mono);color:var(--muted);text-transform:uppercase}
/* ---------- workspace home ---------- */
.workspace-hero{display:grid;grid-template-columns:minmax(0,8fr) minmax(260px,4fr);gap:0;border-bottom:1px solid var(--line);margin:0 0 12px}
.workspace-hero .lead{padding:0 28px 28px 0;border-right:1px solid var(--line)}
.workspace-hero .side{padding:0 0 28px 28px}
.workspace-hero .display{font:600 clamp(44px,6vw,96px)/.9 var(--sans);letter-spacing:-.07em;text-transform:uppercase;margin:0 0 16px;max-width:9ch}
.workspace-hero .display em{font-family:var(--serif);font-weight:400;text-transform:none}
.home-projects{display:grid;gap:0;border-top:1px solid var(--line)}
.home-project{display:grid;grid-template-columns:90px minmax(0,1fr) auto;gap:16px;align-items:start;padding:16px 0;border-bottom:1px solid var(--line)}
.home-project .code{font:10px/1.4 var(--mono);color:var(--muted);word-break:break-all}
.home-project h3{margin:0 0 4px;font-size:16px;text-transform:none;letter-spacing:-.01em}
.home-project .stats{display:flex;gap:14px;font:10px/1.4 var(--mono);color:var(--muted);white-space:nowrap}
.home-actions{display:grid;gap:0;border-top:1px solid var(--line)}
.home-actions a{display:flex;justify-content:space-between;align-items:center;padding:11px 0;border-bottom:1px solid var(--line);font:11px/1.3 var(--mono);text-transform:uppercase;letter-spacing:.04em}
.home-actions a:hover{color:var(--oxide)}
.home-form{border:1px solid var(--line);background:var(--surface);padding:16px}
.home-form h2{margin-top:0;border:0;padding:0}
/* generic page compositions */
[data-page="reader"] .page-head{border-bottom:0;margin-bottom:12px;padding-bottom:0}
[data-page="reader"] .page-head h1{font-size:clamp(26px,2.4vw,38px)}
[data-page="reader"] .reader3{border:1px solid var(--line);background:var(--bg);margin-top:12px;height:calc(100vh - 180px)}
[data-page="reader"] .page-main{padding-bottom:20px}
[data-page="review"] .grid,[data-page="evidence"] .grid{gap:12px}
[data-page="reports"] .page-main,[data-page="report"] .page-main{max-width:1200px}
[data-page="graph"] .page-head{margin-bottom:12px}
[data-page="tasks"] .page-head{border-bottom:0}
[data-page="settings"] .page-head,[data-page="monitoring"] .page-head,[data-page="tools"] .page-head,[data-page="design"] .page-head{grid-template-columns:1fr}

.home-mast{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:end;gap:24px;padding:14px 0 26px;border-bottom:1px solid var(--line);margin-bottom:0}
.home-mast .eyebrow{font:10px/1.2 var(--mono);letter-spacing:.16em;color:var(--oxide);text-transform:uppercase;margin-bottom:12px}
.home-mast .display{font:600 clamp(56px,8vw,118px)/.82 var(--sans);letter-spacing:-.08em;text-transform:uppercase;margin:0 0 18px;max-width:9ch}
.home-mast .display em{font-family:var(--serif);font-weight:400;text-transform:none;letter-spacing:-.04em}
.home-mast .lede{font-size:14px;line-height:1.55;max-width:64ch;color:var(--muted);margin:0}
.home-mast .mast-right{text-align:right;font:10px/1.8 var(--mono);color:var(--muted);text-transform:uppercase;letter-spacing:.08em;padding-bottom:8px}
.home-mast .mast-right b{display:block;font:600 26px/1 var(--mono);color:var(--ink);letter-spacing:-.04em}
.split{display:grid;grid-template-columns:minmax(240px,330px) minmax(0,1fr);gap:24px;align-items:start}
.split>aside{border-right:1px solid var(--line);padding-right:20px;min-width:0}
.split>section{min-width:0}
.list-link{display:block;padding:10px 8px;border:1px solid transparent;border-bottom:1px solid var(--line);color:var(--ink);font-size:11px;line-height:1.45}
.list-link:hover{background:var(--surface-2);border-color:var(--line)}
.list-link[aria-current=true]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.list-link[aria-current=true] .meta{color:color-mix(in srgb,var(--bg) 65%,transparent)}
.list-link strong{display:block;font:600 10px/1.3 var(--mono);letter-spacing:.04em;margin-bottom:3px}
.list-link .meta{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.report-editor{display:grid;grid-template-columns:220px minmax(0,1fr) 320px;gap:0;border:1px solid var(--line);background:var(--surface)}
.report-editor>aside{background:var(--surface-2);padding:16px;border-right:1px solid var(--line)}
.report-editor>aside:last-child{border-right:0;border-left:1px solid var(--line)}
.report-editor .editor-main{padding:20px 24px;min-width:0}
.report-editor .editor-nav a{display:block;padding:6px 0;border-bottom:1px solid var(--line);font:10px/1.4 var(--mono);color:var(--muted)}
.report-editor .editor-nav a[aria-current=page]{color:var(--ink);border-left:2px solid var(--oxide);padding-left:8px}
.task-layout{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:20px;align-items:start}
.task-layout .task-detail-main{min-width:0}
.task-layout .task-detail-side{position:sticky;top:88px}
@media(max-width:1100px){.split,.report-editor,.task-layout{grid-template-columns:1fr}.report-editor>aside{border:0;border-top:1px solid var(--line)}.split>aside{border-right:0;border-bottom:1px solid var(--line);padding:0 0 18px}}

/* ---------- reader ---------- */
.reader3{display:grid;grid-template-columns:280px minmax(0,1fr) 320px;gap:0;border:1px solid var(--line);background:var(--surface);min-height:0}
.reader3 .reader-toc{border-right:1px solid var(--line);padding:14px;max-height:78vh;overflow:auto;background:var(--surface)}
.reader3 .reader-center{min-width:0;padding:14px;overflow:auto;max-height:78vh;background:var(--surface-2)}
.reader3 .reader-side{border-left:1px solid var(--line);padding:16px;max-height:78vh;overflow:auto;background:var(--surface)}
.reader-toolbar{display:flex;gap:4px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.reader-toolbar input[type=number]{width:56px;margin:0;padding:4px}
.reader-toolbar input#pdf-search{width:180px;margin:0;padding:4px}
.pdf-stage{position:relative;background:var(--concrete);margin:0 auto;box-shadow:0 2px 12px rgba(0,0,0,.22)}
.pdf-stage canvas{display:block}
.textLayer{position:absolute;left:0;top:0;overflow:hidden;line-height:1;user-select:text;transform-origin:0 0}
.textLayer span{position:absolute;color:transparent;white-space:pre;transform-origin:0 0;cursor:text}
.textLayer span::selection{background:rgba(182,83,50,.35);color:transparent}
.pdf-error{background:var(--oxide);color:#fff;padding:16px;margin:20px;font-family:var(--mono)}
.selection-bar{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:40;display:flex;gap:8px;align-items:center;background:var(--ink);color:var(--bg);border:1px solid var(--ink);padding:8px 10px;max-width:90vw;border-radius:var(--radius)}
.selection-bar[hidden]{display:none}
.selection-bar span{max-width:50ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:11px var(--mono)}
.chunk-link{display:block;padding:6px 6px;border:1px solid transparent;color:var(--ink);font-size:11px;line-height:1.35;border-bottom:1px solid var(--line)}
.chunk-link:hover{border-color:var(--line);background:var(--surface-2)}
.reader3 .list-link{display:block;padding:6px;border-bottom:1px solid var(--line)}
.modal-note{font:10px/1.5 var(--mono);color:var(--muted)}
/* ---------- graph ---------- */
.graph-wrap{overflow:auto;background:var(--surface);border:1px solid var(--line);position:relative}
.graph-wrap svg{min-width:1100px;width:100%;height:auto;display:block}
.g-node{fill:var(--surface);stroke:var(--line-strong);stroke-width:1}
.g-node.source{fill:var(--surface-2)}.g-node.evidence{fill:var(--surface)}.g-node.finding{fill:color-mix(in srgb,var(--ochre) 16%,var(--surface))}.g-node.report{fill:color-mix(in srgb,var(--patina) 16%,var(--surface))}
.g-label{font:9px var(--mono);fill:var(--ink);pointer-events:none}
.g-edge{stroke:var(--line);stroke-width:1}
/* ---------- misc components ---------- */
.evidence-item{border:1px solid var(--line);background:var(--surface);padding:14px;margin:0 0 10px}
.evidence-item .quote{font:15px/1.65 var(--serif);max-width:75ch}
.status-strip .l,.tag,.meta,.crumb{text-transform:uppercase}
.kv{display:grid;grid-template-columns:150px minmax(0,1fr);border-top:1px solid var(--line)}
.kv dt{font:9px/1.4 var(--mono);text-transform:uppercase;color:var(--muted);padding:9px 0;border-bottom:1px solid var(--line)}
.kv dd{margin:0;padding:9px 0;border-bottom:1px solid var(--line);word-break:break-word}
blockquote{margin:10px 0;padding:10px 14px;border-left:2px solid var(--oxide);background:var(--surface-2);font:15px/1.6 var(--serif)}
code,pre{font-family:var(--mono);font-size:12px}
pre{background:var(--surface);border:1px solid var(--line);padding:12px;overflow:auto}
details{border-top:1px solid var(--line);padding-top:10px;margin-top:14px}
summary{cursor:pointer;font:10px/1.4 var(--mono);text-transform:uppercase;color:var(--muted)}
details form{margin-top:12px}
.module-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0;border-top:1px solid var(--line)}
.module{border-right:1px solid var(--line);border-bottom:1px solid var(--line);padding:16px;background:transparent}
.module:nth-child(3n){border-right:0}.module .kicker{font:9px/1.2 var(--mono);color:var(--muted)}.module h3{margin:8px 0 6px;font-size:14px;text-transform:none}
/* command center */
.cc-overlay{position:fixed;inset:0;z-index:80;background:rgba(17,17,15,.72);display:flex;align-items:flex-start;justify-content:center;padding-top:14vh}
.cc-overlay[hidden]{display:none}
.cc{width:min(680px,92vw);background:var(--surface);border:1px solid var(--line-strong);padding:14px}
.cc input{width:100%;font:18px/1.4 var(--sans);padding:11px;margin:0 0 10px;background:var(--bg);color:var(--ink);border:1px solid var(--line)}
.cc-list{display:grid;gap:1px;max-height:52vh;overflow:auto}
.cc-list a{padding:9px;border:1px solid transparent;color:var(--ink);display:flex;justify-content:space-between;gap:12px;font-size:12px}
.cc-list a:hover,.cc-list a:focus{border-color:var(--line);background:var(--surface-2)}
.cc-list .meta{color:var(--muted)}
.cc-help{font:10px/1.5 var(--mono);color:var(--muted);margin-top:10px}
/* states */
.loading{border:1px solid var(--line);background:var(--surface);padding:16px;font:10px/1.4 var(--mono);text-transform:uppercase;letter-spacing:.08em}
.tabs{display:flex;gap:0;border-bottom:1px solid var(--line);margin:0 0 18px;flex-wrap:wrap}
.tabs a{border:0;border-bottom:2px solid transparent;padding:9px 12px;background:transparent;color:var(--muted);font:10px/1.2 var(--mono);text-transform:uppercase}
.tabs a[aria-current=page]{border-bottom-color:var(--oxide);color:var(--ink)}
.timeline .item{position:relative;padding-left:18px;border-left:1px solid var(--line);margin:0 0 12px}
.timeline .item:before{content:'';position:absolute;left:-3px;top:4px;width:5px;height:5px;background:var(--oxide)}
.status-dot{display:inline-block;width:6px;height:6px;background:var(--patina);margin-right:6px;border-radius:50%}
.status-dot.bad{background:var(--oxide)}.status-dot.pending{background:var(--ochre)}
/* footer inside rail only */
.footer{display:none}
@media(max-width:1439px){
  :root{--rail:76px}
  .rail-head{padding:18px 12px}.brand span,.brand small{display:none}.rail-label,.rail-nav a span,.rail-sub,.project-context,.rail-foot{display:none}
  .rail-nav a{justify-content:center;padding:10px}.rail-head{justify-content:center}
  .topbar{grid-template-columns:minmax(0,1fr) minmax(180px,300px) auto;padding:0 18px}.page-main{padding:26px 24px 64px}
}
@media(max-width:1100px){.app-shell{grid-template-columns:1fr}.rail{position:static;height:auto;flex-direction:row;align-items:center;border-right:0;border-bottom:1px solid var(--line);overflow:visible}.rail-scroll{display:flex;overflow:auto;padding:6px}.rail-head{border:0}.rail-nav{display:flex}.rail-nav a span{display:none}.rail-foot{display:none}.topbar{position:static;height:auto;padding:10px 16px;grid-template-columns:1fr}.global-search{grid-column:1/-1}.workspace-hero{grid-template-columns:1fr}.workspace-hero .lead{border-right:0;border-bottom:1px solid var(--line);padding:0 0 22px}.workspace-hero .side{padding:20px 0 0}.reader3{grid-template-columns:1fr}.reader3 .reader-side{grid-column:1/-1;border-left:0;border-top:1px solid var(--line)}.page-main{padding:18px 16px 50px}.grid{gap:10px}.col-3,.col-4,.col-5,.col-6,.col-7,.col-8,.col-12{grid-column:1/-1}.module-grid{grid-template-columns:1fr}.module{border-right:0}.page-head{grid-template-columns:1fr}.form-row{grid-template-columns:1fr}}
@media print{.rail,.topbar,.toolbar,form,button,.footer,.cc-overlay{display:none!important}.app-shell{display:block}.page-main{padding:0}body{background:#fff}.panel{break-inside:avoid}}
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
  const opener=document.getElementById('command-open');
  if(opener)opener.addEventListener('click',open);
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

ICON_PATHS = {
    "home": "M2 8.5 8 3l6 5.5V14H9.5v-4h-3v4H2z",
    "inbox": "M2 3h12v10H2zM2 9h3l1 2h4l1-2h3",
    "sources": "M8 2c3.3 0 6 1.1 6 2.5S11.3 7 8 7 2 5.9 2 4.5 4.7 2 8 2zM2 4.5v9C2 14.9 4.7 16 8 16s6-1.1 6-2.5v-9",
    "document": "M3 2h7l3 3v11H3zM10 2v4h3M5 8h6M5 11h6",
    "reader": "M2 3h5c.8 0 1.5.7 1.5 1.5V14H3c-.6 0-1-.4-1-1zM14 3H9c-.8 0-1.5.7-1.5 1.5V14H13c.6 0 1-.4 1-1z",
    "search": "M7 2a5 5 0 1 0 0 10A5 5 0 0 0 7 2zM11 11l4 4",
    "check": "M2 8.5 6 13 14 3",
    "knowledge": "M3 3h10v11H3zM6 3v11M9 3v11M3 7h10",
    "analysis": "M2 14V2M2 14h12M5 11V7M8 11V4M11 11V9",
    "finding": "M3 3h10v4H3zM3 9h10v4H3zM6 5h4M6 11h4",
    "conflict": "M3 3l10 10M13 3 3 13",
    "report": "M3 2h10v12H3zM5 5h6M5 8h6M5 11h4",
    "tasks": "M2 3h12v3H2zM2 8h8v2H2zM2 12h11v2H2z",
    "ai": "M8 2v2M8 12v2M2 8h2M12 8h2M4 4l1.5 1.5M10.5 10.5 12 12M12 4l-1.5 1.5M5.5 10.5 4 12M8 5a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
    "tools": "M2 4h8V2h4v4h-4V4H2zM2 10h4V8h4v4H6v-2H2z",
    "settings": "M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5zM8 2v2M8 12v2M2 8h2M12 8h2M3.8 3.8l1.4 1.4M10.8 10.8l1.4 1.4M12.2 3.8l-1.4 1.4M5.2 10.8l-1.4 1.4",
    "graph": "M3 4a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM13 3a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM8 11a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM5 6l8-1M4 8l4 3M12 7l-3 4",
    "rights": "M8 2 13 4v5c0 3-2 5-5 6-3-1-5-3-5-6V4zM6 8l1.5 1.5L10.5 6",
}


def icon(name: str) -> str:
    path = ICON_PATHS.get(name, "")
    return "<svg class='icon' viewBox='0 0 16 16' aria-hidden='true'><path d='%s'/></svg>" % path


def shell(*, title: str, body: str, active: str = "", project: Optional[Dict[str, Any]] = None,
          project_active: str = "") -> str:
    primary = [
        ("/", "工作台", "home"), ("/inbox", "收件箱", "inbox"),
        ("/sources", "资料", "sources"), ("/evidence", "证据", "check"),
        ("/research", "分析", "analysis"), ("/findings", "发现", "finding"),
        ("/reports", "报告", "report"), ("/tasks", "任务", "tasks"),
    ]
    groups = [
        ("阅读与检索", [("/documents", "文档", "document"), ("/reader", "阅读器", "reader"),
                    ("/search", "检索", "search"), ("/knowledge", "知识卡", "knowledge")]),
        ("关系与产出", [("/conflicts", "冲突", "conflict"), ("/ai", "AI 记录", "ai"),
                    ("/design", "设计系统", "tools")]),
        ("系统", [("/settings", "设置", "settings"), ("/monitoring", "监控", "analysis"),
                ("/operations", "运营", "tasks"), ("/tools", "工具", "tools")]),
    ]
    def nav_link(href, label, ic):
        current = " aria-current='page'" if active == href else ""
        return "<a href='%s'%s>%s<span>%s</span></a>" % (href, current, icon(ic), esc(label))
    bits = ["<nav class='rail-nav' aria-label='Global'>%s</nav>" % "".join(nav_link(h, l, i) for h, l, i in primary)]
    for label, links in groups:
        bits.append("<details class='rail-group'><summary>%s</summary><div class='rail-sub'>%s</div></details>" % (
            esc(label), "".join("<a href='%s'>%s</a>" % (h, esc(t)) for h, t, _ in links)))
    project_nav = ""
    if project:
        pid = project["project_id"]
        sections = [
            ("项目", [("overview", "/p/%s" % pid, "项目总览"), ("research", "/p/%s/research" % pid, "项目研究"),
                    ("sources", "/p/%s/sources" % pid, "资料库"), ("documents", "/p/%s/documents" % pid, "文档"),
                    ("reader", "/p/%s/reader" % pid, "阅读器")]),
            ("证据", [("review", "/p/%s/review" % pid, "证据审核"), ("evidence-integrity", "/p/%s/evidence-integrity" % pid, "证据定位"),
                    ("knowledge", "/p/%s/knowledge" % pid, "知识卡"), ("analysis", "/p/%s/analysis" % pid, "跨来源分析"),
                    ("graph", "/p/%s/graph" % pid, "知识图谱"), ("conflicts", "/p/%s/conflicts" % pid, "冲突")]),
            ("产出", [("findings", "/p/%s/findings" % pid, "研究发现"), ("reports", "/p/%s/reports" % pid, "研究报告")]),
            ("运行", [("tasks", "/p/%s/tasks" % pid, "任务"), ("ai", "/p/%s/ai" % pid, "AI 综合"),
                    ("rights", "/p/%s/rights" % pid, "来源权限"), ("operations", "/p/%s/operations" % pid, "运营")]),
        ]
        pn = []
        for label, links in sections:
            pn.append("<div class='rail-label'>%s</div><nav class='project-nav'>%s</nav>" % (
                esc(label), "".join("<a href='%s'%s>%s</a>" % (h, " aria-current='page'" if project_active == key else "", esc(t)) for key, h, t in links)))
        project_nav = "<div class='project-context'><div class='project-code'>%s</div>%s</div>" % (esc(pid), "".join(pn))
    page_label = title
    for h, l, _ in primary:
        if active == h:
            page_label = l
            break
    if project_active:
        for label, links in sections:
            for key, href, text in links:
                if project_active == key:
                    page_label = text
    page_key = (project_active if project else active.strip("/") or "home").replace("/", "-").replace(" ", "-") or "home"
    crumb = "<b>UNSHELTERED</b> / %s / %s" % (
        esc(project["project_id"] if project else "工作区"), esc(page_label))
    theme = "<button class='theme-toggle' id='theme-toggle' type='button'>深色</button>"
    html_out = (
        "<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta name='description' content='UNSHELTERED industrial research instrument'>"
        "<title>%s · UNSHELTERED</title><style>%s</style></head><body data-page='%s'>"
        "<a class='skip' href='#content'>跳到正文</a>"
        "<div class='app-shell'>"
        "<aside class='rail'><div class='rail-head'><span class='brand-mark'><i></i><i></i><i></i><i></i></span>"
        "<a class='brand' href='/'><span>UNSHELTERED</span><small>INDUSTRIAL RESEARCH INSTRUMENT</small></a></div>"
        "<div class='rail-scroll'>%s%s</div>"
        "<div class='rail-foot'><span class='dot'></span>LOCAL WORKSTATION</div></aside>"
        "<div class='workspace'><header class='topbar'><div class='crumb'>%s</div>"
        "<form class='global-search' method='get' action='/search'><input name='q' placeholder='搜索项目 / 资料 / 证据 / 发现 / 报告' aria-label='全局搜索'><button>搜索</button></form>"
        "<div class='top-actions'><button class='top-kbd' id='command-open' type='button'>⌘ K 命令</button>%s</div></header>"
        "<main class='page-main%s' id='content'>%s</main></div></div>"
        "<div class='cc-overlay' id='command-center' hidden><div class='cc' role='dialog' aria-modal='true' aria-label='命令中心'>"
        "<input id='cc-input' placeholder='输入命令或对象名称；Enter 打开' autocomplete='off'>"
        "<div class='cc-list' id='cc-list'>%s</div>"
        "<p class='cc-help'>⌘/Ctrl K 命令 · ⌘/Ctrl P 快速定位 · ⌘/Ctrl / 快捷键 · ↑↓ 选择 · Enter 打开 · Esc 关闭</p>"
        "</div></div><script>%s</script><script>%s</script></body></html>"
    ) % (
        esc(TITLE_ZH.get(title, title)), CSS, page_key, "".join(bits), project_nav,
        crumb, theme, "", body, _command_links(), _command_js(), _theme_js())
    return localize_html(html_out)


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
    "Tools": "工具", "Design System": "设计系统", "Research Operations": "研究运营",
    "Conflict": "冲突", "Feeds": "订阅源", "Embeddings": "语义索引",
    "AI Gateway": "AI 记录", "AI Synthesis": "AI 综合", "AI candidates": "AI 候选",
    "Source rights": "来源权限", "Legacy JSON reports": "历史 JSON 报告",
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
