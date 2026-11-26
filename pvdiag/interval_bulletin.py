"""汇总已完成自然日。明确数据覆盖及现场复测分母。"""
import json
from datetime import timedelta


def summarize(store, start, end):
    bounds = (str(start), str(end))
    return [dict(r) for r in store.query("""
        WITH coverage AS (
            SELECT station_id, COUNT(DISTINCT day) days, SUM(expected) expected,
                   SUM(received) received, SUM(valid) valid, SUM(frozen_slots) frozen,
                   SUM(invalid_slots) invalid FROM interval_quality_daily
            WHERE day BETWEEN ? AND ? GROUP BY station_id
        ), cases AS (
            SELECT station_id, COUNT(*) warnings, COUNT(c.received_at) acknowledged,
                   SUM(c.workflow='false_alarm') false_alarms, SUM(c.workflow='verified') verified,
                   SUM(c.live=1) live FROM interval_events e LEFT JOIN interval_cases c USING(event_id)
            WHERE substr(triggered_at,1,10) BETWEEN ? AND ? AND e.withdrawn=0 GROUP BY station_id
        )
        SELECT s.station_id,s.name,COALESCE(d.days,0) days,COALESCE(d.expected,0) expected,
               COALESCE(d.received,0) received, COALESCE(d.valid,0) valid,COALESCE(d.frozen,0) frozen,
               COALESCE(d.invalid,0) invalid, COALESCE(c.warnings,0) warnings,COALESCE(c.live,0) live,
               COALESCE(c.acknowledged,0) acknowledged,COALESCE(c.false_alarms,0) false_alarms,
               COALESCE(c.verified,0) verified
        FROM stations s LEFT JOIN coverage d USING(station_id) LEFT JOIN cases c USING(station_id)
        ORDER BY s.station_id
    """, (*bounds, *bounds)).to_dict("records")]


def publish_due(store, now):
    if now.hour < 8:
        return
    today = now.date()
    end = today - timedelta(days=1)
    periods = [("day", end, end)]
    if today.weekday() == 0:
        periods.append(("week", today - timedelta(days=7), end))
    if today.day == 1:
        periods.append(("month", end.replace(day=1), end))
    for period, start, finish in periods:
        if store.scalar("SELECT 1 FROM interval_bulletins WHERE period=? AND end_day=?", (period,str(finish))):
            continue
        payload = json.dumps(summarize(store,start,finish), ensure_ascii=False, allow_nan=False)
        store.execute("INSERT OR IGNORE INTO interval_bulletins VALUES(?,?,?,?,?)",
                      (period,str(start),str(finish),now.isoformat(timespec="seconds"),payload))
    late = store.query("SELECT station_id FROM interval_settlements WHERE day=? AND finished_at IS NULL", (str(end),))
    if not late.empty:
        message = f"{end} 日结截至 08:00 尚缺结果，请核查 " + "、".join(late.station_id)
        store.execute("INSERT INTO alerts(run_date,level,source,message,created_at) SELECT ?,'warn','interval_settlement',?,? "
                      "WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE source='interval_settlement' AND run_date=?)",
                      (str(today), message, now.isoformat(), str(today)))
