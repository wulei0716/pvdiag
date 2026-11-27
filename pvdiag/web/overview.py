"""运行总览（管理视图 + 技术视图同屏）。

为什么单独一页：原来看板是"今天"的快照（热力图 + 待办），管理者看不出趋势和钱，
技术员看不出管道有没有在跑。这里把三个问题一次回答清楚：
  1. 现在有多糟、值多少钱（KPI + 各站损失 + 最贵的 10 个组串）
  2. 在变好还是变坏（近 30 天新增案例趋势、近 8 周复核确认率）
  3. 系统本身健康吗（每站数据新鲜度、智能体运行状态、模型/门控）
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, List

import pandas as pd
from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from ..agents.loss import LossAgent
from ..agents.review import ReviewAgent
from ..station_admin import station_summary
from .svgchart import calendar_heatmap, funnel_steps, hbar_chart, line_chart

OVERVIEW_TEMPLATE = r"""{% extends "base.html" %}{% set active='overview' %}{% block title %}运行总览{% endblock %}{% block body %}
<div class="top"><h1>运行总览</h1><span class="sub">{{ latest or '—' }} · 3 秒读懂这套系统在干什么、值多少钱</span>
  <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>

<div class="onb" id="onb">
  <div class="onb-title">第一次用？三个地方就够：</div>
  <ol class="onb-steps">
    <li><a href="/">今日看板</a>：每站组串热力图 + 待办，红/橙＝要处理的串</li>
    <li><a href="/review">复核队列</a>：系统判的异常等人确认，可批量处理</li>
    <li><a href="/funnel">闭环漏斗</a>：发现→复核→派单→完工→复查，看卡在哪一层</li>
  </ol>
  <button type="button" class="linklike" onclick="(function(){try{localStorage.setItem('pv-onb','1')}catch(e){};document.documentElement.classList.add('onb-off')})()">知道了，不再显示</button>
</div>

<div class="kpis">
  <div class="kpi fault"><div class="v">{{ (kpi.lost_yuan or 0) | num(0) }}<small>元</small></div><div class="l">待修复损失（累计）</div></div>
  <div class="kpi ok"><div class="v">{{ (kpi.recovered_yuan or 0) | num(0) }}<small>元</small></div><div class="l">已挽回损失</div></div>
  <div class="kpi low"><div class="v">{{ kpi.open_cases }}</div><div class="l">在办案例</div></div>
  <div class="kpi"><div class="v">{{ pending_n }}</div><div class="l">待复核（人工确认）</div></div>
  <div class="kpi"><div class="v">{{ kpi.confirm_rate_pct }}</div><div class="l">近 30 天复核确认率</div></div>
  <div class="kpi"><div class="v">{{ kpi.fresh_text }}</div><div class="l">数据新鲜度（最差站）</div></div>
</div>

<section class="grid cols-2">
  <div class="panel"><h2>近 30 天：每天新增异常案例<span class="hint">按分级；A=硬故障 B=持续低发 C=档案/朝向 D=观察</span></h2>
    {{ chart_cases | safe }}</div>
  <div class="panel"><h2>各电站：还没修回来的损失<span class="hint">按金额排序</span></h2>
    {{ chart_station_loss | safe }}</div>
</section>

<section class="grid cols-2" style="margin-top:var(--sp-7)">
  <div class="panel"><h2>近 8 周：复核确认率<span class="hint">确认率低 = 规则偏松，该收紧阈值</span></h2>
    {{ chart_confirm | safe }}</div>
  <div class="panel"><h2>最贵的 10 个案例<span class="hint">先修这些</span></h2>
    {{ chart_top | safe }}</div>
  <div class="panel"><h2>在办案例：原因分布<span class="hint">哪类故障最常见，决定备件与人力</span></h2>
    {{ chart_cause | safe }}</div>
</section>

{% if risks %}<section class="panel" style="margin-top:var(--sp-7)"><h2>最先会出事的通道<span class="hint">近 30 个晴好天线性回归外推，只看趋势稳的</span></h2>
  <table><thead><tr><th>通道</th><th>风险</th><th>预计跌破</th><th>当前偏差</th><th>恶化速度</th><th>可信度</th></tr></thead><tbody>
  {% for r in risks %}<tr><td class="id">{{ r.string_id }}</td>
    <td><span class="chip {% if r.risk in ('已越限','高') %}warn{% else %}dim{% endif %}">{{ r.risk }}</span></td>
    <td>{% if r.eta_days is not none %}{{ r.eta_days }} 天{% else %}—{% endif %}</td>
    <td class="num">{{ '%.1f%%' % ((r.current_dev or 0) * 100) }}</td>
    <td class="num">{{ '%.2f%%/天' % (r.slope_pct_per_day or 0) }}</td>
    <td>{{ r.confidence }}</td></tr>{% endfor %}
  </tbody></table></section>{% endif %}

