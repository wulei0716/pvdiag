"""趋势看板与处置效率看板：把"最近在变好还是变坏"和"人卡在哪一步"单独成页。

原来看板的重点在"今天"，管理者要判断趋势得自己翻日报；工单效率只有漏斗页的停留中位数，
没有"派发时延 / 修复周期 / 复查通过率"这些能问责的指标。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List

import pandas as pd
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from .svgchart import bar_chart, hbar_chart, line_chart

TRENDS_TEMPLATE = r"""{% extends "base.html" %}{% set active='trends' %}{% block title %}趋势看板{% endblock %}{% block body %}
<div class="top"><h1>趋势看板</h1><span class="sub">近 {{ days }} 天：发现在变多还是变少、修复有没有跟上、钱在不在回来</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>
<form class="filters" method="get" action="/trends">
 <label class="field">观察窗口<select name="days" onchange="this.form.submit()">{% for d in window_options %}<option value="{{ d }}" {% if d==days %}selected{% endif %}>近 {{ d }} 天</option>{% endfor %}</select></label>
</form>

<div class="kpis">
 <div class="kpi"><div class="v">{{ kpi.new_cases }}</div><div class="l">新增案例<span class="dim"> · 日均 {{ kpi.per_day }}</span></div></div>
 <div class="kpi ok"><div class="v">{{ kpi.closed_cases }}</div><div class="l">已关闭</div></div>
 <div class="kpi fault"><div class="v">{{ kpi.lost_yuan|num(0) }}<small>元</small></div><div class="l">新增未修复损失</div></div>
 <div class="kpi {% if kpi.confirm_rate is not none and kpi.confirm_rate >= 0.6 %}ok{% endif %}"><div class="v">{% if kpi.confirm_rate is not none %}{{ (kpi.confirm_rate*100)|num(0) }}<small>%</small>{% else %}—{% endif %}</div><div class="l">复核确认率</div></div>
</div>

<section class="grid cols-2">
 <div class="panel"><h2>每天新增案例 vs 关闭<span class="hint">两条线拉开 = 修复跟不上发现</span></h2>{{ chart_flow | safe }}</div>
 <div class="panel"><h2>每天新增未修复损失（元）<span class="hint">当天新冒出来的钱口子</span></h2>{{ chart_loss | safe }}</div>
</section>

<section class="grid cols-2 section-gap">
 <div class="panel"><h2>近 6 个月新增案例</h2>{{ chart_monthly | safe }}</div>
 <div class="panel"><h2>各站未修复损失（元）</h2>{{ chart_station | safe }}</div>
</section>
{% endblock %}"""

WORKLOAD_TEMPLATE = r"""{% extends "base.html" %}{% set active='workload' %}{% block title %}处置效率{% endblock %}{% block body %}
<div class="top"><h1>处置效率</h1><span class="sub">派单快不快、修得慢不慢、修完复查过不过——按环节问责</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>

<div class="kpis">
 <div class="kpi {% if kpi.dispatch_median is not none and kpi.dispatch_median <= 1 %}ok{% endif %}"><div class="v">{% if kpi.dispatch_median is not none %}{{ kpi.dispatch_median|num(1) }}{% else %}—{% endif %}<small>天</small></div><div class="l">派发时延（创建→派发，中位）</div></div>
 <div class="kpi low"><div class="v">{% if kpi.repair_median is not none %}{{ kpi.repair_median|num(1) }}{% else %}—{% endif %}<small>天</small></div><div class="l">修复周期（派发→完工，中位）</div></div>
 <div class="kpi {% if kpi.recheck_pass is not none and kpi.recheck_pass >= 0.8 %}ok{% endif %}"><div class="v">{% if kpi.recheck_pass is not none %}{{ (kpi.recheck_pass*100)|num(0) }}<small>%</small>{% else %}—{% endif %}</div><div class="l">复查通过率</div></div>
 <div class="kpi {% if kpi.stale %}fault{% endif %}"><div class="v">{{ kpi.stale }}</div><div class="l">超 {{ stale_days }} 天未推进</div></div>
 <div class="kpi {% if sla.total %}low{% endif %}"><div class="v">{{ sla.total }}<small>张</small></div><div class="l">SLA 超时（派发 {{ sla_dispatch }}d / 修复 {{ sla_repair }}d / 复查 {{ sla_recheck }}d）</div></div>
 <div class="kpi {% if escalated.total %}low{% endif %}"><div class="v">{{ escalated.total }}<small>张</small></div><div class="l">近 {{ escalated.days }} 天已自动升级</div></div>
</div>

<section class="panel section-gap"><h2>SLA 在各阶段超时的工单<span class="hint">草稿超 {{ sla_dispatch }} 天、派发超 {{ sla_repair }} 天、完工待复查超 {{ sla_recheck }} 天</span></h2>
 <table><thead><tr><th>阶段</th><th class="num">超时张数</th><th class="num">最久</th></tr></thead><tbody>
 {% for row in sla.rows %}<tr><td>{{ row.stage }}</td><td class="num">{{ row.n }}</td><td class="num">{{ row.worst }} 天</td></tr>{% else %}
 <tr><td colspan="3"><p class="empty">所有工单都在 SLA 内</p></td></tr>{% endfor %}
 </tbody></table>
</section>

