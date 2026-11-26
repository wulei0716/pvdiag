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
from fastapi.responses import HTMLResponse

from ..agents.loss import LossAgent
from ..agents.review import ReviewAgent
from ..station_admin import station_summary
from .svgchart import hbar_chart, line_chart

OVERVIEW_TEMPLATE = r"""{% extends "base.html" %}{% set active='overview' %}{% block title %}运行总览{% endblock %}{% block body %}
<div class="top"><h1>运行总览</h1><span class="sub">{{ latest or '—' }} · 3 秒读懂这套系统在干什么、值多少钱</span></div>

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

<section class="grid cols-2" style="margin-top:16px">
  <div class="panel"><h2>近 8 周：复核确认率<span class="hint">确认率低 = 规则偏松，该收紧阈值</span></h2>
    {{ chart_confirm | safe }}</div>
  <div class="panel"><h2>最贵的 10 个案例<span class="hint">先修这些</span></h2>
    {{ chart_top | safe }}</div>
  <div class="panel"><h2>在办案例：原因分布<span class="hint">哪类故障最常见，决定备件与人力</span></h2>
    {{ chart_cause | safe }}</div>
</section>

{% if risks %}<section class="panel" style="margin-top:16px"><h2>最先会出事的通道<span class="hint">近 30 个晴好天线性回归外推，只看趋势稳的</span></h2>
  <table><thead><tr><th>通道</th><th>风险</th><th>预计跌破</th><th>当前偏差</th><th>恶化速度</th><th>可信度</th></tr></thead><tbody>
  {% for r in risks %}<tr><td class="id">{{ r.string_id }}</td>
    <td><span class="chip {% if r.risk in ('已越限','高') %}warn{% else %}dim{% endif %}">{{ r.risk }}</span></td>
    <td>{% if r.eta_days is not none %}{{ r.eta_days }} 天{% else %}—{% endif %}</td>
    <td class="num">{{ '%.1f%%' % ((r.current_dev or 0) * 100) }}</td>
    <td class="num">{{ '%.2f%%/天' % (r.slope_pct_per_day or 0) }}</td>
    <td>{{ r.confidence }}</td></tr>{% endfor %}
  </tbody></table></section>{% endif %}

<section class="grid cols-2" style="margin-top:16px">
  <div class="panel"><h2>数据与管道健康<span class="hint">技术视图：每站最后数据、连续失败、智能体状态</span></h2>
    <table><thead><tr><th>电站</th><th>最后数据</th><th>时延</th><th>状态</th><th>拉数失败</th></tr></thead><tbody>
    {% for s in stations_health %}<tr><td class="id">{{ s.station_id }}</td><td>{{ s.latest_feature or '—' }}</td>
      <td>{{ s.lag_days if s.lag_days is not none else '—' }} 天</td>
      <td><span class="chip {% if s.fresh %}ok{% elif s.has_data %}warn{% else %}dim{% endif %}">{{ s.state }}</span></td>
      <td>{{ s.ingest_failures }}</td></tr>{% endfor %}
    </tbody></table>
    <p class="small muted" style="margin-top:10px">智能体：{% for a in agents %}<span class="chip {% if a.status=='ok' %}ok{% elif a.status=='warn' %}warn{% else %}dim{% endif %}">{{ a.agent }}·{{ a.status }}</span> {% endfor %}</p>
    <p class="small muted">模型 {{ tech.model }} · 标注 {{ tech.labels }} 条 · 派单门控 {{ tech.gate_effective }}（配置 {{ tech.gate_mode }}）</p>
  </div>
  <div class="panel"><h2>这套系统怎么工作<span class="hint">一句话：同一时刻横向比、同类天气纵向比，异常才报</span></h2>
    {% for step in pipeline %}<div class="flow"><b>{{ step.n }}</b><div><div>{{ step.title }}</div><div class="small muted">{{ step.desc }}</div></div></div>{% endfor %}
    <p class="small muted" style="margin-top:8px">判定口径：晴好天 11:30–13:30 同逆变器各串电流互比，偏离 ≥5% 且连续 2 个晴好天才判 B；
      阴影/积灰/朝向等用"曲线形状"和"晴天/阴天是否重现"区分；一切结论都能追到当日曲线与档案。</p>
  </div>
</section>
{% endblock %}"""


def _daily_case_series(store, days: int = 30) -> Dict:
    since = (date.today() - timedelta(days=days - 1)).isoformat()
    rows = store.query("SELECT date, grade, COUNT(*) n FROM suspects WHERE date>=? GROUP BY date, grade", (since,))
    labels = sorted({str(d) for d in rows["date"]}) if not rows.empty else []
    series = []
    for grade in ("A", "B", "C", "D"):
        m = rows[rows["grade"] == grade].set_index("date")["n"].to_dict() if not rows.empty else {}
        series.append({"label": f"{grade} 级", "data": [int(m.get(d, 0)) for d in labels]})
    return {"labels": [d[5:] for d in labels], "series": series}


def _weekly_confirm_rate(store, weeks: int = 8) -> Dict:
    since = (date.today() - timedelta(weeks=weeks)).isoformat()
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

    return router


OVERVIEW_TEMPLATES = {"overview.html": OVERVIEW_TEMPLATE}