<section class="grid cols-2" style="margin-top:var(--sp-7)">
  <div class="panel"><h2>数据与管道健康<span class="hint">技术视图：每站最后数据、连续失败、智能体状态</span></h2>
    <table><thead><tr><th>电站</th><th>最后数据</th><th>时延</th><th>状态</th><th>拉数失败</th></tr></thead><tbody>
    {% for s in stations_health %}<tr><td class="id"><a href="/station/{{ s.station_id }}">{{ s.station_id }}</a></td><td>{{ s.latest_feature or '—' }}</td>
      <td>{{ s.lag_days if s.lag_days is not none else '—' }} 天</td>
      <td><span class="chip {% if s.fresh %}ok{% elif s.has_data %}warn{% else %}dim{% endif %}">{{ s.state }}</span></td>
      <td>{{ s.ingest_failures }}</td></tr>{% endfor %}
    </tbody></table>
    <p class="small muted" style="margin-top:var(--sp-4)">智能体：{% for a in agents %}<span class="chip {% if a.status=='ok' %}ok{% elif a.status=='warn' %}warn{% else %}dim{% endif %}">{{ a.agent }}·{{ a.status }}</span> {% endfor %}</p>
    <p class="small muted">模型 {{ tech.model }} · 标注 {{ tech.labels }} 条 · 派单门控 {{ tech.gate_effective }}（配置 {{ tech.gate_mode }}）</p>
  </div>
  <div class="panel"><h2>这套系统怎么工作<span class="hint">一句话：同一时刻横向比、同类天气纵向比，异常才报</span></h2>
    {% for step in pipeline %}<div class="flow"><b>{{ step.n }}</b><div><div>{{ step.title }}</div><div class="small muted">{{ step.desc }}</div></div></div>{% endfor %}
    <p class="small muted" style="margin-top:var(--sp-3)">判定口径：晴好天 11:30–13:30 同逆变器各串电流互比，偏离 ≥5% 且连续 2 个晴好天才判 B；
      阴影/积灰/朝向等用"曲线形状"和"晴天/阴天是否重现"区分；一切结论都能追到当日曲线与档案。</p>
  </div>