<section class="grid cols-2">
 <div class="panel"><h2>工单状态分布</h2>{{ chart_status | safe }}</div>
 <div class="panel"><h2>近 8 周修复周期（中位天数）</h2>{{ chart_weekly | safe }}</div>
</section>

<section class="panel table-panel section-gap"><h2>最近自动升级<span class="hint">超 SLA 自动提优先级，每张单 3 天内最多升一次</span></h2>
 <table><thead><tr><th>时间</th><th>工单</th><th>说明</th></tr></thead><tbody>
 {% for e in escalated.rows %}<tr><td class="small">{{ e.at }}</td><td class="small">{{ e.target }}</td><td class="small muted">{{ e.detail }}</td></tr>
 {% else %}<tr><td colspan="3"><p class="empty">近 {{ escalated.days }} 天没有自动升级</p></td></tr>{% endfor %}
 </tbody></table>
</section>

<section class="panel table-panel section-gap"><h2>停留最久的在办工单</h2>
 <table><thead><tr><th>工单</th><th>电站</th><th>原因</th><th class="num">已停留</th><th class="num">日损失</th><th>状态</th></tr></thead><tbody>
 {% for r in slowest %}<tr><td><a class="id" href="/workorder/{{ r.wo_id }}">{{ r.wo_id }}</a></td><td>{{ r.station_id }}</td>
  <td>{{ r.cause }}</td><td class="num">{{ r.age_days }} 天</td><td class="num">{{ r.loss_kwh_per_day|num(1) }} kWh</td>
  <td><span class="chip {% if r.status=='draft' %}warn{% elif r.status=='verified' %}ok{% elif r.status=='reopened' %}bad{% else %}info{% endif %}">{{ r.status|cn }}</span></td></tr>
 {% else %}<tr><td colspan="6"><p class="empty">没有在办工单</p></td></tr>{% endfor %}
 </tbody></table>
