"""Station quality, recent health checks and evidence-backed monthly acceptance."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException

from .svgchart import hbar_chart, line_chart


SOURCE_LABELS = {
    "authorization_blocked": "平台授权受阻", "fetch_failed": "拉取失败",
    "awaiting_history": "等待平台历史数据", "collected": "已采集", "local": "本地历史",
}
DAILY_LABELS = {
    "dc_energy_kwh": "直流积分电量", "mppt_mismatch": "同 MPPT 日失配",
    "theory_ratio": "理论达成率", "ac_dc_efficiency": "逆变器日效率",
    "energy_reconciliation": "设备日电量核对", "stc_current_a": "日 STC 电流",
    "annual_degradation": "年衰减",
}


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _metric(name, target, description, *, numerator=None, denominator=None, value=None, display=None):
    return {"name": name, "target": target, "basis": description, "numerator": numerator,
            "denominator": denominator, "value": value, "display": display or "待验证"}


def _percent(value):
    return f"{value:.1%}" if value is not None else None


def _availability(rows, store, settings):
    result = []
    for row in rows:
        sid = row["station_id"]
        source = store.get_state("interval:source:" + sid, {}) or {}
        available = store.available_dates("string", sid)
        config = json.loads(row["extra_json"] or "{}").get("platform_config") or {}
        delayed = row["platform"] == "sungrow" and not config.get("same_day_available", settings.platforms.sungrow_same_day_available)
        result.append(dict(station_id=sid, name=row["name"] or sid, platform=row["platform"],
                           mode="T-1" if delayed else "当日历史", sample_date=available[-1] if available else None,
                           evaluated_day=row["day"], source_status=source.get("status"),
                           source_label=SOURCE_LABELS.get(source.get("status"), "暂无采集状态"),
                           attempted_at=source.get("at"), retry_at=source.get("retry_at"),
                           received=row["received"], expected=row["expected"], valid=row["valid"],
                           completeness=_ratio(row["received"], row["expected"]),
                           valid_rate=_ratio(row["valid"], row["expected"])))
    return result


def _maintenance(db, station, start, end):
    # Anchor to each station's latest completed natural day. Exactly three dates
    # in the calendar range excludes missing days and partial current days.
    return [dict(r) for r in db.execute("""
        WITH latest AS (
          SELECT station_id, MAX(day) day FROM interval_assessments
          WHERE day>=? AND day<? AND datetime(through)>=datetime(day,'+1 day')
          AND (?='' OR station_id=?) GROUP BY station_id
        )
        SELECT q.station_id,q.string_id,q.inverter_id,MAX(q.day) AS last_day,
               MIN(1.0*q.health_valid/q.health_expected) AS worst_rate
        FROM latest l JOIN interval_quality_daily q ON q.station_id=l.station_id
        JOIN interval_assessments a ON a.station_id=q.station_id AND a.day=q.day
        WHERE q.day BETWEEN date(l.day,'-2 day') AND l.day
        AND datetime(a.through)>=datetime(a.day,'+1 day') AND q.health_expected>0
        AND 1.0*q.health_valid/q.health_expected<0.95
        GROUP BY q.station_id,q.string_id,q.inverter_id HAVING COUNT(DISTINCT q.day)=3
        ORDER BY worst_rate,q.station_id,q.string_id""", (start, end, station, station))]


def quality_report(store, settings, *, month=None, station="", now=None):
    now = now or datetime.now(ZoneInfo(settings.timezone)).replace(tzinfo=None)
    month = month or now.strftime("%Y-%m")
    if not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month) or month < "0001-01" or month > "9998-12":
        raise ValueError("月份格式应为 YYYY-MM")
    start = date.fromisoformat(month + "-01")
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    args = (str(start), str(end), station, station)
    with closing(sqlite3.connect(str(store.db_path))) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # all counts must represent the same completed write transaction
        stations = db.execute("""
            WITH latest AS (SELECT station_id,MAX(day) day FROM interval_assessments GROUP BY station_id),
                 counts AS (SELECT q.station_id,q.day,SUM(q.received) received,SUM(q.expected) expected,
                                   SUM(q.valid) valid FROM interval_quality_daily q
                            JOIN latest l ON l.station_id=q.station_id AND q.day=l.day GROUP BY q.station_id,q.day)
            SELECT s.station_id,s.name,s.platform,s.extra_json,l.day,q.received,q.expected,q.valid
            FROM stations s LEFT JOIN latest l USING(station_id) LEFT JOIN counts q USING(station_id)
            WHERE ?='' OR s.station_id=? ORDER BY s.name,s.station_id""", (station, station)).fetchall()
        if station and not stations:
            raise KeyError(station)
        availability = _availability(stations, store, settings)
        health = _maintenance(db, station, str(start), str(end))
        qcols = {r[1] for r in db.execute("PRAGMA table_info(interval_quality_daily)")}
        counts = ["received", "expected", "valid", "invalid_slots", "frozen_slots", "drift_slots",
                  "conflict_slots", "source_fallback_slots", "clock_skew_slots", "clock_checked_slots"]
        aggregates = [f"SUM({c}) AS {c}" if c in qcols else f"NULL AS {c}" for c in counts]
        # 只统计"已完成日"：q.day 的评估截止（interval_assessments.through）必须 ≥ 次日零点，
        # 否则白天进行中的半天快照会把月度完整率压到 30%~60%（同一份月报每次刷新数字都不一样）。
        total = dict(db.execute(
            f"SELECT {','.join(aggregates)},COUNT(DISTINCT q.station_id || '|' || q.day) n_days "
            "FROM interval_quality_daily q JOIN interval_assessments a "
            "ON a.station_id=q.station_id AND a.day=q.day "
            "WHERE q.day>=? AND q.day<? AND (?='' OR q.station_id=?) "
            "AND substr(a.through,1,10) > q.day",
            args).fetchone())
        rankings = {}
        for key, label in (("frozen_slots", "冻结"), ("invalid_slots", "无效值"), ("drift_slots", "夜间漂移"),
                           ("conflict_slots", "多源不一致")):
            rankings[label] = [] if key not in qcols else [dict(r) for r in db.execute(f"""
                SELECT station_id,string_id,inverter_id,SUM({key}) slots FROM interval_quality_daily
                WHERE day>=? AND day<? AND (?='' OR station_id=?) GROUP BY station_id,string_id,inverter_id
                HAVING SUM({key})>0 ORDER BY slots DESC,station_id,string_id LIMIT 10""", args)]
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        daily = []
        energy_count = energy_match = 0
        if "interval_daily_metrics" in tables:
            daily = [dict(r) for r in db.execute("""
                SELECT metric,COUNT(*) total,SUM(CASE WHEN value IS NOT NULL AND status!='unavailable'
                    THEN 1 ELSE 0 END) evaluated,SUM(CASE WHEN status IN ('warning','alarm') THEN 1 ELSE 0 END) alerts
                FROM interval_daily_metrics WHERE day>=? AND day<? AND (?='' OR station_id=?)
                GROUP BY metric ORDER BY metric""", args)]
            energy = db.execute("""SELECT COUNT(*),COALESCE(SUM(value<0.005),0) FROM interval_daily_metrics
                WHERE day>=? AND day<? AND (?='' OR station_id=?) AND metric='energy_reconciliation'
                AND status!='unavailable' AND value IS NOT NULL""", args).fetchone()
            energy_count, energy_match = energy

        events = db.execute("""SELECT e.*,c.workflow,c.live,
           (SELECT MIN(d.at) FROM interval_delivery d WHERE d.event_id=e.event_id AND d.status='sent'
                AND d.stage IN ('initial','digest')) sent_at
           FROM interval_events e LEFT JOIN interval_cases c USING(event_id)
           WHERE e.triggered_at>=? AND e.triggered_at<? AND (?='' OR e.station_id=?)
             AND e.withdrawn=0 AND (c.live=1 OR EXISTS (
                SELECT 1 FROM interval_actions a WHERE a.event_id=e.event_id AND a.action IN ('ack','repair','false_alarm')))
           """, args).fetchall()
        settlement_done = plans = None
        deadline = str(now.date() - timedelta(days=1 if now.time() >= time(8) else 2))
        if "interval_settlements" in tables:
            settlement_done, plans = db.execute("""SELECT COALESCE(SUM(CASE WHEN finished_at IS NOT NULL
                AND datetime(finished_at)<=datetime(day,'+1 day','+8 hours') THEN 1 ELSE 0 END),0),COUNT(*)
                FROM interval_settlements WHERE day>=? AND day<? AND (?='' OR station_id=?) AND day<=?""",
                                                 (*args, deadline)).fetchone()

    complete = _ratio(total["received"], total["expected"])
    field_ok = sum(r["workflow"] == "verified" for r in events)
    false_alarm = sum(r["workflow"] == "false_alarm" for r in events)
    verified = field_ok + false_alarm
    field_basis = f"经现场反馈并复测通过 {field_ok} 起，现场认定误报 {false_alarm} 起。实际进入现场流程 {len(events)} 起。"
    latencies = []
    eligible = on_time = 0
    for r in events:
        if r["severity"] not in (1, 2) or not r["live"] or json.loads(r["evidence_json"] or "{}").get("delivery") == "daily":
            continue
        opened = datetime.fromisoformat(r["opened_at"])
        delivered = datetime.fromisoformat(r["sent_at"]) if r["sent_at"] else None
        if delivered and delivered >= opened:
            mins = (delivered - opened).total_seconds() / 60
            latencies.append(round(mins, 1))
            eligible += 1
            on_time += int(mins <= 45)
        elif now >= opened + timedelta(minutes=45):
            eligible += 1
    timely = _ratio(on_time, eligible)
    evaluation_rate = _ratio(field_ok, len(events))
    quality_basis = (f"已运行 {total['n_days']} 个站日，在已建档且进入评价的窗口内按时槽加权。"
                     "未运行站日另待核对。")
    metrics = [
        _metric("采集完整率", "≥99%", quality_basis, numerator=total["received"],
                denominator=total["expected"], value=complete, display=_percent(complete)),
        _metric("清洗抽检准确率", "≥99%", "需要两周试运行及 2,000 个有效时槽的独立人工抽检。"),
        _metric("查准率", "≥90%", field_basis, numerator=field_ok, denominator=verified,
                value=_ratio(field_ok, verified), display=_percent(_ratio(field_ok, verified))),
        _metric("误报率", "≤20%", field_basis, numerator=false_alarm, denominator=verified,
                value=_ratio(false_alarm, verified), display=_percent(_ratio(false_alarm, verified))),
        _metric("45 分钟内送达率", "异常至送达 ≤45 分钟",
                "按已进入在线流程的一级、二级即时事件，从异常首槽至渠道确认送达。"
                f"超时仍未送达 {eligible - len(latencies)} 起。"
                + (f"最长已送达耗时 {max(latencies):g} 分钟。" if latencies else ""),
                numerator=on_time, denominator=eligible, value=timely, display=_percent(timely)),
        _metric("日终按时完成率", "≥99.5%", "按已登记站日统计，次日 08:00 截止。"
                + (f"已记录按时结算 {settlement_done} 个站日。" if settlement_done is not None else ""),
                numerator=settlement_done, denominator=plans, value=_ratio(settlement_done, plans),
                display=_percent(_ratio(settlement_done, plans))),
        _metric("电量核对达标率", "单次偏差 <0.5%", "已获得同设备同口径日累计计数器的核对记录。",
                numerator=energy_match, denominator=energy_count, value=_ratio(energy_match, energy_count),
                display=_percent(_ratio(energy_match, energy_count))),
        _metric("消缺闭环率", "≥90%", "现场流程中完成消缺回填且复测通过的事件占比。",
                numerator=field_ok, denominator=len(events), value=evaluation_rate, display=_percent(evaluation_rate)),
        _metric("对时超差槽数", "0", "仅计有源端对时偏移证据的时槽，超差门槛为 5 秒。",
                numerator=total["clock_skew_slots"], denominator=total["clock_checked_slots"],
                value=total["clock_skew_slots"] if total["clock_checked_slots"] else None,
                display=str(total["clock_skew_slots"]) if total["clock_checked_slots"] else None)
    ]
    for r in daily:
        r["label"] = DAILY_LABELS.get(r["metric"], r["metric"])

    # 近 14 天周期事件密度（把"数据质量"与"事件"两个视角连起来：质量差的时候事件会变多）
    # 单开一个连接：上面的 with closing(...) 已经结束，复用 db 会 "Cannot operate on a closed database"。
    today = (now or datetime.now()).date()
    days = [(today - timedelta(days=13 - k)).isoformat() for k in range(14)]
    ev_map, kind_rows = {}, []
    with closing(sqlite3.connect(str(store.db_path))) as ev_db:
        ev_db.row_factory = sqlite3.Row
        ev_db.execute("BEGIN")
        args = (days[0], station) if station else (days[0],)
        ev_rows = ev_db.execute(
            "SELECT substr(opened_at,1,10) d, COUNT(*) n FROM interval_events WHERE withdrawn=0 "
            "AND substr(opened_at,1,10)>=?" + (" AND station_id=?" if station else "") + " GROUP BY d",
            args).fetchall()
        ev_map = {r[0]: int(r[1]) for r in ev_rows}
        kind_rows = ev_db.execute(
            "SELECT kind, COUNT(*) n FROM interval_events WHERE withdrawn=0 AND substr(opened_at,1,10)>=?"
            + (" AND station_id=?" if station else "") + " GROUP BY kind ORDER BY n DESC LIMIT 8",
            args).fetchall()
    chart_events = line_chart([x[5:] for x in days], [{"label": "事件", "data": [ev_map.get(x, 0) for x in days]}],
                              "近 14 天周期事件（件/天）", "件", label_every=2)
    chart_kinds = hbar_chart([{"label": r[0], "value": int(r[1])} for r in kind_rows], unit=" 件") \
        if kind_rows else '<p class="empty">近 14 天没有周期事件</p>'

    return dict(month=month, station=station, stations=availability, totals=total, maintenance=health,
                rankings=rankings, daily=daily, metrics=metrics,
                event_chart=chart_events, kind_chart=chart_kinds, event_total=sum(ev_map.values()))


def quality_router(store, settings, render):
    router = APIRouter()

    def report(month, station):
        try:
            return quality_report(store, settings, month=month, station=station)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "电站不存在") from exc

    @router.get("/interval-quality")
    def quality(month: str | None = None, station: str = ""):
        return render("interval_quality.html", report=report(month, station))

    @router.get("/api/interval-quality")
    def quality_json(month: str | None = None, station: str = ""):
        return report(month, station)

    return router

QUALITY_TEMPLATES = {"interval_quality.html": r"""{% extends "base.html" %}
{% set active='interval_quality' %}{% block title %}数据质量与验收{% endblock %}{% block body %}
{% macro percent(x) %}{{ '%.1f%%'|format(x*100) if x is not none else '—' }}{% endmacro %}
<div class="top"><h1>数据质量与验收</h1><span class="sub">采集完整率 / 冻结 / 多源不一致 / 对时超差，按站与通道排名；只统计已完成日</span><div class="right"></div></div>
<form class="filters" method="get" action="/interval-quality">
 <label class="field">统计月份<input type="month" name="month" value="{{ report.month }}" required></label>
 <label class="field">电站<select name="station"><option value="">全部</option>{% for s in stations %}<option value="{{s.station_id}}" {% if report.station==s.station_id %}selected{% endif %}>{{s.name or s.station_id}}</option>{% endfor %}</select></label>
 <button class="sm">查询</button>