</section>
{% endblock %}"""


def _daily_case_series(store, days: int = 30) -> Dict:
    from ..clock import today as _today
    since = (_today() - timedelta(days=days - 1)).isoformat()
    rows = store.query("SELECT date, grade, COUNT(*) n FROM suspects WHERE date>=? GROUP BY date, grade", (since,))
    labels = sorted({str(d) for d in rows["date"]}) if not rows.empty else []
    series = []
    for grade in ("A", "B", "C", "D"):
        m = rows[rows["grade"] == grade].set_index("date")["n"].to_dict() if not rows.empty else {}
        series.append({"label": f"{grade} 级", "data": [int(m.get(d, 0)) for d in labels]})
    return {"labels": [d[5:] for d in labels], "series": series}


def _weekly_confirm_rate(store, weeks: int = 8) -> Dict:
    from ..clock import today as _today
    since = (_today() - timedelta(weeks=weeks)).isoformat()
    rows = store.query("SELECT reviewed_at, decision FROM reviews "
                       "WHERE decision IN ('confirm','modify','reject') AND reviewed_at>=? ORDER BY reviewed_at", (since,))
    if rows.empty:
        return {"labels": [], "rates": []}
    df = rows.copy()
    df["week"] = pd.to_datetime(df["reviewed_at"]).dt.to_period("W").astype(str)
    g = df.groupby("week")["decision"].apply(lambda s: float((s != "reject").mean()))
    return {"labels": [w.split("/")[-1] for w in g.index.tolist()], "rates": [round(float(v) * 100, 1) for v in g.tolist()]}


def overview_router(store, settings, render):
    router = APIRouter()

    @router.get("/overview", response_class=HTMLResponse)
    def overview():
        latest_report = {}
        try:
            latest = store.scalar("SELECT MAX(date) FROM daily_features")
            p = settings.reports_dir / str(latest) / "report.json"
            if latest and p.exists():
                import json
                latest_report = json.loads(p.read_text(encoding="utf-8"))
        except Exception:                      # 报告只是锦上添花，读不到不影响页面
            latest_report = {}
        board = latest_report.get("board", {}) or {}
        loss = LossAgent.ledger_summary(store, zero_current_a=settings.thresholds.zero_current_a)
        totals = loss.get("totals", {}) or {}
        stats = ReviewAgent.stats(store)
        health = station_summary(store, stale_days=settings.ingest.stale_data_alert_days)
        health_records = health.to_dict("records") if not health.empty else []
        worst = min(health_records, key=lambda r: (r.get("lag_days") if r.get("lag_days") is not None else 999)) \
            if health_records else None

        cases = _daily_case_series(store)
        chart_cases = line_chart(cases["labels"], cases["series"], "每天新增案例（按分级）", "件", label_every=5) \
            if cases["labels"] else '<p class="empty">还没有案例数据</p>'

        by_station = loss.get("by_station") or {}
        chart_station_loss = hbar_chart(
            [{"label": k, "value": v["lost_yuan"], "color": "var(--c-fault)"} for k, v in by_station.items()],
            unit=" 元") if by_station else '<p class="empty">没有未修复损失</p>'

        weekly = _weekly_confirm_rate(store)
        chart_confirm = line_chart(weekly["labels"], [{"label": "确认率 %", "data": weekly["rates"]}],
                                   "每周确认率（%）", "%") if weekly["labels"] else '<p class="empty">还没有人工复核记录</p>'

        cause_rows = store.query(
            "SELECT rule_cause, COUNT(*) n FROM suspects WHERE status IN ('open','reviewing','confirmed','dispatched') "
            "AND grade!='已备案' GROUP BY rule_cause ORDER BY n DESC LIMIT 10")
        chart_cause = hbar_chart([{"label": r.rule_cause, "value": int(r.n)} for r in cause_rows.itertuples()],
                                 unit=" 个") if not cause_rows.empty else '<p class="empty">没有在办案例</p>'
        top = (loss.get("by_case") or [])[:10]
        chart_top = hbar_chart([{"label": (c.get("string_id") or "整机").replace("inv:", "整机 "), "value": c["lost_yuan"]}
                                for c in top], unit=" 元") if top else '<p class="empty">没有在办案例的损失</p>'

        agents = []
        try:
            latest_run = store.scalar("SELECT MAX(run_date) FROM pipeline_runs")
            if latest_run:
                agents = store.query(
                    "SELECT agent, status FROM pipeline_runs WHERE run_date=? AND run_id IN "
                    "(SELECT MAX(run_id) FROM pipeline_runs WHERE run_date=? GROUP BY agent) ORDER BY run_id",
                    (latest_run, latest_run)).to_dict("records")
        except Exception:
            agents = []

        pipeline = [
            {"n": "1", "title": "接入", "desc": "云平台/CSV 拉取 5 分钟明细，自动补缺口、失败降级、配额规划"},
            {"n": "2", "title": "归一化互比", "desc": "晴好天中午窗口，同逆变器各串电流中位数互比（辐照/温度天然抵消）"},
            {"n": "3", "title": "曲线签名分型", "desc": "凹陷/停机/钉死/电压异位/跟踪卡滞/朝向拟合——形状决定原因"},
            {"n": "4", "title": "规则 + 模型判定", "desc": "可解释规则起步，标注够了自动训练、考试达标才上线"},
            {"n": "5", "title": "人工复核", "desc": "确认/驳回成为标注，反向调阈值与训练模型"},
            {"n": "6", "title": "工单闭环", "desc": "按屋面合并、优先级排序、门控自动开合、处理后复查归零"},
            {"n": "7", "title": "损失台账", "desc": "按电价与峰谷时段算钱，回答「值不值得派人」"},
        ]
        kpi = {"lost_yuan": totals.get("lost_yuan"), "recovered_yuan": (board.get("kpi") or {}).get("recovered_yuan"),
               "open_cases": (board.get("kpi") or {}).get("open_cases") or len(loss.get("by_case") or []),
               "confirm_rate_pct": (f"{stats['confirm_rate']:.0%}" if stats.get("confirm_rate") is not None else "—"),
               "fresh_text": (f"{worst['lag_days']} 天前" if worst and worst.get("lag_days") is not None else "—")}
        from ..insights import risk_board
        try:
            risks = risk_board(store, settings, limit=10)
        except Exception:                       # 预测是加分项，坏了不影响主页面
            risks = []
        model_info = board.get("model") or {}
        gate = board.get("auto_dispatch_gate") or {}
        tech = {"model": model_info.get("active") or "规则代理",
                "labels": model_info.get("n_labels") or 0,
                "gate_effective": gate.get("effective") or "draft",
                "gate_mode": gate.get("mode") or settings.dispatch.mode}
        return render("overview.html", kpi=kpi, tech=tech, chart_cases=chart_cases, chart_station_loss=chart_station_loss,
                      chart_confirm=chart_confirm, chart_top=chart_top, chart_cause=chart_cause,
                      stations_health=health_records,
                      agents=agents, board=board, pipeline=pipeline, risks=risks, overview=True)

    @router.get("/calendar", response_class=HTMLResponse)
    def calendar_page(station: str = "", month: str = ""):
        stations = store.stations()
        if stations.empty:
            return render("calendar.html", station="", months=[], cal_loss="", cal_cases="",
                          month_total_yuan=0, month_cases=0, peak_day="—", peak_yuan=0)
        sid = station or stations["station_id"].iloc[0]
        from ..clock import today as _today
        months = _month_options(store) or [_today().isoformat()[:7]]
        mon = month or months[0]
        loss, cases = _calendar_series(store, sid, mon)
        y, m = int(mon[:4]), int(mon[5:7])
        peak_day, peak_yuan = ("—", 0.0)
        if loss:
            peak_day = max(loss, key=loss.get)
            peak_yuan = loss[peak_day]
        return render("calendar.html", station=sid, months=months,
                      cal_loss=calendar_heatmap(loss, y, m, title=f"{mon} 损失", unit=" 元"),
                      cal_cases=calendar_heatmap(cases, y, m, title=f"{mon} 新增案例", unit=" 件"),
                      month_total_yuan=sum(loss.values()), month_cases=int(sum(cases.values())),
                      peak_day=peak_day, peak_yuan=peak_yuan)

    @router.get("/health", response_class=HTMLResponse)
    def health_page():
        latest_day = store.scalar("SELECT MAX(run_date) FROM health_checks")
        summary = None
        latest = []
        if latest_day:
            summary = {"ok": int(store.scalar("SELECT COUNT(*) FROM health_checks WHERE run_date=? AND status='ok'", (latest_day,)) or 0),
                       "warn": int(store.scalar("SELECT COUNT(*) FROM health_checks WHERE run_date=? AND status='warn'", (latest_day,)) or 0),
                       "fail": int(store.scalar("SELECT COUNT(*) FROM health_checks WHERE run_date=? AND status='fail'", (latest_day,)) or 0)}
            latest = store.query(
                "SELECT name,status,detail FROM health_checks WHERE run_date=? "
                "ORDER BY CASE status WHEN 'fail' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, check_id", (latest_day,)).to_dict("records")
        days = store.query("SELECT DISTINCT run_date FROM health_checks ORDER BY run_date DESC LIMIT 30")["run_date"].tolist()
        days = sorted(days)
        per_day = store.query(
            "SELECT run_date, SUM(CASE WHEN status='fail' THEN 1 ELSE 0 END) f, "
            "SUM(CASE WHEN status='warn' THEN 1 ELSE 0 END) w FROM health_checks GROUP BY run_date")
        fmap = dict(zip(per_day["run_date"], per_day["f"])) if not per_day.empty else {}
        wmap = dict(zip(per_day["run_date"], per_day["w"])) if not per_day.empty else {}
        trend = line_chart([d[5:] for d in days],
                           [{"label": "失败", "data": [int(fmap.get(d, 0)) for d in days]},
                            {"label": "提醒", "data": [int(wmap.get(d, 0)) for d in days]}],
                           "每日失败/提醒项数", "项", label_every=5) if days else '<p class="empty">还没有自检记录（先跑 pvdiag doctor）</p>'
        fails = store.query(
            "SELECT name, COUNT(*) n, MAX(run_date) last FROM health_checks WHERE status='fail' "
            "GROUP BY name ORDER BY n DESC LIMIT 10").to_dict("records")
        recent = store.query("SELECT run_date, SUM(CASE WHEN status='fail' THEN 1 ELSE 0 END) f FROM health_checks "
                             "GROUP BY run_date ORDER BY run_date DESC LIMIT 30").to_dict("records")
        days_clean = 0
        for r in recent:
            if (r["f"] or 0) > 0:
                break
            days_clean += 1
        return render("health.html", latest_day=latest_day, summary=summary, latest=latest, trend=trend,
                      fails=fails, days_clean=days_clean,
                      checks_total=(summary["ok"] + summary["warn"] + summary["fail"]) if summary else 0)

    @router.get("/timeline", response_class=HTMLResponse)
    def timeline_page(station: str = "", day: str = ""):
        stations = store.stations()
        if stations.empty:
            return render("timeline.html", station="", days=[], day="", timeline="", rows=[])
        sid = station or stations["station_id"].iloc[0]
        days = store.query("SELECT DISTINCT substr(opened_at,1,10) d FROM interval_events WHERE station_id=? "
                           "ORDER BY d DESC LIMIT 14", (sid,))["d"].tolist()
        chosen = day or (days[0] if days else "")
        rows = store.query(
            "SELECT target_id, kind, opened_at, last_at, state, severity, withdrawn FROM interval_events "
            "WHERE station_id=? AND (substr(opened_at,1,10)=? OR substr(COALESCE(last_at,opened_at),1,10)=?) "
            "ORDER BY opened_at LIMIT 60", (sid, chosen, chosen)).to_dict("records") if chosen else []
        for r in rows:
            r["color"] = ("var(--c-dim)" if r["withdrawn"] else "var(--c-ok)" if r["state"] == "recovered"
                          else "var(--c-fault)" if r["severity"] == 1 else "var(--c-low)")
        # 手机端：横向 24h 时间轴太挤，改成"每行一条 + 内嵌时长条"的列表
        from datetime import datetime as _dt
        vt_rows = []
        for r in rows:
            try:
                start = _dt.fromisoformat(str(r["opened_at"]))
                end = _dt.fromisoformat(str(r.get("last_at") or r["opened_at"]))
            except ValueError:
                continue
            if end < start:
                end = start
            left = max(0.0, min(1.0, (start.hour * 3600 + start.minute * 60) / 86400.0))
            span = max(0.004, min(1.0 - left, (end - start).total_seconds() / 86400.0))
            vt_rows.append({**r, "start_hm": start.strftime("%H:%M"), "end_hm": end.strftime("%H:%M"),
                            "left_pct": round(left * 100, 2), "width_pct": round(span * 100, 2),
                            "duration_min": int((end - start).total_seconds() // 60)})
        from .svgchart import event_timeline
        return render("timeline.html", station=sid, days=days, day=chosen, vt=vt_rows,
                      timeline=event_timeline(rows, chosen) if chosen else '<p class="empty">没有事件</p>', rows=rows)

    @router.get("/funnel", response_class=HTMLResponse)
    def funnel_page(days: int = 60):
        from ..insights import preventive_candidates
        steps, dwells = _funnel_data(store, days=max(7, min(days, 365)))
        try:
            preventive = preventive_candidates(store, settings, limit=8)
        except Exception:
            preventive = []
        return render("funnel.html", days=days, funnel=funnel_steps(steps), dwells=dwells,
                      stale=_stale_cases(store), preventive=preventive)

    @router.post("/preventive/create")
    def preventive_create():
        from ..insights import create_preventive_drafts
        create_preventive_drafts(store, settings, limit=20)
        return RedirectResponse("/workorders", status_code=303)

    return router


OVERVIEW_TEMPLATES = {"overview.html": OVERVIEW_TEMPLATE}


CALENDAR_TEMPLATE = r"""{% extends "base.html" %}{% set active='calendar' %}{% block title %}月度日历{% endblock %}{% block body %}
<div class="top"><h1>月度日历</h1><span class="sub">哪天在漏钱、哪天出的问题多，一眼看全</span>
  <div class="right"><form method="get"><select name="station" onchange="this.form.submit()">
    {% for s in stations %}<option value="{{ s.station_id }}" {% if s.station_id==station %}selected{% endif %}>{{ s.name }}</option>{% endfor %}
  </select><select name="month" onchange="this.form.submit()">
    {% for m in months %}<option value="{{ m }}" {% if m==month %}selected{% endif %}>{{ m }}</option>{% endfor %}
  </select></form></div></div>