</section>
{% endblock %}"""

BOARDS_TEMPLATES = {"trends.html": TRENDS_TEMPLATE, "workload.html": WORKLOAD_TEMPLATE}


def _daily_counts(store, column: str, days: int) -> Dict[str, int]:
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    df = store.query(f"SELECT substr({column},1,10) d, COUNT(*) n FROM workorders "
                     f"WHERE {column} IS NOT NULL AND substr({column},1,10)>=? GROUP BY d", (start,))
    return dict(zip(df["d"], df["n"])) if not df.empty else {}


def boards_router(store, settings, render):
    router = APIRouter()

    @router.get("/ops", response_class=HTMLResponse)
    def ops_board():
        """运维看板：作业队列、未处理告警、最近操作一屏看完。"""
        from datetime import datetime as _dt, timedelta as _td
        counts = store.job_counts()
        jobs = store.recent_jobs(limit=12).to_dict("records") if not store.recent_jobs(limit=1).empty else []
        alerts = store.query("SELECT run_date, level, source, message FROM alerts WHERE resolved=0 "
                             "ORDER BY alert_id DESC LIMIT 12").to_dict("records")
        audits = store.recent_audit(limit=12).to_dict("records")
        since = (_dt.now() - _td(days=7)).isoformat()
        audits_7d = int(store.scalar("SELECT COUNT(*) FROM audit_log WHERE at>=?", (since,)) or 0)
        try:
            muted = int(store.scalar(
                "SELECT COUNT(*) FROM interval_switches WHERE (mute=1 OR pause_cases=1) "
                "AND (expires_at IS NULL OR expires_at > ?)", (_dt.now().isoformat(timespec='seconds'),)) or 0)
        except Exception:
            muted = 0
        # 最近一次自检与巡检：ops 页是"系统在不在干活"的第一落点，这两块不能让人再去别处翻
        health_last = store.scalar("SELECT MAX(run_date) FROM health_checks")
        doctor = {"ok": 0, "warn": 0, "fail": 0}
        if health_last:
            for r in store.query("SELECT status, COUNT(*) n FROM health_checks WHERE run_date=? GROUP BY status",
                                 (health_last,)).itertuples():
                doctor[str(r.status)] = int(r.n)
        runs = []
        try:
            run_rows = store.query(
                "SELECT run_date, COUNT(*) n, SUM(CASE WHEN status='fail' THEN 1 ELSE 0 END) failed "
                "FROM pipeline_runs GROUP BY run_date ORDER BY run_date DESC LIMIT 3")
            runs = [{"run_date": r.run_date, "n": int(r.n), "failed": int(r.failed or 0)}
                    for r in run_rows.itertuples()]
        except Exception:
            runs = []
        # 公网快照：读 sync_demo.sh 写的成功标记（和 doctor 同一口径）
        demo = {"minutes": None, "commit": "", "pages": 0, "stale": True}
        try:
            import json as _json
            from datetime import datetime as _dtm
            mark = settings.data_dir / "logs" / "demo.last_ok"
            if mark.exists():
                info = _json.loads(mark.read_text(encoding="utf-8"))
                raw = str(info.get("at"))
                if len(raw) >= 5 and raw[-5] in "+-" and raw[-3] != ":":
                    raw = raw[:-2] + ":" + raw[-2:]
                at = _dtm.fromisoformat(raw)
                now = _dtm.now(at.tzinfo)
                minutes = int((now - at).total_seconds() // 60)
                demo = {"minutes": minutes, "commit": info.get("commit", ""),
                        "pages": int(info.get("pages", 0)), "stale": minutes > 180, "error": ""}
        except Exception:
            pass
        demo.setdefault("error", "")
        try:
            import json as _json2
            err = settings.data_dir / "logs" / "demo.last_error"
            if err.exists() and (not mark.exists() or err.stat().st_mtime >= mark.stat().st_mtime):
                info = _json2.loads(err.read_text(encoding="utf-8"))
                demo["error"] = f"上次同步失败（{info.get('at', '?')}，退出码 {info.get('code', '?')}）"
                demo["stale"] = True
        except Exception:
            pass
        kpi = {"failed_jobs": int(counts.get("failed", 0)), "pending_jobs": int(counts.get("pending", 0)),
               "open_alerts": int(len(alerts)), "audits_7d": audits_7d, "muted": muted,
               "doctor_ok": doctor["ok"], "doctor_warn": doctor["warn"], "doctor_fail": doctor["fail"]}
        return render("ops.html", kpi=kpi, jobs=jobs, alerts=alerts, audits=audits, runs=runs, demo=demo)

    @router.get("/stations", response_class=HTMLResponse)
    def stations_matrix():
        """站点矩阵：把"每站现在什么状态"压成一张表，管理者按列横向比。"""
        stale_days = settings.dispatch.stale_alert_days or 7
        stations = store.query("SELECT station_id, name, capacity_kwp FROM stations ORDER BY name, station_id").to_dict("records")
        today = date.today()

        last_rows = store.query("SELECT station_id, MAX(date) d FROM station_daily GROUP BY station_id")
        last_map = dict(zip(last_rows["station_id"], last_rows["d"])) if not last_rows.empty else {}
        open_rows = store.query("SELECT station_id, COUNT(*) n FROM suspects WHERE status IN ('open','reviewing') GROUP BY station_id")
        open_map = dict(zip(open_rows["station_id"], open_rows["n"])) if not open_rows.empty else {}
        loss_rows = store.query(
            "SELECT s.station_id, SUM(l.lost_yuan) v FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE l.quantified=1 AND s.status IN ('open','reviewing','confirmed','dispatched') GROUP BY s.station_id")
        loss_map = dict(zip(loss_rows["station_id"], loss_rows["v"])) if not loss_rows.empty else {}
        overdue_rows = store.query(
            "SELECT station_id, COUNT(*) n FROM workorders WHERE status IN ('draft','sent','done','reopened') "
            "AND CAST(julianday(?) - julianday(COALESCE(CASE status WHEN 'draft' THEN created_at WHEN 'sent' THEN sent_at "
            "     WHEN 'done' THEN closed_at ELSE created_at END, created_at)) AS INTEGER) >= ? GROUP BY station_id",
            (today.isoformat(), stale_days))
        overdue_map = dict(zip(overdue_rows["station_id"], overdue_rows["n"])) if not overdue_rows.empty else {}
        review_rows = store.query(
            "SELECT s.station_id, r.decision FROM reviews r JOIN suspects s ON s.suspect_id=r.suspect_id "
            "WHERE substr(r.reviewed_at,1,10)>=?", ((today - timedelta(days=30)).isoformat(),))
        conf_map = {}
        if not review_rows.empty:
            ok = review_rows.assign(ok=review_rows["decision"].isin(["confirm", "modify"])).groupby("station_id")["ok"]
            conf_map = ok.mean().to_dict()
        report_dates = sorted((p.name for p in settings.reports_dir.iterdir() if (p / "report.json").exists()), reverse=True)             if settings.reports_dir.exists() else []
        latest_report = report_dates[0] if report_dates else None

        rows = []
        for st in stations:
            sid = st["station_id"]
            last = last_map.get(sid)
            age = (today - date.fromisoformat(str(last))).days if last else None
            rows.append({"station_id": sid, "name": st.get("name") or sid, "last_date": str(last) if last else None,
                         "age_days": age, "open_cases": int(open_map.get(sid, 0)),
                         "lost_yuan": round(float(loss_map.get(sid, 0) or 0), 1),
                         "slo": None, "overdue": int(overdue_map.get(sid, 0)),
                         "confirm_rate": conf_map.get(sid), "report_date": latest_report})
        # 采集到位率：最近一个已完成日，相对该站在线窗口（同 doctor 的口径）
        try:
            q = store.query(
                "SELECT q.station_id, q.received, q.received AS r2, q.expected, q.day "
                "FROM interval_quality_daily q JOIN interval_assessments a "
                "  ON a.station_id=q.station_id AND a.day=q.day WHERE substr(a.through,1,10) > q.day")
            if not q.empty:
                last_day = max(q["day"])
                q = q[q["day"] == last_day].copy()
                q["active"] = q.groupby("station_id")["received"].transform("max")
                q = q[q["active"] > 0]
                q["hit"] = q["received"] / q["active"]
                slo = q.groupby("station_id")["hit"].mean().to_dict()
                for r in rows:
                    r["slo"] = slo.get(r["station_id"])
        except Exception:
            pass

        kpi = {"stations": len(rows),
               "stale_stations": sum(1 for r in rows if r["age_days"] is not None and r["age_days"] > stale_days),
               "open_cases": sum(r["open_cases"] for r in rows),
               "lost_yuan": round(sum(r["lost_yuan"] for r in rows), 1),
               "overdue": sum(r["overdue"] for r in rows)}
        return render("stations.html", rows=rows, kpi=kpi, stale_days=stale_days)

    @router.get("/monthly", response_class=HTMLResponse)
    def monthly(month: str = "", station: str = ""):
        """月度看板：一个月的"发现 / 修复 / 损失 / 挽回"四件事，按站可下钻。"""
        today = date.today()
        def _last_months(n: int = 12):
            cur = today.replace(day=1)
            out = []
            for _ in range(n):
                out.append(cur.strftime("%Y-%m"))
                cur = (cur - timedelta(days=1)).replace(day=1)
            return list(reversed(out))

        months = _last_months(12)
        default_month = today.strftime("%Y-%m")
        month = month if month in months else (default_month if default_month in months else months[-1])
        start, end = _month_range(month)
        stations = store.query("SELECT station_id, name FROM stations ORDER BY name, station_id").to_dict("records")
        scope_sql = " AND station_id=?" if station else ""
        scope_arg = (station,) if station else ()

        new_rows = store.query(
            "SELECT station_id, COUNT(*) n FROM suspects WHERE date>=? AND date<?" + scope_sql + " GROUP BY station_id",
            (start, end) + scope_arg)
        closed_rows = store.query(
            "SELECT station_id, COUNT(*) n FROM workorders WHERE closed_at>=? AND closed_at<? "
            "AND status IN ('done','verified')" + scope_sql + " GROUP BY station_id", (start, end) + scope_arg)
        loss_rows = store.query(
            "SELECT s.station_id, SUM(l.lost_yuan) v FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE l.quantified=1 AND l.date>=? AND l.date<?" + (" AND s.station_id=?" if station else "") +
            " GROUP BY s.station_id", (start, end) + scope_arg)
        recovered = float(store.scalar(
            "SELECT SUM(loss_yuan_total) FROM workorders WHERE status='verified' AND closed_at>=? AND closed_at<?"
            + scope_sql, (start, end) + scope_arg) or 0)
        review_rows = store.query(
            "SELECT s.station_id, r.decision FROM reviews r JOIN suspects s ON s.suspect_id=r.suspect_id "
            "WHERE substr(r.reviewed_at,1,10)>=? AND substr(r.reviewed_at,1,10)<?" + (" AND s.station_id=?" if station else ""),
            (start, end) + scope_arg)

        new_map = dict(zip(new_rows["station_id"], new_rows["n"])) if not new_rows.empty else {}
        closed_map = dict(zip(closed_rows["station_id"], closed_rows["n"])) if not closed_rows.empty else {}
        loss_map = dict(zip(loss_rows["station_id"], loss_rows["v"])) if not loss_rows.empty else {}
        conf_map = {}
        if not review_rows.empty:
            ok = review_rows.assign(ok=review_rows["decision"].isin(["confirm", "modify"])).groupby("station_id")["ok"]
            conf_map = ok.mean().to_dict()

        by_station = []
        for row in stations:
            sid = row["station_id"]
            if station and sid != station:
                continue
            by_station.append({"name": row.get("name") or sid, "station_id": sid,
                               "new_cases": int(new_map.get(sid, 0)),
                               "closed_wo": int(closed_map.get(sid, 0)),
                               "lost_yuan": round(float(loss_map.get(sid, 0) or 0), 1),
                               "confirm_rate": conf_map.get(sid)})
        by_station.sort(key=lambda x: -x["lost_yuan"])

        days, d = [], date.fromisoformat(start)
        while d.isoformat() < end:
            days.append(d.isoformat())
            d += timedelta(days=1)
        loss_day = store.query(
            "SELECT l.date d, SUM(l.lost_yuan) v FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE l.quantified=1 AND l.date>=? AND l.date<?" + (" AND s.station_id=?" if station else "") +
            " GROUP BY l.date", (start, end) + scope_arg)
        loss_day_map = dict(zip(loss_day["d"], loss_day["v"])) if not loss_day.empty else {}
        chart_loss = line_chart([x[8:] for x in days],
                                [{"label": "元", "data": [round(float(loss_day_map.get(x, 0)), 1) for x in days]}],
                                f"{month} 每日新增未修复损失", "元", label_every=5)
        chart_station = hbar_chart([{"label": r["name"], "value": r["new_cases"],
                                      "href": f"/monthly?month={month}&station={r['station_id']}"}
                                     for r in sorted(by_station, key=lambda x: -x["new_cases"]) if r["new_cases"]],
                                    unit=" 个", href_key="href") if any(r["new_cases"] for r in by_station) \
            else '<p class="empty">本月没有新增案例</p>'

        new_total = sum(int(v) for v in new_map.values())
        reviewed = len(review_rows)
        kpi = {"new_cases": new_total, "closed_wo": sum(int(v) for v in closed_map.values()),
               "lost_yuan": round(sum(float(v or 0) for v in loss_map.values()), 1),
               "recovered_yuan": round(recovered, 1),
               "confirm_rate": float(review_rows["decision"].isin(["confirm", "modify"]).mean()) if reviewed else None}
        return render("monthly.html", month=month, months=months, station=station, stations=stations, kpi=kpi,
                      by_station=by_station, chart_loss=chart_loss, chart_station=chart_station)

    @router.get("/trends", response_class=HTMLResponse)
    def trends(days: int = 30):
        days = max(7, min(int(days or 30), 180))
        start = (date.today() - timedelta(days=days - 1)).isoformat()
        axis = [(date.today() - timedelta(days=days - 1 - i)).isoformat() for i in range(days)]

        new_by_day = store.query("SELECT date d, COUNT(*) n FROM suspects WHERE date>=? GROUP BY d", (start,))
        new_map = dict(zip(new_by_day["d"], new_by_day["n"])) if not new_by_day.empty else {}
        closed_map = _daily_counts(store, "closed_at", days)
        sent_map = _daily_counts(store, "sent_at", days)
        loss_map = dict(store.query(
            "SELECT date d, SUM(lost_yuan) v FROM loss_ledger WHERE date>=? GROUP BY d", (start,)).itertuples(index=False))

        flow = line_chart([x[5:] for x in axis], [
            {"label": "新增", "data": [int(new_map.get(x, 0)) for x in axis]},
            {"label": "关闭", "data": [int(closed_map.get(x, 0)) for x in axis]},
        ], "每天案例：新增 vs 关闭（工单完工）", "件", label_every=max(3, days // 8))
        chart_loss = line_chart([x[5:] for x in axis],
                                [{"label": "元", "data": [round(float(loss_map.get(x, 0)), 1) for x in axis]}],
                                "每天新增未修复损失", "元", label_every=max(3, days // 8))

        def _last_months(n: int = 6):
            cur = date.today().replace(day=1)
            out = []
            for _ in range(n):
                out.append(cur.strftime("%Y-%m"))
                cur = (cur - timedelta(days=1)).replace(day=1)
            return list(reversed(out))

        months = _last_months(6)
        monthly = store.query("SELECT substr(date,1,7) m, COUNT(*) n FROM suspects WHERE date>=? GROUP BY m", (months[0],))
        mmap = dict(zip(monthly["m"], monthly["n"])) if not monthly.empty else {}
        chart_monthly = bar_chart(months, [int(mmap.get(m, 0)) for m in months], ["clear"] * len(months),
                                  "近 6 个月新增案例", hlines=(), y_min=0,
                                  y_max=max(1, max(mmap.values() or [1])) * 1.2,
                                  y_suffix="", show_weather=False)

        station_loss = store.query(
            "SELECT s.station_id, SUM(l.lost_yuan) v FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE l.quantified=1 GROUP BY s.station_id ORDER BY v DESC")
        chart_station = hbar_chart([{"label": r.station_id, "value": round(float(r.v), 1),
                                     "href": f"/station/{r.station_id}"}
                                    for r in station_loss.itertuples()], unit=" 元", href_key="href") \
            if not station_loss.empty \
            else '<p class="empty">还没有可量化的损失</p>'

        stats = store.query("SELECT decision FROM reviews WHERE reviewed_at>=?", (start,))
        n_reviewed = int(len(stats))
        confirm_rate = float((stats["decision"].isin(["confirm", "modify"])).mean()) if n_reviewed else None
        lost = float(store.scalar("SELECT SUM(lost_yuan) FROM loss_ledger WHERE quantified=1 AND date>=?", (start,)) or 0)
        kpi = {"new_cases": int(sum(new_map.values())), "closed_cases": int(sum(closed_map.values())),
               "per_day": round(sum(new_map.values()) / days, 1), "lost_yuan": lost,
               "confirm_rate": confirm_rate}
        return render("trends.html", days=days, window_options=(7, 30, 90),
                      kpi=kpi, chart_flow=flow, chart_loss=chart_loss,
                      chart_monthly=chart_monthly, chart_station=chart_station)

    @router.get("/workload", response_class=HTMLResponse)
    def workload():
        stale_days = settings.dispatch.stale_alert_days or 7
        rows = store.query(
            "SELECT wo_id, station_id, cause, status, priority, loss_kwh_per_day, created_at, sent_at, closed_at, "
            "CAST(julianday(COALESCE(?,'now')) - julianday(COALESCE(created_at,'now')) AS INTEGER) age_days "
            "FROM workorders", (date.today().isoformat(),))
        df = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame()

        def med_days(start_col: str, end_col: str):
            if df.empty:
                return None
            sub = df[df[start_col].notna() & df[end_col].notna()]
            if sub.empty:
                return None
            delta = (pd.to_datetime(sub[end_col]) - pd.to_datetime(sub[start_col])).dt.total_seconds() / 86400
            return round(float(delta.median()), 1) if len(delta) else None

        dispatch_median = med_days("created_at", "sent_at")
        repair_median = med_days("sent_at", "closed_at")
        done = int((df["status"] == "done").sum()) if not df.empty else 0
        verified = int((df["status"] == "verified").sum()) if not df.empty else 0
        recheck_pass = (verified / (verified + done)) if (verified + done) else None
        stale = int(((df["status"].isin(["draft", "sent", "done", "reopened"])) & (df["age_days"] >= stale_days)).sum()) \
            if not df.empty else 0

        status_counts = df["status"].value_counts().to_dict() if not df.empty else {}
        chart_status = hbar_chart([{"label": settings_cn.get(k, k), "value": int(v)}
                                   for k, v in status_counts.items()], unit=" 张") if status_counts \
            else '<p class="empty">还没有工单</p>'

        weekly_svg = '<p class="empty">样本不足</p>'
        if not df.empty:
            sub = df[df["sent_at"].notna() & df["closed_at"].notna()].copy()
            if len(sub) >= 2:
                sub["wk"] = pd.to_datetime(sub["closed_at"]).dt.strftime("%m-%d")
                sub["days"] = (pd.to_datetime(sub["closed_at"]) - pd.to_datetime(sub["sent_at"])).dt.total_seconds() / 86400
                weekly = sub.groupby("wk")["days"].median().tail(8)
                weekly_svg = bar_chart(list(weekly.index), [round(float(v), 1) for v in weekly.values],
                                       ["clear"] * len(weekly), "每周修复周期中位数（天）", hlines=(),
                                       y_min=0, y_max=max(1.0, float(weekly.max()) * 1.25),
                                       y_suffix="", show_weather=False)

        # SLA：按阶段算停留天数，超过阈值即计入（只读看板，不改工单状态，避免误升级）
        sla_rows, sla_total = [], 0
        if not df.empty:
            stages = [("草稿未派发", "draft", "created_at", settings.dispatch.sla_dispatch_days),
                      ("已派未完工", "sent", "sent_at", settings.dispatch.sla_repair_days),
                      ("完工待复查", "done", "closed_at", settings.dispatch.sla_recheck_days)]
            for label, status, col, limit in stages:
                sub = df[(df["status"] == status) & df[col].notna()].copy()
                if sub.empty:
                    continue
                age = (pd.to_datetime(date.today().isoformat()) - pd.to_datetime(sub[col])).dt.total_seconds() / 86400
                breach = age[age > limit]
                if len(breach):
                    sla_total += len(breach)
                    sla_rows.append({"stage": label, "n": len(breach), "worst": int(round(float(breach.max())))})

        slowest = []
        if not df.empty:
            act = df[df["status"].isin(["draft", "sent", "done", "reopened"])].sort_values("age_days", ascending=False)
            slowest = act.head(10)[["wo_id", "station_id", "cause", "status", "loss_kwh_per_day", "age_days"]] \
                .fillna({"age_days": 0}).to_dict("records")
        # 自动升级情况：从审计里取（actor=system, action=workorder.escalate）
        esc_rows = store.query(
            "SELECT at, target, detail FROM audit_log WHERE action='workorder.escalate' AND at>=? "
            "ORDER BY audit_id DESC LIMIT 10", ((date.today() - timedelta(days=30)).isoformat(),))
        esc_total = int(store.scalar(
            "SELECT COUNT(DISTINCT target) FROM audit_log WHERE action='workorder.escalate' AND at>=?",
            ((date.today() - timedelta(days=30)).isoformat(),)) or 0)
        escalated = {"total": esc_total, "days": 30, "rows": esc_rows.to_dict("records") if not esc_rows.empty else []}

        kpi = {"dispatch_median": dispatch_median, "repair_median": repair_median,
               "recheck_pass": recheck_pass, "stale": stale}
        sla = {"total": sla_total, "rows": sla_rows,
               "dispatch": settings.dispatch.sla_dispatch_days,
               "repair": settings.dispatch.sla_repair_days,
               "recheck": settings.dispatch.sla_recheck_days}
        return render("workload.html", kpi=kpi, stale_days=stale_days, slowest=slowest, sla=sla, escalated=escalated,
                      sla_dispatch=sla["dispatch"], sla_repair=sla["repair"], sla_recheck=sla["recheck"],
                      chart_status=chart_status, chart_weekly=weekly_svg)

    return router


settings_cn = {"draft": "草稿", "sent": "已派发", "done": "待复查", "verified": "已复查",
               "reopened": "重开", "closed": "已关闭"}


MONTHLY_TEMPLATE = r"""{% extends "base.html" %}{% set active='monthly' %}{% block title %}月度看板{% endblock %}{% block body %}
<div class="top"><h1>月度看板</h1><span class="sub">{{ month }} · 这个月发现了多少、修好多少、还剩多少钱没回来</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>
<form class="filters" method="get" action="/monthly">
 <label class="field">月份<select name="month" onchange="this.form.submit()">{% for m in months %}<option value="{{ m }}" {% if m==month %}selected{% endif %}>{{ m }}</option>{% endfor %}</select></label>
 <label class="field">电站<select name="station" onchange="this.form.submit()"><option value="">全部电站</option>{% for x in stations %}<option value="{{ x.station_id }}" {% if x.station_id==station %}selected{% endif %}>{{ x.name or x.station_id }}</option>{% endfor %}</select></label>
