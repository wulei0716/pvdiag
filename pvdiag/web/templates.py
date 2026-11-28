"""控制台模板（Jinja2，内嵌字符串，无静态目录、无外网依赖）"""

BASE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#eef1f5" media="(prefers-color-scheme:light)">
<meta name="theme-color" content="#0f141a" media="(prefers-color-scheme:dark)">
<meta name="format-detection" content="telephone=no">
<script>try{if(localStorage.getItem("pv-density")==="dense")document.documentElement.classList.add("dense");if(localStorage.getItem("pv-onb")==="1")document.documentElement.classList.add("onb-off")}catch(e){}</script>
<title>{% block title %}pvdiag{% endblock %} · 组串诊断控制台</title>
<style>
:root{
  --bg:#eef1f5;--panel:#ffffff;--panel2:#f5f7fa;--line:#d9dfe8;--ink:#17202b;--muted:#5f6b7a;--dim:#a9b3c0;
  /* 字号刻度：全站只用这八档，避免 10/10.5/11/11.5/12.5 混排 */
  --fs-2xs:11px; --fs-xs:12px; --fs-sm:13px; --fs-md:14px;
  --fs-lg:16px; --fs-xl:18px; --fs-2xl:20px; --fs-3xl:24px;
  /* 间距/圆角刻度：组件只用这几档，页面之间不再"看起来差不多但不一样" */
  --sp-1:4px; --sp-2:6px; --sp-3:8px; --sp-4:10px; --sp-5:12px; --sp-6:14px;
  --sp-7:16px; --sp-8:18px; --sp-9:20px; --sp-10:24px; --sp-11:28px;
  --r-sm:6px; --r-md:8px; --r-lg:10px; --r-pill:999px;

  --acc:#b85c1f;--acc-ink:#ffffff;--focus:#2d6cdf;
  --c-fault:#c0392b;--c-low:#d7860f;--c-orient:#6a4fcf;--c-ok:#1e8a5a;--c-clear:#1f8a8a;--c-cloudy:#e0a526;--c-sky:#2d6cdf;--c-ink:#17202b;--c-muted:#5f6b7a;--c-dim:#b6bfca;
  --c-cell-ok:#d2e7db;--c-cell-watch:#ffe3a3;--c-cell-low:#f7b267;--c-cell-bad:#e8734a;--c-cell-dead:#9b2226;--c-cell-sampled:#87b9ed;--c-cell-na:#e3e8ee;
  --shadow:0 1px 2px rgba(23,32,43,.06);
}
@media (prefers-color-scheme:dark){:root{
  --bg:#0f141a;--panel:#161c25;--panel2:#1c242e;--line:#2a3441;--ink:#e6ebf2;--muted:#9aa5b5;--dim:#5a6678;
  --acc:#e08a4a;--acc-ink:#1a1208;--focus:#6ea0ff;
  --c-fault:#ef6b5c;--c-low:#f0a640;--c-orient:#a68cff;--c-ok:#3fb27f;--c-clear:#3fb0b0;--c-cloudy:#e9bd4e;--c-sky:#6ea0ff;--c-ink:#e6ebf2;--c-muted:#9aa5b5;--c-dim:#4a5566;
  --c-cell-ok:#234b3a;--c-cell-watch:#6b5416;--c-cell-low:#9a5a1a;--c-cell-bad:#a8402a;--c-cell-dead:#8a1e24;--c-cell-sampled:#3976ad;--c-cell-na:#262f3b;
  --shadow:none;
}}
*{box-sizing:border-box}
:root{color-scheme:light}
@media (prefers-color-scheme:dark){:root{color-scheme:dark}}
::selection{background:color-mix(in srgb,var(--focus) 30%,transparent)}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:var(--fs-xs);
  background:var(--panel2);border:1px solid var(--line);border-radius:var(--r-sm);padding:1px 5px}
:where(table,aside,.panel){scrollbar-width:thin}
html,body{margin:0;background:var(--bg);color:var(--ink);font-size:var(--fs-md);line-height:1.55;font-family:-apple-system,"PingFang SC","Hiragino Sans GB","Noto Sans SC","Microsoft YaHei",system-ui,sans-serif}
a{color:inherit;text-decoration:none}a:hover{text-decoration:underline}
.ro{background:var(--panel2);border:1px solid var(--line);border-left:3px solid var(--c-low);
  border-radius:var(--r-md);padding:var(--sp-3) var(--sp-5);margin-bottom:var(--sp-5);font-size:var(--fs-sm);color:var(--muted)}
/* 只读账号：服务端已拦写请求，这里再把写操作入口藏掉，避免点了报错 */
body[data-role="viewer"] form[method="post"]{display:none}
.vtl{display:none}
.vtl-row{display:grid;grid-template-columns:88px minmax(0,1fr) 62px;gap:var(--sp-3);align-items:center;
  padding:var(--sp-2) 0;border-bottom:1px dashed var(--line)}
.vtl-row:last-child{border-bottom:0}
.vtl-time{font-variant-numeric:tabular-nums;color:var(--muted);font-size:var(--fs-xs)}
.vtl-track{position:relative;height:10px;border-radius:var(--r-pill);background:var(--panel2);margin-top:var(--sp-1)}
.vtl-bar{position:absolute;top:0;bottom:0;border-radius:var(--r-pill);min-width:3px}
.vtl-dur{text-align:right}
@media (max-width:720px){.vtl{display:block}.vtl-panel{margin-bottom:var(--sp-5)}.wide-timeline{display:none}}
.onb{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--acc);
  border-radius:var(--r-lg);padding:var(--sp-5) var(--sp-6);margin-bottom:var(--sp-7)}
.onb-title{font-weight:600;margin-bottom:var(--sp-2)}
.onb-steps{margin:0 0 var(--sp-3);padding-left:1.3em;color:var(--muted);font-size:var(--fs-sm);line-height:1.9}
.onb-steps b{color:var(--ink)}
html.onb-off .onb{display:none}
.filters{display:flex;gap:var(--sp-4);align-items:flex-end;flex-wrap:wrap;background:var(--panel);
  border:1px solid var(--line);border-radius:var(--r-lg);padding:var(--sp-4) var(--sp-5);margin-bottom:var(--sp-6)}
.filters .field{display:flex;flex-direction:column;gap:2px;font-size:var(--fs-2xs);color:var(--muted)}
.filters .field>select,.filters .field>input{font-size:var(--fs-sm);padding:var(--sp-1) var(--sp-3);min-width:130px}
.filters .seg{margin:0}
.filters .grow{flex:1 1 220px}
.panel.table-panel{padding:0;overflow:auto}
.section-gap{margin-top:var(--sp-7)}
.mt-1{margin-top:var(--sp-1)}.mt-3{margin-top:var(--sp-3)}.mt-4{margin-top:var(--sp-4)}.mt-6{margin-top:var(--sp-6)}
.ink{color:var(--ink)}
.w-rule{min-width:330px}
.hstack{display:flex;gap:var(--sp-3);align-items:flex-start;flex-wrap:wrap}
.media{max-width:100%;height:auto;display:block}
.gap-7{gap:var(--sp-7)}
.align-start{align-items:start;align-content:start}
.mb-2{margin-bottom:var(--sp-2)}.mt-9{margin-top:var(--sp-9)}
.list-indent{margin:var(--sp-3) 0 0 var(--sp-5)}
.skip{position:absolute;left:-9999px;top:0}
.skip:focus{left:var(--sp-3);top:var(--sp-3);z-index:100;background:var(--panel);color:var(--ink);padding:var(--sp-2) var(--sp-5);border:1px solid var(--line);border-radius:var(--r-md);box-shadow:var(--shadow)}
a:focus-visible,button:focus-visible,select:focus-visible,input:focus-visible,textarea:focus-visible{outline:2px solid var(--focus);outline-offset:2px;border-radius:var(--r-sm)}
.layout{display:grid;grid-template-columns:216px 1fr;min-height:100vh;min-height:100dvh}
nav.side{background:var(--panel);border-right:1px solid var(--line);padding:var(--sp-8) var(--sp-6);position:sticky;top:0;height:100vh;height:100dvh;display:flex;flex-direction:column;gap:var(--sp-2);overflow-y:auto;overflow-x:hidden;overscroll-behavior:contain;scrollbar-width:thin}
.brand{display:flex;align-items:center;gap:var(--sp-4);padding:var(--sp-1) var(--sp-3) var(--sp-6);font-weight:700;font-size:var(--fs-md);letter-spacing:.2px}
.brand .logo{width:28px;height:28px;border-radius:var(--r-md);background:linear-gradient(135deg,var(--c-low),var(--acc));display:grid;place-items:center;color:#fff;font-size:var(--fs-md)}
nav.side a.item{display:flex;justify-content:space-between;align-items:center;padding:var(--sp-3) var(--sp-4);border-radius:var(--r-md);color:var(--muted);font-weight:500}
nav.side a.item:hover{background:var(--panel2);text-decoration:none;color:var(--ink)}
nav.side a.item.on{background:var(--panel2);color:var(--ink);box-shadow:inset 3px 0 0 var(--acc)}
nav.side .cnt{font-size:var(--fs-xs);background:var(--line);border-radius:999px;padding:0 7px;font-variant-numeric:tabular-nums}
nav.side .cnt.hot{background:var(--c-fault);color:#fff}
nav.side .navcap{font-size:var(--fs-2xs);color:var(--dim);letter-spacing:.08em;padding:var(--sp-4) var(--sp-4) var(--sp-1);text-transform:none}
nav.side .navcap:first-of-type{padding-top:var(--sp-2)}
.linklike{background:none;border:0;padding:0;color:var(--muted);font:inherit;font-size:var(--fs-xs);text-decoration:underline;cursor:pointer}
nav.side .foot{margin-top:auto;color:var(--dim);font-size:var(--fs-xs);padding:var(--sp-3) var(--sp-4);line-height:1.5}
main{padding:var(--sp-9) var(--sp-11) 48px;min-width:0}
.top{display:flex;align-items:baseline;gap:var(--sp-6);flex-wrap:wrap;margin-bottom:var(--sp-8)}
.top h1{font-size:var(--fs-2xl);margin:0;font-weight:700}
.top .sub{color:var(--muted)}
.top .right{margin-left:auto;display:flex;gap:var(--sp-3);align-items:center;flex-wrap:wrap}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);padding:var(--sp-7) var(--sp-8);box-shadow:var(--shadow);min-width:0}
.panel h2{font-size:var(--fs-md);margin:0 0 var(--sp-5);font-weight:600;color:var(--ink);display:flex;align-items:baseline;gap:var(--sp-4)}
.panel h2 .hint{color:var(--muted);font-weight:400;font-size:var(--fs-xs)}
.grid{display:grid;gap:var(--sp-7)}
.cols-2{grid-template-columns:minmax(0,1fr) minmax(0,1fr);align-items:start}.cols-3-1{grid-template-columns:minmax(0,2fr) minmax(280px,1fr);align-items:start}
@media (max-width:1100px){.cols-2,.cols-3-1{grid-template-columns:1fr}}
/* 紧凑模式：数据密集页（复核/工单/热力图）一屏多看几行 */
html.dense table td,html.dense table th{padding:var(--sp-1) var(--sp-3)}
html.dense .panel{padding:var(--sp-5) var(--sp-6)}
html.dense .kpi{padding:var(--sp-3) var(--sp-4)}
html.dense .kpi .v{font-size:var(--fs-xl)}
html.dense .grid{gap:var(--sp-5)}
html.dense .top{margin-bottom:var(--sp-5)}