<section class="grid cols-2">
  <div class="panel"><h2>每日损失（元）<span class="hint">颜色越深 = 那天漏的钱越多</span></h2>{{ cal_loss | safe }}
    <p class="small muted">本月合计 {{ month_total_yuan | num(0) }} 元 · 峰值 {{ peak_day }}（{{ peak_yuan | num(0) }} 元）</p></div>
  <div class="panel"><h2>每日新增案例（件）<span class="hint">看问题是什么时候冒出来的</span></h2>{{ cal_cases | safe }}
    <p class="small muted">本月合计 {{ month_cases }} 件</p></div>
</section>
{% endblock %}"""

FUNNEL_TEMPLATE = r"""{% extends "base.html" %}{% set active='funnel' %}{% block title %}闭环漏斗{% endblock %}{% block body %}
<div class="top"><h1>闭环漏斗</h1><span class="sub">近 {{ days }} 天：从发现到复查归零，卡在哪一层一眼看得见</span></div>
<section class="panel">{{ funnel | safe }}
  <p class="small muted" style="margin-top:var(--sp-4)">转化率低于 60% 的一层通常就是瓶颈：复核层低=通知/人手问题，派单层低=门控或路由问题，
    完工层低=现场排期问题，复查层低=修了没修好。</p></section>