</form>

<div class="kpis">
 <div class="kpi"><div class="v">{{ kpi.new_cases }}</div><div class="l">本月新增案例</div></div>
 <div class="kpi ok"><div class="v">{{ kpi.closed_wo }}</div><div class="l">本月关闭工单</div></div>
 <div class="kpi fault"><div class="v">{{ kpi.lost_yuan|num(0) }}<small>元</small></div><div class="l">本月新增未修复损失</div></div>
 <div class="kpi ok"><div class="v">{{ kpi.recovered_yuan|num(0) }}<small>元</small></div><div class="l">本月挽回</div></div>
 <div class="kpi {% if kpi.confirm_rate is not none and kpi.confirm_rate >= 0.6 %}ok{% endif %}"><div class="v">{% if kpi.confirm_rate is not none %}{{ (kpi.confirm_rate*100)|num(0) }}<small>%</small>{% else %}—{% endif %}</div><div class="l">复核确认率</div></div>
</div>

<section class="grid cols-2">
 <div class="panel"><h2>每日新增未修复损失（元）</h2>{{ chart_loss | safe }}</div>
 <div class="panel"><h2>各站本月新增案例</h2>{{ chart_station | safe }}</div>
</section>

<section class="panel table-panel section-gap">
 <table><thead><tr><th>电站</th><th class="num">新增案例</th><th class="num">关闭工单</th><th class="num">新增损失（元）</th><th class="num">确认率</th></tr></thead><tbody>
 {% for r in by_station %}<tr><td>{{ r.name }}</td><td class="num">{{ r.new_cases }}</td><td class="num">{{ r.closed_wo }}</td>
  <td class="num">{{ r.lost_yuan|num(0) }}</td><td class="num">{% if r.confirm_rate is not none %}{{ (r.confirm_rate*100)|num(0) }}%{% else %}—{% endif %}</td></tr>
 {% else %}<tr><td colspan="5"><p class="empty">这个月还没有数据</p></td></tr>{% endfor %}
 </tbody></table>