/* 打印：日报/总览直接打印给管理层看 */
@media print{
  nav.side,.no-print,.top .right,.filters,.bulkbar,.pager{display:none!important}
  .layout{display:block}
  main{padding:0}
  body{background:#fff;color:#000}
  .top{margin-bottom:var(--sp-4)}
  /* 打印用单栏：两列网格在半张 A4 上会被压扁，表格溢出 */
  .grid,.kpis{display:block!important}
  .kpi{display:inline-block;width:30%;vertical-align:top;margin:0 2% var(--sp-4) 0}
  .panel,.kpi{border:1px solid #bbb;box-shadow:none;break-inside:avoid;page-break-inside:avoid}
  .panel{margin-bottom:var(--sp-4);padding:var(--sp-5)}
  .panel.table-panel{padding:0;overflow:visible}
  a{color:inherit;text-decoration:none}
  th{position:static;background:#f2f2f2}
  table{font-size:var(--fs-2xs);width:100%;table-layout:auto;display:table}
  .vtl{display:none!important}
  .chip{border-color:#bbb}
  svg.chart{max-width:100%;height:auto;display:block;margin:0 auto;page-break-inside:avoid}
}

/* 手机：表格横向滚动、KPI 两列、导航横排、面板紧凑 */
@media (max-width:720px){
  main{padding:var(--sp-5)}
  .kpis{grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp-3)}
  .kpi .v{font-size:var(--fs-2xl)}
  .panel{padding:var(--sp-5)}
  .panel h2{font-size:var(--fs-sm)}
  table{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch;white-space:nowrap}
  th{position:static}
  .top{margin-bottom:var(--sp-5)}
  .top h1{font-size:var(--fs-xl)}
  .grid{gap:var(--sp-4)}
  .cols-2,.cols-3-1{grid-template-columns:1fr}
  nav.side{overflow-x:auto;flex-wrap:nowrap;padding:var(--sp-3)}
  nav.side a.item{white-space:nowrap}
  svg.chart{max-width:100%}
}
@media (max-width:720px){.layout{grid-template-columns:1fr}nav.side{position:static;height:auto;flex-direction:row;flex-wrap:nowrap;overflow-x:auto;align-items:center;border-right:0;border-bottom:1px solid var(--line);padding:var(--sp-3)}nav.side .foot,nav.side .brand,nav.side .navcap{display:none}main{padding:var(--sp-7)}nav.side a.item{white-space:nowrap}}
/* KPI 条 */
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:var(--sp-5);margin-bottom:var(--sp-7)}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:var(--r-lg);padding:var(--sp-5) var(--sp-6);position:relative}
.kpi .spark{position:absolute;right:var(--sp-4);top:var(--sp-4);opacity:.85}
.kpi .v{font-size:var(--fs-3xl);font-weight:700;font-variant-numeric:tabular-nums;line-height:1.1}
.kpi .v small{font-size:var(--fs-sm);font-weight:500;color:var(--muted);margin-left:2px}
.kpi .l{color:var(--muted);font-size:var(--fs-xs);margin-top:var(--sp-1)}
.kpi.fault .v{color:var(--c-fault)}.kpi.low .v{color:var(--c-low)}.kpi.ok .v{color:var(--c-ok)}
/* 表格 */
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th{text-align:left;font-weight:600;color:var(--muted);font-size:var(--fs-xs);padding:var(--sp-3) var(--sp-4);border-bottom:1px solid var(--line);background:var(--panel);position:sticky;top:0}
td{padding:var(--sp-3) var(--sp-4);border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}tbody tr:hover td{background:var(--panel2)}
td.id,.id{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:var(--fs-xs)}
.neg{color:var(--c-fault);font-weight:600}.num{font-variant-numeric:tabular-nums;text-align:right}
.muted{color:var(--muted)}.small{font-size:var(--fs-xs)}.dim{color:var(--dim)}
.bulkbar{display:flex;align-items:center;gap:var(--sp-3);flex-wrap:wrap;background:var(--panel);
  border:1px solid var(--line);border-radius:var(--r-lg);padding:var(--sp-4) var(--sp-5);margin-bottom:var(--sp-5)}
.bulkbar input[type=text]{min-width:180px}
.bulkdone{background:var(--panel2);border:1px solid var(--line);border-radius:var(--r-md);
  padding:var(--sp-3) var(--sp-4);margin:0 0 var(--sp-4);font-size:var(--fs-sm);color:var(--c-ok)}
.sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.pager{display:flex;align-items:center;gap:var(--sp-3);justify-content:flex-end;margin-top:var(--sp-5);padding-top:var(--sp-4);border-top:1px solid var(--line)}
.empty{color:var(--muted);padding:var(--sp-8) 0;text-align:center}
.flow{display:flex;gap:var(--sp-4);align-items:flex-start;padding:7px 0;border-bottom:1px dashed var(--line)}
.flow:last-child{border-bottom:0}
.flow b{flex:0 0 22px;height:22px;border-radius:6px;background:var(--panel2);color:var(--acc);display:grid;place-items:center;font-size:var(--fs-xs)}
/* 分级 / 状态 */
.grade{display:inline-grid;place-items:center;min-width:24px;height:24px;padding:0 7px;border-radius:6px;font-weight:700;font-size:var(--fs-xs);color:#fff;letter-spacing:.3px;white-space:nowrap}
.gA{background:var(--c-fault)}.gB{background:var(--c-low)}.gC{background:var(--c-orient)}.gD{background:var(--c-sky)}.gE{background:var(--c-muted)}.g已备案{background:var(--c-dim);color:var(--ink)}
.chip{display:inline-block;padding:1px 9px;border-radius:999px;font-size:var(--fs-xs);border:1px solid var(--line);color:var(--muted);background:var(--panel2);white-space:nowrap}
.chip.ok{color:var(--c-ok);border-color:color-mix(in srgb,var(--c-ok) 40%,transparent)}
.chip.warn{color:var(--c-low);border-color:color-mix(in srgb,var(--c-low) 40%,transparent)}
.chip.bad{color:var(--c-fault);border-color:color-mix(in srgb,var(--c-fault) 40%,transparent)}
.chip.info{color:var(--c-sky);border-color:color-mix(in srgb,var(--c-sky) 40%,transparent)}
tr.sev-A td:first-child{box-shadow:inset 3px 0 0 var(--c-fault)}tr.sev-B td:first-child{box-shadow:inset 3px 0 0 var(--c-low)}
tr.sev-C td:first-child{box-shadow:inset 3px 0 0 var(--c-orient)}tr.sev-D td:first-child,tr.sev-E td:first-child{box-shadow:inset 3px 0 0 var(--c-dim)}
/* 控件 */
.btn,button{appearance:none;border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:var(--r-md);padding:var(--sp-2) var(--sp-5);font:inherit;font-size:var(--fs-sm);cursor:pointer;line-height:1.3}
.btn:hover,button:hover{background:var(--panel2);text-decoration:none}
.btn.primary,button.primary{background:var(--acc);border-color:var(--acc);color:var(--acc-ink);font-weight:600}
.btn.ok,button.ok{background:var(--c-ok);border-color:var(--c-ok);color:#fff;font-weight:600}
.btn.danger,button.danger{color:var(--c-fault);border-color:color-mix(in srgb,var(--c-fault) 50%,transparent);background:var(--panel)}
.btn.sm,button.sm{padding:var(--sp-1) 9px;font-size:var(--fs-xs)}
select,input[type=text],input[type=date],textarea{border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:var(--r-md);padding:var(--sp-2) var(--sp-3);font:inherit;font-size:var(--fs-sm)}
textarea{width:100%;resize:vertical}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
form.inline{display:inline-flex;gap:var(--sp-2);align-items:center;flex-wrap:wrap}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden;background:var(--panel)}
.seg a{padding:5px 11px;color:var(--muted);font-size:var(--fs-sm);border-right:1px solid var(--line)}.seg a:last-child{border-right:0}
.seg a.on{background:var(--panel2);color:var(--ink);font-weight:600}.seg a:hover{text-decoration:none;color:var(--ink)}
/* 图 */
svg.chart .t{font-size:var(--fs-xs);font-weight:600;fill:var(--ink)}svg.chart .ax{font-size:var(--fs-2xs);fill:var(--muted)}svg.chart .lb{font-size:var(--fs-xs);fill:var(--ink)}
svg.chart .lg{font-size:var(--fs-2xs);fill:var(--muted)}svg.chart .grid{stroke:var(--line)}svg.chart .axis{stroke:var(--dim)}
svg.heat .ax{font-size:var(--fs-2xs);fill:var(--muted)}svg.heat .lb{font-size:var(--fs-xs);fill:var(--ink)}svg.heat .cell-void{fill:none;stroke:var(--line);stroke-dasharray:2 2}
svg.heat a rect:hover{stroke:var(--focus);stroke-width:2.5}
.legend{display:flex;gap:var(--sp-6);flex-wrap:wrap;font-size:var(--fs-xs);color:var(--muted);align-items:center}
.legend i{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-2px;margin-right:5px}
.legend i.ring{background:none;border:2px solid var(--c-fault)}.legend i.ringb{background:none;border:2px solid var(--c-low)}
/* 解释块 */
.why{background:color-mix(in srgb,var(--c-ok) 9%,var(--panel));border-left:3px solid var(--c-ok);padding:var(--sp-4) 14px;border-radius:0 8px 8px 0;line-height:1.65}
dl.kv{display:grid;grid-template-columns:max-content 1fr;gap:var(--sp-2) 14px;margin:0}dl.kv dt{color:var(--muted)}dl.kv dd{margin:0;min-width:0}
.sticky-actions{background:var(--panel2);border-top:1px solid var(--line);padding:var(--sp-5) 18px;margin:var(--sp-7) -18px -16px;border-radius:0 0 10px 10px;display:flex;gap:var(--sp-4);flex-wrap:wrap;align-items:center}
.wo-body h3{font-size:var(--fs-md);margin:var(--sp-6) 0 6px}.wo-body ul,.wo-body ol{margin:var(--sp-1) 0 8px 20px}.wo-body p{margin:var(--sp-1) 0}
.station-head{display:flex;align-items:baseline;gap:var(--sp-5);flex-wrap:wrap;margin:0 0 8px}.station-head h3{margin:0;font-size:var(--fs-md)}
.alert{padding:var(--sp-3) 10px;border-radius:7px;background:var(--panel2);margin-bottom:var(--sp-2);font-size:var(--fs-sm)}.alert b{color:var(--c-low)}
@media (prefers-reduced-motion:no-preference){.btn,button{transition:background .12s}}
</style></head><body data-role="{{ role }}">
<a class="skip" href="#main">跳到主要内容</a>
<div class="layout">
<nav class="side" aria-label="主导航">
  <div class="brand"><span class="logo">☀</span><span>pvdiag<br><span class="small muted" style="font-weight:500">组串诊断控制台</span></span></div>
  <div class="navcap">概览</div>
  <a class="item {% if active=='overview' %}on{% endif %}"{% if active=='overview' %} aria-current="page"{% endif %} href="/overview">运行总览</a>
  <a class="item {% if active=='index' %}on{% endif %}"{% if active=='index' %} aria-current="page"{% endif %} href="/">今日看板</a>
  <a class="item {% if active=='strings' %}on{% endif %}"{% if active=='strings' %} aria-current="page"{% endif %} href="/strings">组串热力图</a>
  <a class="item {% if active=='calendar' %}on{% endif %}"{% if active=='calendar' %} aria-current="page"{% endif %} href="/calendar">月度日历</a>
  <a class="item {% if active=='timeline' %}on{% endif %}"{% if active=='timeline' %} aria-current="page"{% endif %} href="/timeline">事件时间轴</a>
  <a class="item {% if active=='stations' %}on{% endif %}"{% if active=='stations' %} aria-current="page"{% endif %} href="/stations">站点矩阵</a>
  <a class="item {% if active=='monthly' %}on{% endif %}"{% if active=='monthly' %} aria-current="page"{% endif %} href="/monthly">月度看板</a>
  <a class="item {% if active=='trends' %}on{% endif %}"{% if active=='trends' %} aria-current="page"{% endif %} href="/trends">趋势看板</a>
  <a class="item {% if active=='workload' %}on{% endif %}"{% if active=='workload' %} aria-current="page"{% endif %} href="/workload">处置效率</a>
  <div class="navcap">事件与质量</div>
  <a class="item {% if active=='intervals' %}on{% endif %}"{% if active=='intervals' %} aria-current="page"{% endif %} href="/intervals">15 分钟事件</a>
  <a class="item {% if active=='interval_quality' %}on{% endif %}"{% if active=='interval_quality' %} aria-current="page"{% endif %} href="/interval-quality">采集质量与验收</a>
  <div class="navcap">处置闭环</div>
  <a class="item {% if active=='review' %}on{% endif %}"{% if active=='review' %} aria-current="page"{% endif %} href="/review">复核队列 <span class="cnt {% if pending_n %}hot{% endif %}">{{ pending_n }}</span></a>
  <a class="item {% if active=='wo' %}on{% endif %}"{% if active=='wo' %} aria-current="page"{% endif %} href="/workorders">工单 <span class="cnt">{{ draft_n }}</span></a>
  <a class="item {% if active=='funnel' %}on{% endif %}"{% if active=='funnel' %} aria-current="page"{% endif %} href="/funnel">闭环漏斗</a>
  <div class="navcap">报告</div>
  <a class="item {% if active=='report' %}on{% endif %}"{% if active=='report' %} aria-current="page"{% endif %} href="/reports">每日报告</a>
  <a class="item {% if active=='interval_reports' %}on{% endif %}"{% if active=='interval_reports' %} aria-current="page"{% endif %} href="/interval-reports">周期简报</a>
  <div class="navcap">系统</div>
  <a class="item {% if active=='autonomy' %}on{% endif %}"{% if active=='autonomy' %} aria-current="page"{% endif %} href="/autonomy">自主运行</a>
  <a class="item {% if active=='ops' %}on{% endif %}"{% if active=='ops' %} aria-current="page"{% endif %} href="/ops">运维看板</a>
  <a class="item {% if active=='users' %}on{% endif %}"{% if active=='users' %} aria-current="page"{% endif %} href="/admin/users">账户管理</a>
  <a class="item {% if active=='audit' %}on{% endif %}"{% if active=='audit' %} aria-current="page"{% endif %} href="/audit">操作审计</a>
  <a class="item {% if active=='health' %}on{% endif %}"{% if active=='health' %} aria-current="page"{% endif %} href="/health">系统自检</a>
  <div class="foot">最近巡检日 {{ latest or '—' }}<br>{{ now }}
    <div class="mt-3"><button type="button" class="linklike" onclick="(function(){var d=document.documentElement;var on=d.classList.toggle('dense');try{localStorage.setItem('pv-density',on?'dense':'comfy')}catch(e){}this.textContent=on?'切回舒适':'紧凑显示'}).call(this)">紧凑显示</button></div>
  </div>
</nav>
<main id="main" tabindex="-1">
{% if role == 'viewer' %}<div class="ro">只读账号：可以查看全部页面与数据，但不能确认复核、派发工单或修改静默开关。</div>{% endif %}
{% block body %}{% endblock %}</main>
</div>
</body></html>"""

INDEX = r"""{% extends "base.html" %}{% set active='index' %}{% block title %}看板{% endblock %}{% block body %}
<div class="top"><h1>看板</h1><span class="sub">巡检日 {{ date or '—' }}</span>
 <div class="right"></div></div>
<form class="filters" method="get" action="/">
 <label class="field">电站<select name="station" onchange="this.form.submit()"><option value="">全部电站</option>{% for s in stations %}<option value="{{s.station_id}}" {% if station==s.station_id %}selected{% endif %}>{{ s.name or s.station_id }}</option>{% endfor %}</select></label>
 <label class="field">显示<select name="only" onchange="this.form.submit()"><option value="" {% if not only %}selected{% endif %}>全部组串</option><option value="bad" {% if only=='bad' %}selected{% endif %}>只看异常</option></select></label>
</form>

<div class="kpis">
 <div class="kpi {% if by_grade.get('A') %}fault{% endif %}">{% if spark_cases %}{{ spark_cases|safe }}{% endif %}<div class="v">{{ by_grade.get('A',0) }}<small>A 故障</small></div><div class="l">日巡检候选{% if delta %}<span class="{% if delta.cases > 0 %}neg{% else %}dim{% endif %}"> · 较昨日 {{ '%+d'|format(delta.cases) }}</span>{% endif %}</div></div>
 <div class="kpi {% if by_grade.get('B') %}low{% endif %}"><div class="v">{{ by_grade.get('B',0) }}<small>B 持续低发</small></div><div class="l">≤-5% 连续 ≥2 晴好天</div></div>
 <div class="kpi"><div class="v">{{ (by_grade.get('C',0)+by_grade.get('D',0)+by_grade.get('E',0)) }}<small>C/D/E</small></div><div class="l">档案核对 / 观察</div></div>
 <div class="kpi low">{% if spark_loss %}{{ spark_loss|safe }}{% endif %}<div class="v">{{ loss.totals.lost_yuan|num(0) }}<small>元</small></div><div class="l">累计未修复损失 ≈ {{ loss.totals.lost_kwh|num(0) }} kWh{% if delta %} · 今日新增 {{ delta.loss|num(1) }} 元{% endif %}</div></div>
 <div class="kpi {% if stats.false_alarm_rate is not none and stats.false_alarm_rate <= 0.1 %}ok{% endif %}"><div class="v">{% if stats.false_alarm_rate is not none %}{{ (stats.false_alarm_rate*100)|num(0) }}<small>%</small>{% else %}—{% endif %}</div><div class="l">近 30 天误报率（复核 {{ stats.n_reviewed }} 条）</div></div>
 <div class="kpi"><div class="v">{{ board.get('kpi',{}).get('detection_latency_days') if board.get('kpi',{}).get('detection_latency_days') is not none else '—' }}<small>天</small></div><div class="l">平均发现时延</div></div>
</div>

<div class="grid cols-3-1 align-start">
<div class="grid gap-7 align-start">
 {% for h in heat %}
 <section class="panel">
  <div class="station-head"><h3><a href="/station/{{ h.station_id }}">{{ h.name }}</a></h3>
   <span class="chip {% if h.weather.get('weather_tag')=='clear' %}ok{% elif h.weather.get('weather_tag')=='cloudy' %}warn{% endif %}">{{ h.weather.get('weather_tag')|wcn }}{% if h.weather.get('noon_power') %} · 中午 {{ h.weather.noon_power|num(0) }} kW / 峰值参考 {{ h.weather.peak_ref|num(0) }} kW{% endif %}</span>
   <span class="muted small">{% if h.sample_date %}{{ h.sample_date }} · {% endif %}{{ h.n_sampled }}/{{ h.n_strings }} 路有采样{% if h.n_cold %} · 冷启动 {{ h.n_cold }} 路{% elif h.n_sampled and not h.n_baselined %} · 待建立基线{% endif %}{% if h.n_unused %} · 空端口 {{ h.n_unused }}{% endif %} · 在办案例 {{ h.n_cases }}{% if h.n_dead %} · 0 电流 {{ h.n_dead }}{% endif %}</span>
   <a class="small" style="margin-left:auto" href="/strings?station={{h.station_id}}">放大 →</a></div>
  {{ h.svg|safe }}
 </section>
 {% else %}<section class="panel"><p class="empty">还没有巡检数据。导入档案并运行 <code>pvdiag run</code> 后这里会显示每个电站的组串热力图。</p></section>{% endfor %}
{% include "heatmap_legend.html" %}

 <section class="panel"><h2>损失台账 <span class="hint">未修复案例累计电费，驱动派单优先级</span></h2>
  <div class="grid cols-2"><div><div class="small muted" class="mb-2">按电站</div>{{ loss_svg|safe }}</div><div><div class="small muted" class="mb-2">按案例（前 8）</div>{{ case_svg|safe }}</div></div>
 </section>
</div>

<div class="grid gap-7 align-start">
 <section class="panel"><h2>待复核 <span class="hint">按严重度排序</span></h2>
  {% if todo %}<table><tbody>{% for r in todo %}<tr class="sev-{{r.grade}}"><td><span class="grade g{{r.grade}}">{{r.grade}}</span></td>
  <td><a class="id" href="/suspect/{{r.suspect_id}}">{{ r.string_id or r.inverter_id ~ '（整机）' }}</a><div class="small muted">{{ r.ai_cause or r.rule_cause }}</div></td>
  <td class="num {% if r.dev_today is not none and r.dev_today < -0.05 %}neg{% endif %}">{{ r.dev_today|pct }}</td></tr>{% endfor %}</tbody></table>
  <p style="margin:var(--sp-4) 0 0"><a class="btn sm" href="/review">进入复核队列</a></p>
  {% else %}<p class="empty">队列为空</p>{% endif %}
 </section>
 <section class="panel"><h2>工单 <span class="hint">草稿需人工确认发送</span></h2>
  {% if wos %}<table><tbody>{% for w in wos %}<tr><td><a class="id" href="/workorder/{{w.wo_id}}">{{w.wo_id}}</a><div class="small muted">{{w.station_id}} · {{w.roof_area}} · {{w.cause}}</div></td>
  <td class="num"><span class="chip {% if w.status=='draft' %}warn{% elif w.status=='sent' %}info{% endif %}">{{ w.status|cn }}</span></td></tr>{% endfor %}</tbody></table>
  {% else %}<p class="empty">无待办工单</p>{% endif %}
 </section>
 <section class="panel"><h2>系统状态</h2>
  {% if report.agents %}<table><tbody>{% for k,v in report.agents.items() %}<tr><td class="id">{{k}}</td><td><span class="chip {% if v.status=='ok' %}ok{% elif v.status=='fail' %}bad{% else %}warn{% endif %}">{{v.status}}</span></td><td class="small muted">{{v.summary}}</td></tr>{% endfor %}</tbody></table>{% endif %}
  {% if board.get('model') %}<p class="small muted" style="margin:var(--sp-4) 0 0">判定模型 {{ board.model.active }} · 标注 {{ board.model.n_labels }}/{{ board.model.min_labels_for_ml }} 条 · 自动派单门控 {{ '已通过' if board.get('auto_dispatch_gate',{}).get('passed') else '未通过（' ~ board.get('auto_dispatch_gate',{}).get('reason','') ~ '）' }}</p>{% endif %}
  {% for a in alerts %}<div class="alert"><b>{{a.source}}</b> {{a.message}}{% if a.count and a.count > 1 %} <span class="chip">{{a.count}} 次 · 自 {{a.oldest}}</span>{% endif %}</div>{% endfor %}
 </section>
</div>
</div>
{% endblock %}"""

STRINGS = r"""{% extends "base.html" %}{% set active='strings' %}{% block title %}组串热力图{% endblock %}{% block body %}
<div class="top"><h1>组串热力图</h1><span class="sub">每格一串，颜色 = 当日中午窗口互比偏差，描边 = 在办案例</span>
 <div class="right"></div></div>
<form class="filters" method="get" action="/strings">
 <label class="field">电站<select name="station" onchange="this.form.submit()"><option value="">全部电站</option>{% for s in stations %}<option value="{{s.station_id}}" {% if station==s.station_id %}selected{% endif %}>{{ s.name or s.station_id }}</option>{% endfor %}</select></label>
 <label class="field">日期<select name="d" onchange="this.form.submit()">{% for x in dates %}<option {% if x==date %}selected{% endif %}>{{x}}</option>{% endfor %}</select></label>
</form>
{% for h in heat %}<section class="panel" style="margin-bottom:var(--sp-7)">
 <div class="station-head"><h3><a href="/station/{{ h.station_id }}">{{ h.name }}</a></h3><span class="chip {% if h.weather.get('weather_tag')=='clear' %}ok{% elif h.weather.get('weather_tag')=='cloudy' %}warn{% endif %}">{{ h.weather.get('weather_tag')|wcn }}</span><span class="muted small">{% if h.sample_date %}{{ h.sample_date }} · {% endif %}{{ h.n_sampled }}/{{ h.n_strings }} 路有采样{% if h.n_cold %} · 冷启动 {{ h.n_cold }} 路{% elif h.n_sampled and not h.n_baselined %} · 待建立基线{% endif %}{% if h.n_unused %} · 空端口 {{ h.n_unused }}{% endif %} · {{ h.inverters|length }} 台逆变器 · 在办案例 {{ h.n_cases }}</span></div>
 {{ h.svg|safe }}
</section>{% else %}<section class="panel"><p class="empty">无数据</p></section>{% endfor %}
{% include "heatmap_legend.html" %}
{% endblock %}"""

STRING = r"""{% extends "base.html" %}{% set active='strings' %}{% block title %}{{ prof.string_id }}{% endblock %}{% block body %}
<div class="top"><h1 class="id">{{ prof.string_id }}</h1><span class="sub">{{ prof.station_id }} · {{ prof.inverter_id }} · pv{{ prof.pv_index }} · {{ prof.roof_area or '位置待补' }}</span>
 <div class="right">{% if bl %}<span class="chip {% if bl.dev_today is not none and bl.dev_today <= -0.05 %}bad{% elif bl.dev_today is not none and bl.dev_today <= -0.03 %}warn{% else %}ok{% endif %}">{{ date }} 偏差 {{ bl.dev_today|pct }} · {{ bl.weather_tag|wcn }}</span>{% endif %}
 <a class="btn sm" href="/api/interval-points/{{prof.string_id}}?day={{date}}">15 分钟质量明细</a>
 <a class="btn sm" href="/strings?station={{prof.station_id}}">← 热力图</a></div></div>
<div class="grid cols-2">
 <section class="panel"><h2>当日电流曲线 <span class="hint">实线 = 该串，虚线 = 同群组中位</span></h2>{{ chart_svg|safe }}</section>
 <section class="panel"><h2>互比偏差趋势 <span class="hint">近 45 天，仅晴好天参与判定</span></h2>{{ trend_svg|safe }}</section>
</div>
<div class="grid cols-2" style="margin-top:var(--sp-7)">
 <section class="panel"><h2>档案</h2>
  <dl class="kv"><dt>串长 / 组件</dt><dd>{{ prof.n_modules }} 块 × {{ prof.module_model or '—' }} {{ prof.module_wp|num(0) }} W（Vmp {{ prof.module_vmp|num(1) }} V · Imp {{ prof.module_imp|num(2) }} A）</dd>
  <dt>朝向 / 倾角</dt><dd>{{ prof.azimuth|num(0) }}° / {{ prof.tilt|num(0) }}°</dd><dt>MPPT</dt><dd>{{ prof.mppt }}</dd>
  <dt>已知遮挡</dt><dd>{% if prof.known_shading %}是 — {{ prof.shading_note }}（预期偏差 {{ prof.shading_expected_dev|pct }}）{% else %}否{% endif %}</dd>
  <dt>互比群组</dt><dd class="id small">{{ prof.group_key }}</dd>
  {% if bl %}<dt>基线</dt><dd>自身基线比 {{ bl.baseline_ratio|num(3) }}（{{ bl.baseline_n }} 个晴好天{% if bl.cold_start %}，冷启动{% endif %}）· 群组 {{ bl.group_n }} 串 · 相对自身 {{ bl.dev_vs_own|pct }}</dd>
  <dt>持续度</dt><dd>≤-5% 连续 {{ bl.persist_days_5 }} 天 · ≤-3% 连续 {{ bl.persist_days_3 }} 天{% if bl.first_breach_date %} · 首次跌破 {{ bl.first_breach_date }}{% endif %}</dd>{% endif %}
  <dt>备注</dt><dd>{{ prof.notes or '—' }}</dd></dl>
  {% if events %}<h2 class="mt-6">事件 <span class="hint">基线自事件日分段重置</span></h2><table><tbody>{% for e in events %}<tr><td>{{e.event_date}}</td><td>{{e.event_type}}</td><td class="small muted">{{e.notes}}</td></tr>{% endfor %}</tbody></table>{% endif %}
 </section>
 <section class="panel"><h2>案例</h2>
  {% if cases %}<table><thead><tr><th>分级</th><th>案例</th><th>原因</th><th>状态</th></tr></thead><tbody>{% for c in cases %}<tr class="sev-{{c.grade}}"><td><span class="grade g{{c.grade}}">{{c.grade}}</span></td><td><a class="id" href="/suspect/{{c.suspect_id}}">{{c.suspect_id}}</a><div class="small muted">{{c.first_date}} → {{c.date}} · 持续 {{c.persist_days}} 天</div></td><td>{{ c.ai_cause or c.rule_cause }}</td><td><span class="chip">{{ c.status|cn }}</span></td></tr>{% endfor %}</tbody></table>
  {% else %}<p class="empty">该串没有过嫌疑案例</p>{% endif %}
  {% if sigs %}<h2 class="mt-6">近 10 日签名</h2><table><thead><tr><th>日期</th><th>天气</th><th class="num">比值均值</th><th class="num">标准差</th><th>凹陷</th><th class="num">电压偏差</th></tr></thead><tbody>
  {% for g in sigs %}<tr><td>{{g.date}}</td><td>{{g.weather_tag|wcn}}</td><td class="num">{{g.ratio_mean|num(3)}}</td><td class="num">{{g.ratio_std|num(3)}}</td><td>{% if g.dip_depth %}{{g.dip_start}}–{{g.dip_end}} 深 {{(g.dip_depth*100)|num(0)}}%{% else %}—{% endif %}</td><td class="num">{{g.voltage_offset|pct}}</td></tr>{% endfor %}</tbody></table>{% endif %}
 </section>
</div>
{% endblock %}"""

REVIEW = r"""{% extends "base.html" %}{% set active='review' %}{% block title %}复核队列{% endblock %}{% block body %}
{% from "macros.html" import pager %}
<div class="top"><h1>复核队列</h1><span class="sub">{{ rows|length }} 条 · 一屏看全，清单式批量复核</span>
 <div class="right"><a class="btn sm no-print" href="/review.csv?station={{ station }}&grade={{ grade }}&q={{ q }}">导出 CSV</a></div></div>
<form class="filters" method="get" action="/review">
 <div class="seg"><a href="/review?station={{station}}" class="{% if not grade %}on{% endif %}">全部 {{ counts.values()|sum }}</a>{% for g in ['A','B','C','D','E'] %}<a href="/review?station={{station}}&grade={{g}}" class="{% if g==grade %}on{% endif %}">{{g}} {{ counts.get(g,0) }}</a>{% endfor %}</div>
 <label class="field">电站<select name="station"><option value="">全部电站</option>{% for s in stations %}<option value="{{s.station_id}}" {% if s.station_id==station %}selected{% endif %}>{{ s.name or s.station_id }}</option>{% endfor %}</select></label>
 <input type="hidden" name="grade" value="{{ grade }}">
 <label class="field grow">搜索<input type="text" name="q" value="{{ q }}" placeholder="组串 / 逆变器 / 案例编号" aria-label="搜索"></label>
 <button class="sm">查询</button>
 {% if q %}<a class="btn sm" href="/review?station={{ station }}&grade={{ grade }}">清除</a>{% endif %}
 <span class="small muted">共 {{ total }} 条命中</span>
</form>
{% if bulk %}<p class="bulkdone">已批量处理 {{ bulk }} 条</p>{% endif %}
<form id="bulk" method="post" action="/review/batch" class="bulkbar no-print">
  <input type="hidden" name="station" value="{{ station }}"><input type="hidden" name="grade" value="{{ grade }}">
  <label class="small muted"><input type="checkbox" onclick="document.querySelectorAll('input[name=ids]').forEach(c=>c.checked=this.checked)" aria-label="全选"> 全选</label>
  <select name="action" aria-label="批量动作"><option value="confirm">批量确认</option><option value="reject">批量驳回（误报）</option></select>
  <select name="true_cause" aria-label="确认原因">{% for c in causes %}<option value="{{c}}">{{c}}</option>{% endfor %}</select>
  <select name="reason" aria-label="驳回原因">{% for r in reasons %}<option value="{{r}}">{{r}}</option>{% endfor %}</select>
  <input type="text" name="note" placeholder="备注（可选）" aria-label="备注">
  <button class="primary sm">应用到勾选项</button>
  <span class="small muted">每条都会单独写标注记录，可追溯到人</span>
</form>
<section class="panel table-panel">
<table><thead><tr><th><span class="sr">选择</span></th><th>分级</th><th>对象</th><th class="num">偏差</th><th class="num">持续</th><th>规则 → AI 判定</th><th>首报</th><th>动作</th><th class="w-rule">复核</th></tr></thead><tbody>
{% for r in rows %}<tr class="sev-{{r.grade}}">
<td><input type="checkbox" name="ids" value="{{r.suspect_id}}" form="bulk" aria-label="选择 {{r.suspect_id}}"></td>
<td><span class="grade g{{r.grade}}">{{r.grade}}</span></td>
<td><a class="id" href="/suspect/{{r.suspect_id}}">{{ r.string_id if r.string_id else r.inverter_id ~ '（整机）' }}</a><div class="small muted">{{r.station_id}}{% if r.low_confidence %} · <span class="chip warn">低置信</span>{% endif %}</div></td>
<td class="num {% if r.dev_today is not none and r.dev_today <= -0.05 %}neg{% endif %}">{{ r.dev_today|pct }}</td><td class="num">{{r.persist_days}} 天</td>
<td>{{r.rule_cause}}<div class="small muted">AI：<b class="ink">{{r.ai_cause or '—'}}</b> {{ (r.confidence*100)|num(0) ~ '%' if r.confidence is not none else '' }}</div></td>
<td class="small">{{r.first_date}}</td><td class="small">{{r.action or '—'}}</td>
<td><form class="inline" method="post" action="/review/{{r.suspect_id}}/confirm"><input type="hidden" name="back" value="/review?station={{station}}&grade={{grade}}">
<select name="true_cause" aria-label="真实原因"><option value="">原因同判定</option>{% for c in causes %}<option>{{c}}</option>{% endfor %}</select><button class="ok sm">确认异常</button></form>
<form class="inline mt-1" method="post" action="/review/{{r.suspect_id}}/reject"><input type="hidden" name="back" value="/review?station={{station}}&grade={{grade}}">
<select name="reason" aria-label="驳回原因">{% for x in reasons %}<option>{{x}}</option>{% endfor %}</select><button class="danger sm">驳回</button></form></td>
</tr>{% else %}<tr><td colspan="8" class="empty">队列为空。下一次巡检后新的嫌疑会出现在这里。</td></tr>{% endfor %}</tbody></table>
{{ pager(page, pages, total, base) }}
</section>
<p class="small muted mt-4">确认 = 真实异常（可改原因）；驳回 = 误报（选原因）。两者都写入标注库，是 AI 模型的训练数据。近 30 天已复核 {{ stats.n_reviewed }} 条{% if stats.confirm_rate is not none %}，确认率 {{ (stats.confirm_rate*100)|num(0) }}%{% endif %}。</p>
{% endblock %}"""

STATION = r"""{% extends "base.html" %}{% set active='station' %}{% block title %}{{ st.name or st.station_id }}{% endblock %}{% block body %}
<div class="top"><h1>{{ st.name or st.station_id }}</h1><span class="sub">{{ st.station_id }} · {{ st.platform }} · {{ st.region or '—' }} · 装机 {{ st.capacity_kwp or '—' }} kWp</span>
  <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button><a class="btn sm no-print" href="/report/{{ date }}.xlsx">导出 Excel</a><a class="btn sm" href="/strings?station={{ st.station_id }}">组串热力图</a><a class="btn sm" href="/calendar?station={{ st.station_id }}">月度日历</a><a class="btn sm" href="/">← 看板</a></div></div>
<div class="kpis">
  <div class="kpi fault"><div class="v">{{ kpi.lost_yuan | num(0) }}<small>元</small></div><div class="l">待修复损失</div></div>
  <div class="kpi low"><div class="v">{{ kpi.open_cases }}</div><div class="l">在办案例</div></div>
  <div class="kpi"><div class="v">{{ kpi.strings }}</div><div class="l">组串 / {{ kpi.inverters }} 台逆变器</div></div>
  <div class="kpi"><div class="v">{{ kpi.latest or '—' }}</div><div class="l">最后数据（时延 {{ kpi.lag if kpi.lag is not none else '—' }} 天）</div></div>
  <div class="kpi"><div class="v">{{ kpi.weather }}</div><div class="l">最近天气标记</div></div>
</div>
<section class="grid cols-2">
  <div class="panel"><h2>近 30 天每日损失<span class="hint">缺口 = 该日无晴好天数据</span></h2>{{ chart_loss | safe }}</div>
  <div class="panel"><h2>在办案例：原因分布</h2>{{ chart_cause | safe }}</div>
</section>
<section class="grid cols-2" style="margin-top:var(--sp-7)">
  <div class="panel"><h2>站级性能比 PR<span class="hint">发电量 ÷（装机 × 面辐照）；低于 80% 通常有系统性问题</span></h2>{{ chart_pr | safe }}</div>
</section>
<section class="grid cols-2" style="margin-top:var(--sp-7)">
  <div class="panel"><h2>逆变器<span class="hint">最新机间互比偏差</span></h2>
    <table><thead><tr><th>逆变器</th><th>串数</th><th>在办</th><th>最新偏差</th><th>天气</th></tr></thead><tbody>
    {% for i in inverters %}<tr><td class="id">{{ i.inverter_id }}</td><td class="num">{{ i.n }}</td>
      <td class="num {% if i.cases %}neg{% endif %}">{{ i.cases }}</td>
      <td class="num">{{ i.dev | pct if i.dev is not none else '—' }}</td><td class="small">{{ i.weather or '—' }}</td></tr>{% endfor %}
    </tbody></table></div>
  <div class="panel"><h2>最近的案例</h2>
    <table><thead><tr><th>对象</th><th>分级</th><th>原因</th><th>偏差</th><th>日期</th></tr></thead><tbody>
    {% for c in cases %}<tr><td class="id"><a href="/suspect/{{ c.suspect_id }}">{{ c.string_id or c.inverter_id }}</a></td>
      <td><span class="grade g{{ c.grade }}">{{ c.grade }}</span></td><td class="small">{{ c.rule_cause }}</td>
      <td class="num">{{ c.dev_today | pct if c.dev_today is not none else '—' }}</td><td class="small">{{ c.date }}</td></tr>{% endfor %}
    </tbody></table></div>
</section>
{% endblock %}"""

SUSPECT = r"""{% extends "base.html" %}{% set active='review' %}{% block title %}{{ s.string_id or s.inverter_id }}{% endblock %}{% block body %}
<div class="top"><span class="grade g{{s.grade}}" style="height:28px;min-width:28px;font-size:var(--fs-md)">{{s.grade}}</span><h1 class="id">{{ s.string_id or s.inverter_id ~ '（整机）' }}</h1>
 <span class="sub">{{ s.station_id }} · 案例 {{ s.suspect_id }}</span>
 <div class="right"><span class="chip {% if s.status in ['confirmed','dispatched'] %}info{% elif s.status=='rejected' %}bad{% elif s.status=='closed' %}ok{% else %}warn{% endif %}">{{ s.status|cn }}</span>
 {% if s.string_id %}<a class="btn sm" href="/string/{{s.string_id}}">单串详情</a>{% endif %}<a class="btn sm" href="/review">← 队列</a>{% if next_id %}<a class="btn sm" href="/suspect/{{next_id}}">下一条 →</a>{% endif %}</div></div>

<div class="panel" style="margin-bottom:var(--sp-5)"><h2>判定链路<span class="hint">规则说的 → 模型说的 → 最后怎么处理（分歧显式标出来）</span></h2>
 <div class="small">
  ① <b>规则</b>：<span class="grade g{{s.grade}}">{{s.grade}}</span> {{ s.rule_cause }}
    {% if s.dev_today is not none %}（偏差 {{ '%.1f%%' % (s.dev_today * 100) }}，持续 {{ s.persist_days }} 天）{% endif %}
    {% if s.get('low_confidence') %}<span class="chip warn">低置信</span>{% endif %}
    {% if bl and bl.get('cold_start') %}<span class="chip warn">冷启动：晴好天样本 {{ bl.get('baseline_n') or 0 }} 天，分级上限 D</span>{% endif %}
  &nbsp;→&nbsp; ② <b>模型</b>：{{ s.get('ai_cause') or '—' }}{% if s.get('confidence') is not none %}（置信 {{ '%.0f%%' % (s.get('confidence') * 100) }}）{% endif %}
    {% if s.get('ai_cause') and s.get('ai_cause') != s.rule_cause %}<span class="chip warn">与规则不一致</span>{% endif %}
  &nbsp;→&nbsp; ③ <b>动作</b>：{{ s.get('action') or '—' }}
 </div>
 {% if proba %}<div class="small muted" style="margin-top:var(--sp-2)">模型概率：
   {% for k, v in proba.items() %}{{ k }} {{ '%.0f%%' % (v * 100) }}{% if not loop.last %} · {% endif %}{% endfor %}</div>{% endif %}
</div>

<div class="grid cols-2">

 <section class="panel"><h2>当日电流曲线 <span class="hint">{% if s.scope=='inverter' %}该逆变器各串{% else %}实线 = 该串，虚线 = 同群组中位{% endif %}</span></h2>{{ chart_svg|safe }}</section>
 <section class="panel"><h2>互比偏差趋势 <span class="hint">近 45 天，仅晴好天参与判定</span></h2>{{ trend_svg|safe }}</section>
</div>
<div class="grid cols-2" style="margin-top:var(--sp-7)">
<section class="panel"><h2>判定</h2>
 <p class="why" style="margin:0 0 12px">{{ s.explanation or '尚无 AI 判定（等待下一次巡检）' }}</p>
 <details {% if analysis and analysis.source != 'template' %}open{% endif %} style="margin:0 0 12px"><summary class="small muted" style="cursor:pointer">分析助手 <span class="chip {% if analysis.source.startswith('llm') %}ok{% else %}{% endif %}">{{ '大模型 ' ~ analysis.source[4:] if analysis.source.startswith('llm') else '模板（未配置大模型）' }}</span></summary>
  <div class="small" style="white-space:pre-wrap;line-height:1.7;margin-top:var(--sp-3)">{{ analysis.text }}</div>
 <div class="panel" style="margin:var(--sp-5) 0;background:var(--panel2)"><h2>预测与经验<span class="hint">数据说话，不是猜</span></h2>
  {% if advice and advice.trend %}
  <p class="small" style="margin:0 0 8px"><b>趋势</b>：
   {% if advice.trend.eta_days is not none %}按近 {{ advice.trend.n }} 个晴好天回归，偏差正以 <b>{{ '%.2f' % (advice.trend.slope_pct_per_day or 0) }}%/天</b> 变化，
     预计 <b>{{ advice.trend.eta_days }} 天</b>后跌破阈值（R²={{ advice.trend.r2 }}，可信度 {{ advice.trend.confidence }}，风险 <b>{{ advice.trend.risk }}</b>）
   {% else %}{{ advice.trend.note or '数据不足，暂不预测' }}（样本 {{ advice.trend.n }} 天）{% endif %}</p>
  {% endif %}
  {% if advice and advice.actions %}<p class="small" style="margin:0 0 8px"><b>同类案例的现场处置</b>：
   {% for a in advice.actions %}<span class="chip">{{ a.action }} ×{{ a.n }}</span> {% endfor %}</p>{% endif %}
  {% if advice and advice.causes %}<p class="small" style="margin:0"><b>被人工纠正后的真实原因</b>：
   {% for c in advice.causes %}<span class="chip warn">{{ c.cause }} ×{{ c.n }}</span> {% endfor %}</p>{% endif %}
  {% if advice and advice.similar %}<p class="small" style="margin:var(--sp-2) 0 0"><b>历史相似案例</b>：
   {% for c in advice.similar %}<span class="chip" title="距离 {{ c.dist }}">{{ c.string_id }} · {{ c.date }} · {{ '%.1f%%' % (c.dev * 100) }} → {{ c.outcome }}{% if c.true_cause and c.true_cause != c.rule_cause %}（{{ c.true_cause }}）{% endif %}</span> {% endfor %}</p>{% endif %}
  {% if advice and advice.get('cross') %}<p class="small" style="margin:6px 0 0"><b>同型号同通道在其他站</b>：
   {% for c in advice.get('cross') %}<span class="chip">{{ c.station_id }} · pv{{ c.pv_index }} · {{ c.date }} → {{ c.outcome }}{% if c.true_cause and c.true_cause != c.rule_cause %}（{{ c.true_cause }}）{% endif %}</span> {% endfor %}</p>{% endif %}
  {% if not (advice and advice.trend) and not (advice and advice.actions) %}<p class="small muted">还没有足够的历史样本</p>{% endif %}
 </div>
  <form class="inline mt-3" method="post" action="/suspect/{{s.suspect_id}}/ask"><input type="text" name="question" placeholder="追问：损失多少 / 为什么这样判 / 同类历史 / 现场怎么办" style="min-width:320px" required><button class="sm">问</button></form>
  {% for q in qa %}<div class="alert small" style="white-space:pre-wrap">{{ q.note }}</div>{% endfor %}
 </details>
 <dl class="kv">
  <dt>规则原因</dt><dd>{{ s.rule_cause }}</dd>
  <dt>AI 原因</dt><dd><b>{{ s.ai_cause or '—' }}</b>{% if s.confidence is not none %} · 置信度 {{ (s.confidence*100)|num(0) }}%{% endif %} <span class="small muted">{{ s.model_version or '' }}</span></dd>
  <dt>建议动作</dt><dd>{{ s.action or '—' }}</dd>
  <dt>偏差 / 持续</dt><dd>{{ s.dev_today|pct }} · {{ s.persist_days }} 天 · 首报 {{ s.first_date }} · 最近 {{ s.date }}</dd>
  {% if proba %}<dt>概率</dt><dd class="small">{% for k,v in proba.items() %}{{k}} {{ (v*100)|num(0) }}%　{% endfor %}</dd>{% endif %}
  <dt>签名</dt><dd class="small">{% for n in sig.get('notes',[]) %}{{n}}<br>{% endfor %}{% if sig.dip_depth %}凹陷 {{ sig.dip_start }}–{{ sig.dip_end }}，深度 {{ (sig.dip_depth*100)|num(0) }}%，其余时段比值 {{ sig.outside_dip_ratio|num(2) }}<br>{% endif %}{% if sig.get('overcast_dev') is not none %}阴天偏差 {{ sig.get('overcast_dev')|pct }}{% endif %}</dd>
  <dt>损失</dt><dd>累计 {{ loss.lost_kwh|num(0) }} kWh ≈ <b>{{ loss.lost_yuan|num(0) }} 元</b>（{{ loss.days }} 个晴好天，约 {{ loss.per_day_kwh|num(1) }} kWh/天）</dd>
  {% if wo %}<dt>工单</dt><dd>{% for w in wo %}<a class="id" href="/workorder/{{w.wo_id}}">{{w.wo_id}}</a> <span class="chip">{{ w.status|cn }}</span> {% endfor %}</dd>{% endif %}
 </dl>
 {% if s.status in ['open','reviewing','confirmed','dispatched'] %}
 <div class="sticky-actions">
  <form class="inline" method="post" action="/review/{{s.suspect_id}}/confirm"><input type="hidden" name="back" value="{% if next_id %}/suspect/{{next_id}}{% else %}/review{% endif %}">
   <select name="true_cause"><option value="">原因同判定（{{ s.ai_cause or s.rule_cause }}）</option>{% for c in causes %}<option>{{c}}</option>{% endfor %}</select>
   <input type="text" name="note" placeholder="备注（可选）" size="18"><button class="ok">确认异常</button></form>
  <form class="inline" method="post" action="/review/{{s.suspect_id}}/reject"><input type="hidden" name="back" value="{% if next_id %}/suspect/{{next_id}}{% else %}/review{% endif %}">
   <select name="reason">{% for x in reasons %}<option>{{x}}</option>{% endfor %}</select><button class="danger">驳回（误报）</button></form>
 </div>{% endif %}
</section>
<section class="panel"><h2>{% if prof %}组串档案{% else %}整机级嫌疑{% endif %}</h2>
 {% if prof %}<dl class="kv">
  <dt>逆变器 / MPPT / pv</dt><dd>{{prof.inverter_id}} / {{prof.mppt}} / pv{{prof.pv_index}}</dd>
  <dt>串长 / 组件</dt><dd>{{prof.n_modules}} 块 × {{prof.module_model or '—'}} {{prof.module_wp|num(0)}} W（Vmp {{prof.module_vmp|num(1)}} V · Imp {{prof.module_imp|num(2)}} A）</dd>
  <dt>朝向 / 倾角</dt><dd>{{prof.azimuth|num(0)}}° / {{prof.tilt|num(0)}}°</dd><dt>屋面位置</dt><dd>{{prof.roof_area or '待补'}}</dd>
  <dt>已知遮挡</dt><dd>{% if prof.known_shading %}是 — {{ prof.shading_note or '' }}{% else %}否{% endif %}</dd>
  <dt>互比群组</dt><dd class="id small">{{prof.group_key}}</dd><dt>备注</dt><dd>{{prof.notes or '—'}}</dd></dl>
 {% else %}<p class="muted">机间互比发现整机参照偏低：各串中位电流 / 组件 Imp 低于站内其它逆变器。优先查 MPPT 告警与限功率设置。</p>{% endif %}
 {% if reviews %}<h2 class="mt-6">复核记录</h2><table><tbody>{% for r in reviews %}<tr><td class="small muted">{{r.reviewed_at[:16]}}</td><td>{{r.reviewer}}</td><td><b>{{ {'confirm':'确认','modify':'确认并改原因','reject':'驳回','auto_close':'自愈关闭'}.get(r.decision, r.decision) }}</b></td><td>{{r.true_cause or ''}} {{r.reject_reason or ''}}</td><td class="small muted">{{r.note or ''}}</td></tr>{% endfor %}</tbody></table>{% endif %}
</section>
</div>
{% endblock %}"""

WORKORDERS = r"""{% extends "base.html" %}{% set active='wo' %}{% block title %}工单{% endblock %}{% block body %}
{% from "macros.html" import pager %}
<div class="top"><h1>工单</h1><span class="sub">草稿 → 已派发 → 待复查 → 复查归零 / 重开</span>
 <div class="right"><a class="btn sm no-print" href="/workorders.csv?status={{ status }}&q={{ q or '' }}">导出 CSV</a></div></div>
<form class="filters" method="get" action="/workorders">
 <label class="field">状态<select name="status" onchange="this.form.submit()"><option value="">全部 {{ counts.values()|sum }}</option>{% for x in ['draft','sent','done','verified','reopened'] %}<option value="{{x}}" {% if x==status %}selected{% endif %}>{{ x|cn }} {{ counts.get(x,0) }}</option>{% endfor %}</select></label>
 <label class="field grow">搜索<input type="text" name="q" value="{{ q or '' }}" placeholder="工单 / 电站 / 区域 / 原因" aria-label="搜索工单"></label>
 <button class="sm">查询</button>
</form></div>
<section class="panel table-panel">
<table><thead><tr><th>工单</th><th>电站 / 区域</th><th>原因</th><th class="num">优先级</th><th class="num">损失/天</th><th class="num">累计损失</th><th>状态</th><th>操作</th></tr></thead><tbody>
{% for w in rows %}<tr><td><a class="id" href="/workorder/{{w.wo_id}}">{{w.wo_id}}</a><div class="small muted">{{ (w.created_at or "")[:10] }}</div></td><td>{{w.station_id}}<div class="small muted">{{w.roof_area}}</div></td><td>{{w.cause}}</td>
<td class="num">{{w.priority|num(1)}}{% if w.escalation_count %} <span class="chip warn" title="超 SLA 自动升级 {{w.escalation_count}} 次">↑</span>{% endif %}</td><td class="num">{{w.loss_kwh_per_day|num(1)}} kWh</td><td class="num">{{w.loss_yuan_total|num(0)}} 元</td>
<td><span class="chip {% if w.status=='draft' %}warn{% elif w.status=='verified' %}ok{% elif w.status=='reopened' %}bad{% elif w.status=='sent' %}info{% endif %}">{{ w.status|cn }}</span></td>
<td>{% if w.status in ['draft','reopened'] and not (w.dispatch_result or '').startswith('known:') %}<form class="inline" method="post" action="/workorder/{{w.wo_id}}/send"><button class="primary sm">确认发送</button></form>{% else %}<a class="btn sm" href="/workorder/{{w.wo_id}}">查看</a>{% endif %}</td></tr>
{% else %}<tr><td colspan="8" class="empty">还没有工单。复核确认的异常和高置信 A/B 级会自动生成草稿。</td></tr>{% endfor %}</tbody></table>
{{ pager(page, pages, total, base) }}
</section>
<p class="small muted mt-4">优先级 = 日损失电量 × 电价 × 预计持续天数 ÷ 修复成本；同屋面多串合并为一张区域工单。</p>
{% endblock %}"""

WORKORDER = r"""{% extends "base.html" %}{% set active='wo' %}{% block title %}{{ wo.wo_id }}{% endblock %}{% block body %}
<div class="top"><h1 class="id">{{ wo.wo_id }}</h1><span class="sub">{{ wo.station_id }} · {{ wo.roof_area }} · 优先级 {{ wo.priority|num(1) }}</span>
 <div class="right"><span class="chip {% if wo.status=='draft' %}warn{% elif wo.status=='verified' %}ok{% elif wo.status=='reopened' %}bad{% elif wo.status=='sent' %}info{% endif %}">{{ wo.status|cn }}</span><span class="small muted">{{ wo.channel }} {{ wo.dispatch_result or '' }}</span><a class="btn sm" href="/workorders">← 工单</a></div></div>
<div class="grid cols-2">
 <section class="panel wo-body">{{ body_html|safe }}
  <p class="small muted" style="margin-top:var(--sp-5)">涉及案例：{% for s in suspect_ids %}<a class="id" href="/suspect/{{s}}">{{s}}</a> {% endfor %}</p></section>
 <section class="panel">
  {% if wo.dispatch_result == 'known:pending' %}<h2>自动派发</h2><p class="muted small">工单已生成，等待对应电站负责人群可用，并需有本次巡检的有效判定。</p>
  {% elif wo.dispatch_result in ['known:sending','known:delivery_unknown'] %}<h2>自动派发</h2><p class="muted small">企业微信送达状态待核对。</p>
  {% elif wo.status in ['draft','reopened'] %}<h2>派发</h2><p class="muted small">渠道 {{ wo.channel }}（dryrun 写入 data/outbox/；配置企业微信 webhook 后直接推送到群）。</p>
  <form method="post" action="/workorder/{{wo.wo_id}}/send"><button class="primary">确认发送工单</button></form><hr style="border:0;border-top:1px solid var(--line);margin:var(--sp-7) 0">{% endif %}
  {% if wo.status in ['sent','reopened','draft'] %}<h2>现场结果回填</h2>
  <form method="post" action="/workorder/{{wo.wo_id}}/close" class="grid" style="gap:var(--sp-4)">
   <label>实际原因<br><input type="text" name="field_cause" required placeholder="如：MC4 接头烧蚀" style="width:100%"></label>
   <div class="grid cols-2" style="gap:var(--sp-4)"><label>处理动作<br><select name="field_action" style="width:100%">{% for a in ['维修','清洗','更换','重接线','换逆变器','无需处理'] %}<option>{{a}}</option>{% endfor %}</select></label>
   <label>处理日期<br><input type="date" name="done_date" style="width:100%"></label></div>
   <label>备注<br><textarea name="note" rows="3" placeholder="若为巡检发现而系统未报，请写明“漏报”，用于统计漏报率"></textarea></label>
   <button class="ok">回填并登记事件</button>
   <p class="small muted" style="margin:0">回填后基线自处理日重置，{{ recheck_days }} 个晴好天后自动复查：归零 → 复查归零；未归零 → 自动重开。</p></form>
  {% elif wo.status=='done' %}<h2>已回填，等待复查</h2><dl class="kv"><dt>实际原因</dt><dd>{{ wo.field_cause }}</dd><dt>处理动作</dt><dd>{{ wo.field_action }}</dd><dt>备注</dt><dd>{{ wo.field_note or '—' }}</dd><dt>复查到期</dt><dd>{{ wo.recheck_due }}</dd></dl>
  {% else %}<h2>复查结果</h2><p>{{ wo.recheck_result }}</p><dl class="kv"><dt>实际原因</dt><dd>{{ wo.field_cause }}</dd><dt>处理动作</dt><dd>{{ wo.field_action }}</dd></dl>{% endif %}
 </section>
</div>
{% endblock %}"""

REPORT = r"""{% extends "base.html" %}{% set active='report' %}{% block title %}每日报告{% endblock %}{% block body %}
<div class="top"><h1>每日巡检报告</h1><span class="sub">{{ date or '—' }}</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button><a class="btn sm no-print" href="/report/{{ date }}.xlsx">导出 Excel</a><form class="inline no-print" method="get" action="/reports" onsubmit="location.href='/report/'+this.d.value;return false"><select name="d" onchange="location.href='/report/'+this.value">{% for x in dates %}<option {% if x==date %}selected{% endif %}>{{x}}</option>{% endfor %}</select></form></div></div>
{% if not r %}<section class="panel"><p class="empty">还没有报告。运行 <code>pvdiag run</code> 后生成。</p></section>{% else %}
{% if diff %}<section class="panel no-print" style="margin-bottom:var(--sp-7)"><h2>与上一份报告（{{ prev_day }}）相比</h2>
 <table><thead><tr><th>指标</th><th class="num">本份</th><th class="num">上一份</th><th class="num">变化</th></tr></thead><tbody>
 {% for x in diff %}<tr><td>{{ x.label }}</td><td class="num">{{ x.now|num(1) }}</td><td class="num">{{ x.prev|num(1) }}</td>
   <td class="num {% if x.delta > 0 and x.label != '草稿工单' %}neg{% endif %}">{{ '%+.1f'|format(x.delta) }}</td></tr>{% endfor %}
 </tbody></table></section>{% endif %}
<div class="grid cols-3-1">
<div class="grid gap-7">
 <section class="panel"><h2>嫌疑清单 <span class="hint">{{ r.suspects|length }} 条</span></h2>
  <table><thead><tr><th>分级</th><th>对象</th><th class="num">偏差</th><th class="num">持续</th><th>规则 → AI</th><th>动作</th><th>状态</th></tr></thead><tbody>
  {% for s in r.suspects %}<tr class="sev-{{s.grade}}"><td><span class="grade g{{s.grade}}">{{s.grade}}</span></td><td><a class="id" href="/suspect/{{s.suspect_id}}">{{ s.string_id if s.string_id else s.inverter_id ~ '（整机）' }}</a></td>
  <td class="num">{{ s.dev_today|pct }}</td><td class="num">{{s.persist_days}} 天</td><td>{{s.rule_cause}} → {{ s.ai_cause or '—' }} {{ (s.confidence*100)|num(0) ~ '%' if s.confidence is not none else '' }}</td><td class="small">{{s.action or '—'}}</td><td><span class="chip">{{ s.status|cn }}</span></td></tr>
  {% else %}<tr><td colspan="7" class="empty">当日无嫌疑</td></tr>{% endfor %}</tbody></table>
  {% if r.suspects %}<details class="mt-4"><summary class="small muted" style="cursor:pointer">判定依据（为什么）</summary><ul class="small" style="margin:var(--sp-3) 0 0 18px;line-height:1.7">{% for s in r.suspects if s.explanation %}<li><b class="id">{{ s.string_id or s.inverter_id }}</b>：{{ s.explanation }}</li>{% endfor %}</ul></details>{% endif %}
 </section>
 {% if r.region and r.region.packages %}<section class="panel"><h2>区域任务包 <span class="hint">该去哪修什么</span></h2><table><thead><tr><th>电站 / 区域</th><th class="num">串数</th><th>原因</th><th class="num">损失/天</th><th class="num">优先级</th></tr></thead><tbody>
  {% for p in r.region.packages %}<tr><td>{{p.station_id}} · {{p.roof_area}}</td><td class="num">{{p.n_strings}}</td><td class="small">{% for k,v in p.causes.items() %}{{k}} {{v}}{% if not loop.last %} · {% endif %}{% endfor %}</td><td class="num">{{p.loss_kwh_per_day|num(1)}} kWh</td><td class="num">{{p.priority}}</td></tr>{% endfor %}</tbody></table></section>{% endif %}
 {% if r.region and r.region.dust_candidates %}<section class="panel"><h2>清洗建议 <span class="hint">积灰签名：慢渐变 + 雨后恢复</span></h2><table><tbody>{% for d in r.region.dust_candidates %}<tr><td class="id">{{d.string_id}}</td><td>{{d.pattern}}</td><td class="num">{{ d.dev_now|pct }}</td><td class="small muted">{{d.advice}}</td></tr>{% endfor %}</tbody></table></section>{% endif %}
</div>
<div class="grid gap-7 align-start">
 <section class="panel"><h2>天气 / 晴好天判定</h2>{% for w in r.weather %}<div class="mb-2"><b>{{w.station_id}}</b> <span class="chip {% if w.weather_tag=='clear' %}ok{% elif w.weather_tag=='cloudy' %}warn{% endif %}">{{ w.weather_tag|wcn }}</span> <span class="small muted">中午 {{ w.noon_power|num(0) }} kW / 峰值参考 {{ w.peak_ref|num(0) }} kW</span></div>{% endfor %}</section>
 <section class="panel"><h2>智能体运行</h2><table><tbody>{% for k,v in r.agents.items() %}<tr><td class="id">{{k}}</td><td><span class="chip {% if v.status=='ok' %}ok{% elif v.status=='fail' %}bad{% else %}warn{% endif %}">{{v.status}}</span></td><td class="small muted">{{v.summary}}</td></tr>{% endfor %}</tbody></table></section>
 {% if r.loss and r.loss.totals %}<section class="panel"><h2>损失台账</h2><div class="kpi low" style="border:0;padding:0"><div class="v">{{ r.loss.totals.lost_yuan|num(0) }}<small>元</small></div><div class="l">累计未修复 ≈ {{ r.loss.totals.lost_kwh|num(0) }} kWh</div></div></section>{% endif %}
 {% if r.review and r.review.advice %}<section class="panel"><h2>阈值调优建议</h2><p class="small">{{ r.review.advice }}</p></section>{% endif %}
 {% if r.alerts %}<section class="panel"><h2>告警</h2>{% for a in r.alerts %}<div class="alert"><b>{{a.source}}</b> {{a.message}}</div>{% endfor %}</section>{% endif %}
</div></div>{% endif %}
{% endblock %}"""


AUTONOMY = r"""{% extends "base.html" %}{% set active='autonomy' %}{% block title %}自主运行{% endblock %}{% block body %}
<div class="top"><h1>自主运行</h1><span class="sub">系统自己在调什么、为什么、怎么撤回</span></div>
<div class="grid cols-3-1">
<div class="grid gap-7">
 <section class="panel"><h2>派单门控 <span class="hint">配置 {{ cfg_mode }} · 连续 {{ gate.streak or 0 }}/{{ open_days }} 天达标后放开，恶化立即收回</span></h2>
  <p><span class="chip {% if gate.effective=='auto' %}ok{% else %}warn{% endif %}">当前 {{ '自动派单' if gate.effective=='auto' else '草稿待人工确认' }}</span>
   <span class="small muted">{{ gate.reason or '' }}{% if gate.since %} · 自 {{ gate.since }}{% endif %}</span></p>
  {% if gate.history %}<table><tbody>{% for h in gate.history|reverse %}<tr><td class="small muted" style="width:90px">{{h.date}}</td><td class="small">{{h.event}}</td></tr>{% endfor %}</tbody></table>{% else %}<p class="empty">尚无开合记录</p>{% endif %}
 </section>
 <section class="panel"><h2>阈值自调参 <span class="hint">{{ autotune.mode }} · 影子回放考试达标才生效 · 生效后确认率下跌自动回滚</span></h2>
  <p class="small">当前运行口径：{% for k,v in current.items() %}<code>{{k.split('.')[-1]}}={{v}}</code> {% endfor %}
   {% if overrides %}<span class="chip info">覆盖层生效中</span>{% else %}<span class="chip">使用 config.yaml 口径</span>{% endif %}</p>
  {% if tuning_decision %}<div class="why small">{{ tuning_decision }}</div>{% endif %}
  <table class="mt-4"><thead><tr><th>日期</th><th>参数</th><th>变更</th><th>状态</th><th>原因</th></tr></thead><tbody>
  {% for c in changes %}<tr><td class="small">{{c.run_date}}</td><td class="id">{{c.param.split('.')[-1]}}</td><td>{{c.old_value}} → {{c.new_value}}</td>
   <td><span class="chip {% if c.status=='applied' %}ok{% elif c.status=='rolled_back' %}bad{% else %}info{% endif %}">{{ {'applied':'已生效','rolled_back':'已回滚','proposed':'提议','deferred':'冷却中'}.get(c.status, c.status) }}</span></td><td class="small muted">{{c.reason}}</td></tr>
  {% else %}<tr><td colspan="5" class="empty">尚无参数变更（复核样本够了才会动）</td></tr>{% endfor %}</tbody></table>
 </section>
 <section class="panel"><h2>模型生命周期 <span class="hint">按时间留出最近 25% 标注考试，不低于规则代理/现役才上线；线上一致率落后 → 自动降级</span></h2>
  {% if live %}<p class="small">近 30 天与复核结论一致率：模型 <b>{{ (live.model*100)|num(0) }}%</b> vs 规则代理 <b>{{ (live.rule_proxy*100)|num(0) }}%</b>（n={{ live.n }}）</p>{% endif %}
  <table><thead><tr><th>版本</th><th>训练于</th><th class="num">标注数</th><th>状态</th><th>留出集考试（挑战者 / 规则 / 现役）</th></tr></thead><tbody>
  {% for m in models %}<tr><td class="id">{{m.model_version}}</td><td class="small">{{m.trained_at[:16]}}</td><td class="num">{{m.n_labels}}</td>
   <td><span class="chip {% if m.status=='active' %}ok{% elif m.status in ('rejected','demoted') %}bad{% else %}{% endif %}">{{ {'active':'现役','rejected':'未过考','retired':'已退役','demoted':'已降级'}.get(m.status or '', m.status or '—') }}</span></td>
   <td class="small muted">{{ m.exam }}</td></tr>
  {% else %}<tr><td colspan="5" class="empty">规则代理（标注 {{ n_labels }} / {{ min_labels }} 条，够了自动训练）</td></tr>{% endfor %}</tbody></table>

  {% if cold and cold.stations %}
  <h2 class="mt-9">冷启动盘点<span class="hint">晴好天基线样本不足 {{ cold.min_clear_days }} 天时，分级只到 D</span></h2>
  <table><thead><tr><th>电站</th><th>组串</th><th>冷启动</th><th>占比</th><th>最多已积累</th><th>还差</th></tr></thead><tbody>
  {% for c in cold.stations %}<tr><td class="id">{{ c.station_id }}</td><td class="num">{{ c.n_strings }}</td>
    <td class="num {% if c.n_cold %}neg{% endif %}">{{ c.n_cold }}</td><td class="num">{{ '%.0f%%' % (c.cold_ratio * 100) }}</td>
    <td class="num">{{ c.best_days }} 天</td><td class="num">{{ c.need_days }} 天</td></tr>{% endfor %}
  </tbody></table>
  <p class="small muted mt-3">{% if cold.ready %}全部组串已完成基线积累，分级结论不再受冷启动限制。{% else %}共 {{ cold.n_cold }} 条组串仍在冷启动：这段时间的告警偏保守是正常的，等晴好天攒够会自动解除。{% endif %}</p>
  {% endif %}

  {% if calib and calib.buckets %}
  <h2 class="mt-9">模型置信校准<span class="hint">说 80% 准的事，实际对了多少</span></h2>
  <table><thead><tr><th>置信区间</th><th>样本</th><th>实际确认率</th><th>平均置信</th></tr></thead><tbody>
  {% for b in calib.buckets %}<tr><td>{{ b.label }}</td><td class="num">{{ b.n }}</td>
    <td class="num {% if b.actual < b.mean_conf - 0.15 %}neg{% endif %}">{{ '%.0f%%' % (b.actual * 100) }}</td>
    <td class="num">{{ '%.0f%%' % (b.mean_conf * 100) }}</td></tr>{% endfor %}
  </tbody></table>
  <p class="small muted mt-3">整体：平均置信 {{ '%.0f%%' % (calib.mean_conf * 100) }} · 实际确认 {{ '%.0f%%' % (calib.actual * 100) }} ·
    {% if calib.overconfidence > 0.1 %}<b class="neg">过度自信 {{ '%.0f' % (calib.overconfidence * 100) }} 个百分点</b>，建议保持人工复核、先别放开自动派单
    {% elif calib.overconfidence < -0.1 %}偏保守 {{ '%.0f' % (calib.overconfidence * 100) }} 个百分点，可考虑放宽置信门槛
    {% else %}校准良好（偏差 {{ '%.0f' % (calib.overconfidence * 100) }} 个百分点内）{% endif %}（样本 {{ calib.n }} 条）</p>
  {% endif %}
 </section>
</div>
<div class="grid gap-7 align-start">
 <section class="panel"><h2>健康自检 <span class="hint">{{ health_date or '—' }}</span></h2>
  {% for c in health %}<div class="alert hstack"><span class="chip {% if c.status=='ok' %}ok{% elif c.status=='fail' %}bad{% else %}warn{% endif %}">{{c.status}}</span><span class="small"><b>{{c.name}}</b> {{c.detail}}</span></div>{% else %}<p class="empty">跑过一次巡检后出现</p>{% endfor %}
 </section>
 <section class="panel"><h2>数据接入自愈</h2>{% for i in ingest %}<div class="small" class="mb-2"><b>{{i.station_id}}</b> 最后数据 {{ i.last or '—' }}{% if i.failures %} · <span class="chip bad">连续失败 {{i.failures}}</span>{% endif %}</div>{% else %}<p class="empty">无电站</p>{% endfor %}</section>
 <section class="panel"><h2>已推送的关键事件</h2>{% for a in pushed %}<div class="alert small"><b>{{a.run_date}}</b> {{a.message}}</div>{% else %}<p class="empty">尚无推送</p>{% endfor %}</section>
</div></div>
{% endblock %}"""

HEATMAP_LEGEND = """<div class="legend"><span><i style="background:var(--c-cell-ok)"></i>偏差 &gt; -3%</span><span><i style="background:var(--c-cell-watch)"></i>−5% &lt; 偏差 ≤ −3%</span><span><i style="background:var(--c-cell-low)"></i>−15% &lt; 偏差 ≤ −5%</span><span><i style="background:var(--c-cell-bad)"></i>−50% &lt; 偏差 ≤ −15%</span><span><i style="background:var(--c-cell-dead)"></i>0 电流 / 偏差 ≤ −50%</span><span><i style="background:var(--c-cell-sampled)"></i>已采样 · 待基线</span><span><i style="background:var(--c-cell-na)"></i>无数据</span><span><i class="ring"></i>A 级在办</span><span><i class="ringb"></i>B 级在办</span><span>点格子看单串详情</span></div>"""

AUDIT = r"""{% extends "base.html" %}{% set active='audit' %}{% block title %}操作审计{% endblock %}{% block body %}
{% from "macros.html" import pager %}
<div class="top"><h1>操作审计</h1><span class="sub">谁、什么时候、对哪个对象做了什么——复核/派单/关单/静默开关都留痕</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button><a class="btn sm no-print" href="/report/{{ date }}.xlsx">导出 Excel</a></div></div>
<form class="filters" method="get" action="/audit">
 <label class="field">操作人<select name="actor" onchange="this.form.submit()"><option value="">全部</option>{% for a in actors %}<option value="{{ a }}" {% if a==actor %}selected{% endif %}>{{ a }}</option>{% endfor %}</select></label>
 <label class="field grow">动作<input type="text" name="action" value="{{ action }}" placeholder="例如 review / workorder / intervals"></label>
 <button class="sm">查询</button>
</form>
<section class="panel table-panel">
 <table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>详情</th><th>来源</th></tr></thead><tbody>
 {% for r in rows %}<tr><td class="small">{{ r.at }}</td><td>{{ r.actor }}</td>
  <td><span class="chip {% if 'reject' in r.action or 'switch' in r.action %}warn{% elif 'confirm' in r.action or 'close' in r.action %}ok{% else %}info{% endif %}">{{ r.action }}</span></td>
  <td class="small">{{ r.target }}</td><td class="small muted">{{ r.detail }}</td><td class="small muted">{{ r.ip }}</td></tr>
 {% else %}<tr><td colspan="6"><p class="empty">还没有审计记录（执行复核/派单等操作后出现）</p></td></tr>{% endfor %}
 </tbody></table>
</section>
{{ pager(page, (total // per_page) + (1 if total % per_page else 0), total, base) }}
{% endblock %}"""

USERS = r"""{% extends "base.html" %}{% set active='users' %}{% block title %}账户管理{% endblock %}{% block body %}
<div class="top"><h1>账户管理</h1><span class="sub">按人账户：谁在用、什么角色、最近有没有操作（增删在 config.yaml 的 web.users）</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>

<div class="kpis">
 <div class="kpi"><div class="v">{{ accounts|length }}</div><div class="l">账户数</div></div>
 <div class="kpi"><div class="v">{{ admins }}</div><div class="l">管理员</div></div>
 <div class="kpi"><div class="v">{{ viewers }}</div><div class="l">只读</div></div>
 <div class="kpi {% if silent %}low{% endif %}"><div class="v">{{ silent }}</div><div class="l">近 30 天无操作账户</div></div>
</div>

<section class="panel table-panel">
 <table><thead><tr><th>姓名</th><th>角色</th><th>口令</th><th class="num">近 30 天操作</th><th>最近操作</th></tr></thead><tbody>
 {% for a in accounts %}<tr>
  <td>{{ a.name }}</td>
  <td><span class="chip {% if a.role=='admin' %}info{% else %}warn{% endif %}">{{ a.role }}</span></td>
  <td class="small muted">{{ a.masked }}</td>
  <td class="num">{{ a.count }}</td>
  <td class="small">{{ a.last_at or '—' }} {% if a.last_action %}<span class="muted">· {{ a.last_action }}</span>{% endif %}</td>
 </tr>{% else %}<tr><td colspan="5"><p class="empty">还没有配置按人账户：当前使用共享口令（web.users 为空）</p></td></tr>{% endfor %}
 </tbody></table>
</section>

<section class="panel section-gap"><h2>怎么增删账户</h2>
<pre class="small" style="margin:0"><code># config.yaml
web:
  users:
    - {name: 张三, token: &lt;长随机串&gt;, role: admin}
    - {name: 李四, token: &lt;另一个长随机串&gt;, role: viewer}</code></pre>
<p class="small muted mt-4">改完重启控制台生效（launchctl kickstart -k gui/$(id -u)/com.pvdiag.web）。吊销某人 = 删掉他那一条；他的历史操作仍在审计里可查。</p>
<p class="small muted"><a href="/audit.csv">导出全部审计 CSV</a> · <a href="/audit">按人/动作筛选审计</a></p>
</section>
{% endblock %}"""

PAGER = r"""{% macro pager(page, pages, total, base) %}
{% if pages > 1 %}<div class="pager no-print">
  {% if page > 1 %}<a class="btn sm" href="{{ base }}&page={{ page - 1 }}">← 上一页</a>{% endif %}
  <span class="muted small">第 {{ page }} / {{ pages }} 页 · 共 {{ total }} 条</span>
  {% if page < pages %}<a class="btn sm" href="{{ base }}&page={{ page + 1 }}">下一页 →</a>{% endif %}
</div>{% endif %}
{% endmacro %}"""

TEMPLATES = {"station.html": STATION, "macros.html": PAGER, "audit.html": AUDIT, "users.html": USERS, "heatmap_legend.html": HEATMAP_LEGEND, "base.html": BASE, "autonomy.html": AUTONOMY, "index.html": INDEX, "strings.html": STRINGS, "string.html": STRING, "review.html": REVIEW,
             "suspect.html": SUSPECT, "workorders.html": WORKORDERS, "workorder.html": WORKORDER, "report.html": REPORT}

TEMPLATES["interval_reports.html"] = r"""{% extends "base.html" %}{% set active="interval_reports" %}{% block title %}周期简报{% endblock %}{% block body %}
<div class="top"><h1>周期简报</h1><form method="get"><select name="period" onchange="this.form.submit()">{% for k,label in [('day','日报'),('week','周报'),('month','月报')] %}<option value="{{k}}" {% if kind==k %}selected{% endif %}>{{label}}</option>{% endfor %}</select></form>
{% if dates %}<form method="get"><input type="hidden" name="period" value="{{kind}}"><select name="end" onchange="this.form.submit()">{% for d in dates %}<option {% if d==report.end_day %}selected{% endif %}>{{d}}</option>{% endfor %}</select></form>{% endif %}</div>
{% if report %}<section class="panel"><h2>{{report.start_day}} 至 {{report.end_day}}</h2><p class="muted">生成于 {{report.generated_at}}。完整率按已评估的通道时槽计算。</p>
<table><thead><tr><th>电站</th><th>有判定的天数</th><th>采集完整率</th><th>冻结 / 越限槽</th><th>到达预警</th><th>即时通知流程</th><th>已签收 / 误报 / 已复测闭环</th></tr></thead><tbody>
{% for s in rows %}<tr><td>{{s.name or s.station_id}}</td><td>{{s.days}}</td><td>{% if s.expected %}{{(100*s.received/s.expected)|num(1)}}%{% else %}暂无覆盖{% endif %}</td><td>{{s.frozen}} / {{s.invalid}}</td><td>{{s.warnings}}</td><td>{{s.live}}</td><td>{{s.acknowledged}} / {{s.false_alarms}} / {{s.verified}}</td></tr>{% endfor %}</tbody></table></section>
{% else %}<section class="panel"><p>尚无本周期简报。系统在每日 08:00 后首次巡检汇总前一日，每周一和每月一日同时汇总上周、上月。</p></section>{% endif %}{% endblock %}"""