<section class="grid cols-2" style="margin-top:var(--sp-7)">
  <div class="panel"><h2>各层中位停留<span class="hint">从上一层到这层用了多久</span></h2>
    <table><thead><tr><th>环节</th><th>中位天数</th><th>样本</th></tr></thead><tbody>
    {% for d in dwells %}<tr><td>{{ d.label }}</td><td class="num">{{ '%.1f' % d.days if d.days is not none else '—' }}</td><td class="num">{{ d.n }}</td></tr>{% endfor %}
    </tbody></table></div>
  {% if preventive %}<div class="panel"><h2>预防性维护建议<span class="hint">还没坏，但按趋势会坏</span></h2>
    <table><thead><tr><th>通道</th><th>预计跌破</th><th>恶化速度</th><th>可信度</th></tr></thead><tbody>
    {% for r in preventive %}<tr><td class="id">{{ r.string_id }}</td><td>{{ r.eta_days }} 天</td>
      <td class="num">{{ '%.2f%%/天' % r.slope_pct_per_day }}</td><td>{{ r.confidence }}</td></tr>{% endfor %}
    </tbody></table>
    <form method="post" action="/preventive/create" style="margin-top:var(--sp-4)"><button class="primary sm">生成草稿工单（人工确认后再派）</button></form>
  </div>{% endif %}
  <div class="panel"><h2>卡住的在办<span class="hint">超过 7 天没动</span></h2>
    <table><thead><tr><th>对象</th><th>分级</th><th>状态</th><th>已挂起</th></tr></thead><tbody>
    {% for s in stale %}<tr><td class="id">{{ s.string_id or s.inverter_id }}</td><td><span class="grade g{{ s.grade }}">{{ s.grade }}</span></td>
      <td>{{ s.status }}</td><td class="num">{{ s.age }} 天</td></tr>{% endfor %}
    </tbody></table></div>