</section>
{% endblock %}"""

BOARDS_TEMPLATES["monthly.html"] = MONTHLY_TEMPLATE


def _month_range(month: str):
    y, m = (int(x) for x in month.split("-"))
    start = date(y, m, 1)
    nxt = date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    return start.isoformat(), nxt.isoformat()


STATIONS_TEMPLATE = r"""{% extends "base.html" %}{% set active='stations' %}{% block title %}站点矩阵{% endblock %}{% block body %}
<div class="top"><h1>站点矩阵</h1><span class="sub">一眼横向对比：数据新不新、欠多少、卡几张、复核准不准</span>
 <div class="right"><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>

<div class="kpis">
 <div class="kpi"><div class="v">{{ kpi.stations }}</div><div class="l">在管电站</div></div>
 <div class="kpi {% if kpi.stale_stations %}fault{% endif %}"><div class="v">{{ kpi.stale_stations }}</div><div class="l">数据超过 {{ stale_days }} 天没更新</div></div>
 <div class="kpi low"><div class="v">{{ kpi.open_cases }}</div><div class="l">在办案例</div></div>
 <div class="kpi fault"><div class="v">{{ kpi.lost_yuan|num(0) }}<small>元</small></div><div class="l">未修复损失</div></div>
 <div class="kpi {% if kpi.overdue %}low{% endif %}"><div class="v">{{ kpi.overdue }}</div><div class="l">超 {{ stale_days }} 天未推进工单</div></div>