</form>
<div class="grid">
<section class="panel"><h2>当前采集与判定进度</h2><div style="overflow:auto">
<table><thead><tr><th>电站</th><th>历史通道</th><th>最后采样日</th><th>最后判定日</th><th>完整率</th><th>有效率</th><th>最近采集</th></tr></thead><tbody>
{% for s in report.stations %}<tr><td>{{s.name}}<div class="small muted">{{s.station_id}}</div></td><td>{{s.mode}}</td>
<td>{{s.sample_date or '暂无数据'}}</td><td>{{s.evaluated_day or '待判定'}}</td>
<td>{{percent(s.completeness)}}<div class="small muted">{% if s.expected %}{{s.received}} / {{s.expected}} 槽{% endif %}</div></td>
<td>{{percent(s.valid_rate)}}</td><td>{{s.source_label}}{% if s.attempted_at %}<div class="small muted">{{s.attempted_at|replace('T',' ')}}</div>{% endif %}
{% if s.retry_at %}<div class="small muted">重试 {{s.retry_at|replace('T',' ')}}</div>{% endif %}</td></tr>
{% else %}<tr><td colspan="7" class="empty">暂无电站</td></tr>{% endfor %}</tbody></table></div>
<p class="small muted">完整率按已收到时槽占比计算，有效率按 valid 时槽占比计算。T-1 电站使用上一自然日的历史数据。</p></section>
<section class="panel"><h2>{{report.month}} 验收指标</h2><div style="overflow:auto"><table>
<thead><tr><th>验收项</th><th>目标</th><th>实测</th><th>分子 / 分母</th><th>统计依据</th></tr></thead><tbody>
{% for m in report.metrics %}<tr><td>{{m.name}}</td><td>{{m.target}}</td><td><strong>{{m.display}}</strong></td>
<td>{% if m.denominator is not none %}{{m.numerator or 0}} / {{m.denominator}}{% else %}—{% endif %}</td><td>{{m.basis}}</td></tr>{% endfor %}
</tbody></table></div></section>
<section class="panel"><h2>采集点待检修 <span class="hint">截至各站本期最后一个完整日，连续三个自然日发电时段有效率低于 95%</span></h2>
{% if report.maintenance %}<details><summary>{{report.maintenance|length}} 个测点，展开清单</summary><table>
<thead><tr><th>电站</th><th>逆变器 / 通道</th><th>截至</th><th>三天最低有效率</th></tr></thead><tbody>
{% for r in report.maintenance %}<tr><td>{{r.station_id}}</td><td>{{r.inverter_id}} / {{r.string_id}}</td><td>{{r.last_day}}</td><td>{{percent(r.worst_rate)}}</td></tr>{% endfor %}</tbody></table></details>
{% else %}<p class="empty">暂无符合连续三天条件的测点</p>{% endif %}</section>
<section class="panel"><h2>近 14 天周期事件 <span class="hint">共 {{ report.event_total }} 件；数据质量差的时候事件通常同步变多</span></h2>
 <div class="grid cols-2">{{ report.event_chart | safe }}<div>{{ report.kind_chart | safe }}</div></div></section>

<section class="panel"><h2>本月质量问题最多的测点 <span class="hint">按受影响的 15 分钟时槽数排名，各取前十</span></h2><div class="grid cols-2">
{% for label,rows in report.rankings.items() %}<div><h3>{{label}}</h3>
{% if rows %}<table><thead><tr><th>电站</th><th>通道</th><th>时槽数</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{r.station_id}}</td><td>{{r.string_id}}</td><td>{{r.slots}}</td></tr>{% endfor %}</tbody></table>
{% else %}<p class="small muted">本期无记录</p>{% endif %}</div>{% endfor %}</div></section>
<section class="panel"><h2>日结与趋势数据覆盖</h2>{% if report.daily %}<table><thead><tr>
<th>指标</th><th>有计算结果 / 已登记</th><th>达到预警或告警</th></tr></thead><tbody>{% for r in report.daily %}<tr>
<td>{{r.label}}</td><td>{{r.evaluated}} / {{r.total}}</td><td>{{r.alerts}}</td></tr>{% endfor %}</tbody></table>
{% else %}<p class="empty">本期尚无日结结果</p>{% endif %}</section></div>
{% endblock %}"""}