</section>
{% endblock %}"""


def _month_options(store, months: int = 12):
    rows = store.query("SELECT DISTINCT substr(date,1,7) m FROM suspects ORDER BY m DESC LIMIT ?", (months,))
    return rows["m"].tolist() if not rows.empty else []


def _calendar_series(store, station_id: str, month: str):
    loss = store.query(
        "SELECT l.date d, SUM(l.lost_yuan) v FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
        "WHERE s.station_id=? AND l.date LIKE ? GROUP BY l.date", (station_id, month + "%"))
    cases = store.query("SELECT date d, COUNT(*) v FROM suspects WHERE station_id=? AND date LIKE ? GROUP BY date",
                        (station_id, month + "%"))
    return ({r.d: float(r.v or 0) for r in loss.itertuples()},
            {r.d: float(r.v or 0) for r in cases.itertuples()})


def _funnel_data(store, days: int = 60):
    from ..clock import today as _today
    since = (_today() - timedelta(days=days)).isoformat()
    found = int(store.scalar("SELECT COUNT(*) FROM suspects WHERE date>=?", (since,)) or 0)
    reviewed = int(store.scalar("SELECT COUNT(DISTINCT suspect_id) FROM reviews "
                                "WHERE decision IN ('confirm','modify','reject') AND reviewed_at>=?", (since,)) or 0)
    dispatched = int(store.scalar("SELECT COUNT(DISTINCT wo_id) FROM workorders WHERE COALESCE(sent_at, created_at)>=?",
                                  (since,)) or 0)
    done = int(store.scalar("SELECT COUNT(DISTINCT wo_id) FROM workorders WHERE status IN ('done','verified','reopened') "
                            "AND COALESCE(sent_at, created_at)>=?", (since,)) or 0)
    verified = int(store.scalar("SELECT COUNT(DISTINCT wo_id) FROM workorders WHERE status='verified' "
                                "AND COALESCE(sent_at, created_at)>=?", (since,)) or 0)
    steps = [{"label": "发现", "n": found, "color": "var(--c-sky)"},
             {"label": "人工复核", "n": reviewed, "color": "var(--c-orient)"},
             {"label": "派单", "n": dispatched, "color": "var(--c-low)"},
             {"label": "完工", "n": done, "color": "var(--c-clear)"},
             {"label": "复查归零", "n": verified, "color": "var(--c-ok)"}]
    dwells = []
    try:
        pairs = [
            ("发现 → 复核", "SELECT (julianday(r.reviewed_at) - julianday(s.date)) d FROM reviews r "
                            "JOIN suspects s ON s.suspect_id=r.suspect_id WHERE r.reviewed_at>=? "
                            "AND r.decision IN ('confirm','modify','reject')", (since,)),
            ("复核 → 派单", "SELECT (julianday(w.sent_at) - julianday(r.reviewed_at)) d FROM workorders w, "
                            "json_each(w.suspect_ids_json) j JOIN reviews r ON r.suspect_id=j.value "
                            "WHERE w.sent_at IS NOT NULL AND w.sent_at>=? AND r.decision IN ('confirm','modify')", (since,)),
            ("派单 → 完工", "SELECT (julianday(w.closed_at) - julianday(w.sent_at)) d FROM workorders w "
                            "WHERE w.closed_at IS NOT NULL AND w.sent_at IS NOT NULL AND w.sent_at>=?", (since,)),
        ]
        for label, sql, args in pairs:
            rows = store.query(sql, args)
            vals = [float(v) for v in rows["d"].dropna().tolist()] if not rows.empty else []
            vals = [v for v in vals if v >= 0]
            median = sorted(vals)[len(vals) // 2] if vals else None
            dwells.append({"label": label, "days": median, "n": len(vals)})
    except Exception:
        dwells = []
    return steps, dwells


def _stale_cases(store, days: int = 7, limit: int = 8):
    from ..clock import today as _today
    cutoff = (_today() - timedelta(days=days)).isoformat()
    rows = store.query(
        "SELECT suspect_id, string_id, inverter_id, grade, status, date FROM suspects "
        "WHERE status IN ('open','reviewing','confirmed','dispatched') AND date<=? ORDER BY date LIMIT ?",
        (cutoff, limit))
    out = []
    today = _today()
    for r in rows.itertuples():
        try:
            age = (today - date.fromisoformat(str(r.date))).days
        except ValueError:
            age = "—"
        out.append({"string_id": r.string_id, "inverter_id": r.inverter_id, "grade": r.grade,
                    "status": r.status, "age": age})
    return out


OVERVIEW_TEMPLATES.update({"calendar.html": CALENDAR_TEMPLATE, "funnel.html": FUNNEL_TEMPLATE})


TIMELINE_TEMPLATE = r"""{% extends "base.html" %}{% set active='timeline' %}{% block title %}事件时间轴{% endblock %}{% block body %}
<div class="top"><h1>事件时间轴</h1><span class="sub">同一天哪几条通道一起出问题、各持续多久</span>
  <div class="right"><form method="get"><select name="station" onchange="this.form.submit()">
    {% for s in stations %}<option value="{{ s.station_id }}" {% if s.station_id==station %}selected{% endif %}>{{ s.name }}</option>{% endfor %}
  </select><select name="day" onchange="this.form.submit()">
    {% for d in days %}<option value="{{ d }}" {% if d==day %}selected{% endif %}>{{ d }}</option>{% endfor %}
  </select></form></div></div>
{% if vt %}<section class="panel vtl-panel"><h2>当天事件（按时间）<span class="hint">手机视图：每行一条，条内长度=持续时长</span></h2>
  <div class="vtl">{% for r in vt %}
    <div class="vtl-row"><div class="vtl-time">{{ r.start_hm }}–{{ r.end_hm }}</div>
      <div class="vtl-main"><div class="vtl-target">{{ r.target_id }} <span class="small muted">{{ r.kind }}</span></div>
        <div class="vtl-track"><span class="vtl-bar" style="left:{{ r.left_pct }}%;width:{{ r.width_pct }}%;background:{{ r.color }}"></span></div>
      </div><div class="vtl-dur small muted">{{ r.duration_min }} 分</div></div>{% endfor %}
  </div></section>{% endif %}