</div>

<section class="panel table-panel">
 <table><thead><tr><th>电站</th><th>最近数据</th><th class="num">在办</th><th class="num">未修复损失（元）</th>
  <th class="num">采集到位</th><th class="num">卡单</th><th class="num">确认率</th><th>最近报告</th></tr></thead><tbody>
 {% for r in rows %}<tr>
  <td><a class="id" href="/station/{{ r.station_id }}">{{ r.name }}</a><div class="small muted">{{ r.station_id }}</div></td>
  <td>{% if r.last_date %}{{ r.last_date }}{% if r.age_days is not none %} <span class="chip {% if r.age_days > stale_days %}bad{% elif r.age_days > 2 %}warn{% else %}ok{% endif %}">{{ r.age_days }} 天前</span>{% endif %}{% else %}<span class="muted">无数据</span>{% endif %}</td>
  <td class="num">{{ r.open_cases }}</td>
  <td class="num">{{ r.lost_yuan|num(0) }}</td>
  <td class="num">{% if r.slo is not none %}{{ (r.slo*100)|num(0) }}%{% else %}—{% endif %}</td>
  <td class="num">{% if r.overdue %}<span class="chip warn">{{ r.overdue }}</span>{% else %}0{% endif %}</td>
  <td class="num">{% if r.confirm_rate is not none %}{{ (r.confirm_rate*100)|num(0) }}%{% else %}—{% endif %}</td>
  <td>{% if r.report_date %}<a href="/report/{{ r.report_date }}">{{ r.report_date }}</a>{% else %}<span class="muted">—</span>{% endif %}</td>
 </tr>{% else %}<tr><td colspan="8"><p class="empty">还没有导入电站</p></td></tr>{% endfor %}
 </tbody></table>