<section class="panel wide-timeline">{{ timeline | safe }}
  <p class="small muted" style="margin-top:var(--sp-3)">每个横条 = 一条周期事件（从左到右是 0–24 点）；红=一级告警，橙=预警，绿=已恢复灰=已撤回。</p></section>
{% if rows %}<section class="panel" style="margin-top:var(--sp-7)"><h2>事件明细</h2>
  <table><thead><tr><th>对象</th><th>类型</th><th>开始</th><th>结束</th><th>状态</th></tr></thead><tbody>
  {% for r in rows %}<tr><td class="id">{{ r.target_id }}</td><td>{{ r.kind }}</td><td>{{ r.opened_at[11:16] }}</td>
    <td>{{ (r.last_at or '')[11:16] }}</td><td>{{ r.state }}</td></tr>{% endfor %}
  </tbody></table></section>{% endif %}
{% endblock %}"""


OVERVIEW_TEMPLATES.update({"timeline.html": TIMELINE_TEMPLATE})


HEALTH_TEMPLATE = r"""{% extends "base.html" %}{% set active='health' %}{% block title %}系统自检{% endblock %}{% block body %}
<div class="top"><h1>系统自检</h1><span class="sub">每天 {{ checks_total }} 项检查 · 最近一次 {{ latest_day or '—' }}</span></div>
{% if summary %}<div class="onb" id="onb">
  <div class="onb-title">第一次用？三个地方就够：</div>
  <ol class="onb-steps">
    <li><a href="/">今日看板</a>：每站组串热力图 + 待办，红/橙＝要处理的串</li>
    <li><a href="/review">复核队列</a>：系统判的异常等人确认，可批量处理</li>
    <li><a href="/funnel">闭环漏斗</a>：发现→复核→派单→完工→复查，看卡在哪一层</li>
  </ol>
  <button type="button" class="linklike" onclick="(function(){try{localStorage.setItem('pv-onb','1')}catch(e){};document.documentElement.classList.add('onb-off')})()">知道了，不再显示</button>
</div>

<div class="kpis">
  <div class="kpi ok"><div class="v">{{ summary.ok }}</div><div class="l">正常</div></div>
  <div class="kpi low"><div class="v">{{ summary.warn }}</div><div class="l">提醒</div></div>
  <div class="kpi fault"><div class="v">{{ summary.fail }}</div><div class="l">失败</div></div>
  <div class="kpi"><div class="v">{{ days_clean }}</div><div class="l">连续无失败天数</div></div>
</div>{% endif %}
<section class="panel"><h2>近 30 天检查结果走势<span class="hint">失败与提醒越少越好；突然升高说明管道/数据出问题</span></h2>
  {{ trend | safe }}</section>
{% if latest %}<section class="panel" style="margin-top:var(--sp-7)"><h2>最近一次明细<span class="hint">失败的排最前</span></h2>
  <table><thead><tr><th>检查项</th><th>状态</th><th>说明</th></tr></thead><tbody>
  {% for c in latest %}<tr><td>{{ c.name }}</td>
    <td><span class="chip {% if c.status=='ok' %}ok{% elif c.status=='warn' %}warn{% else %}bad{% endif %}">{{ c.status }}</span></td>
    <td class="small">{{ c.detail }}</td></tr>{% endfor %}
  </tbody></table></section>{% endif %}
{% if fails %}<section class="panel" style="margin-top:var(--sp-7)"><h2>近 30 天出现过的失败项</h2>
  <table><thead><tr><th>检查项</th><th>失败次数</th><th>最近一天</th></tr></thead><tbody>
  {% for f in fails %}<tr><td>{{ f.name }}</td><td class="num">{{ f.n }}</td><td>{{ f.last }}</td></tr>{% endfor %}
  </tbody></table></section>{% endif %}
{% endblock %}"""


OVERVIEW_TEMPLATES.update({"health.html": HEALTH_TEMPLATE})