</section>
{% endblock %}"""

BOARDS_TEMPLATES["stations.html"] = STATIONS_TEMPLATE


OPS_TEMPLATE = r"""{% extends "base.html" %}{% set active='ops' %}{% block title %}运维看板{% endblock %}{% block body %}
<div class="top"><h1>运维看板</h1><span class="sub">系统本身在不在干活：队列有没有卡住、告警有没有冒出来、谁在动配置</span>
 <div class="right"><form class="inline no-print" method="post" action="/jobs/run"><button class="btn sm">立即处理作业</button></form><a class="btn sm no-print" href="/api/metrics">Prometheus 指标</a><button class="btn sm no-print" onclick="window.print()">打印</button></div></div>

<div class="kpis">
 <div class="kpi {% if kpi.failed_jobs %}fault{% endif %}"><div class="v">{{ kpi.failed_jobs }}</div><div class="l">失败作业</div></div>
 <div class="kpi {% if kpi.pending_jobs %}low{% endif %}"><div class="v">{{ kpi.pending_jobs }}</div><div class="l">待处理作业</div></div>
 <div class="kpi {% if kpi.open_alerts %}fault{% endif %}"><div class="v">{{ kpi.open_alerts }}</div><div class="l">未处理告警</div></div>
 <div class="kpi"><div class="v">{{ kpi.audits_7d }}</div><div class="l">近 7 天操作</div></div>
 <div class="kpi {% if kpi.muted %}low{% endif %}"><div class="v">{{ kpi.muted }}</div><div class="l">生效中的静默开关</div></div>
 <div class="kpi {% if kpi.doctor_fail %}fault{% elif kpi.doctor_warn %}low{% endif %}"><div class="v">{{ kpi.doctor_ok }}/{{ kpi.doctor_warn }}/{{ kpi.doctor_fail }}</div><div class="l">自检 正常/提醒/失败</div></div>
 <div class="kpi {% if demo.stale %}low{% endif %}"><div class="v">{% if demo.minutes is not none %}{{ demo.minutes }}<small>分</small>{% else %}—{% endif %}</div><div class="l">公网快照：{% if demo.commit %}commit {{ demo.commit }}{% else %}未同步{% endif %}</div></div>
</div>

<section class="panel"><h2>最近巡检</h2>
 <table><thead><tr><th>日期</th><th class="num">智能体</th><th class="num">失败</th><th>状态</th></tr></thead><tbody>
 {% for r in runs %}<tr><td>{{ r.run_date }}</td><td class="num">{{ r.n }}</td><td class="num">{{ r.failed }}</td>
  <td><span class="chip {% if r.failed %}bad{% else %}ok{% endif %}">{% if r.failed %}有失败{% else %}正常{% endif %}</span></td></tr>
 {% else %}<tr><td colspan="4"><p class="empty">还没有巡检记录</p></td></tr>{% endfor %}
 </tbody></table>
</section>

<section class="grid cols-2">
 <div class="panel table-panel"><h2>作业队列<span class="hint">失败会按退避重排，pvdiag jobs run 执行</span></h2>
  <table><thead><tr><th>#</th><th>类型</th><th>状态</th><th class="num">尝试</th><th>到点时间</th><th>最近错误</th></tr></thead><tbody>
  {% for j in jobs %}<tr><td class="num">{{ j.job_id }}</td><td>{{ j.kind }}</td>
   <td><span class="chip {% if j.status=='failed' %}bad{% elif j.status=='done' %}ok{% elif j.status=='running' %}info{% else %}warn{% endif %}">{{ j.status }}</span></td>
   <td class="num">{{ j.attempts }}/{{ j.max_attempts }}</td><td class="small">{{ j.run_after }}</td>
   <td class="small muted">{{ j.last_error or '' }}</td></tr>
  {% else %}<tr><td colspan="6"><p class="empty">队列为空</p></td></tr>{% endfor %}
  </tbody></table>
 </div>
 <div class="panel table-panel"><h2>未处理告警<span class="hint">同类只在看板折叠，这里按时间列最近 12 条</span></h2>
  <table><thead><tr><th>日期</th><th>来源</th><th>级别</th><th>消息</th></tr></thead><tbody>
  {% for a in alerts %}<tr><td class="small">{{ a.run_date }}</td><td>{{ a.source }}</td>
   <td><span class="chip {% if a.level=='error' %}bad{% elif a.level=='warn' %}warn{% else %}info{% endif %}">{{ a.level }}</span></td>
   <td class="small">{{ a.message }}</td></tr>
  {% else %}<tr><td colspan="4"><p class="empty">没有未处理告警</p></td></tr>{% endfor %}
  </tbody></table>
 </div>
</section>

<section class="panel table-panel section-gap"><h2>最近操作<span class="hint">/audit 可筛选查看全部</span></h2>
 <table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>详情</th></tr></thead><tbody>
 {% for r in audits %}<tr><td class="small">{{ r.at }}</td><td>{{ r.actor }}</td><td>{{ r.action }}</td>
  <td class="small">{{ r.target }}</td><td class="small muted">{{ r.detail }}</td></tr>
 {% else %}<tr><td colspan="5"><p class="empty">还没有操作记录</p></td></tr>{% endfor %}
 </tbody></table>
</section>

<section class="panel section-gap"><h2>公网快照<span class="hint">真实电站数据、每 30 分钟自动同步；静态页交互不可用</span></h2>
 <table><tbody>
  <tr><th>地址</th><td><a href="https://wulei0716.github.io/pvdiag/" target="_blank" rel="noopener">wulei0716.github.io/pvdiag</a></td></tr>
  <tr><th>最近成功推送</th><td>{% if demo.minutes is not none %}{{ demo.minutes }} 分钟前{% else %}—{% endif %}</td></tr>
  <tr><th>快照</th><td>{{ demo.commit or '—' }} · {{ demo.pages }} 页</td></tr>
  {% if demo.error %}<tr><th>最近错误</th><td class="neg">{{ demo.error }}</td></tr>{% endif %}
 </tbody></table>
</section>
{% endblock %}"""

BOARDS_TEMPLATES["ops.html"] = OPS_TEMPLATE
