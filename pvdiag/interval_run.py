"""每个电站独立推进，历史回放与实时投递共用同一套判定。"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .adapters import build_adapter
from .adapters.base import PlatformAuthorizationError
from .agents.base import AgentContext, Agent, AgentResult
from .agents.ingest import IngestAgent
from .connections import input_evidence
from .interval_quality import clean_intervals, quality_summary
from .interval_events import evaluate_intervals
from .interval_daily import daily_energy_summary, persist_daily_metrics
from .interval_dispatch import dispatch_intervals, dispatch_yesterday_digest, record_retest_day
from .filelock import file_lock


def _now(settings):
    return datetime.now(ZoneInfo(settings.timezone)).replace(tzinfo=None)


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, default=lambda v: v.item() if isinstance(v, np.generic) else v.isoformat())


def _load_samples(store, sid, day, profiles):
    raw = store.read_samples("string", sid, day)
    if raw.empty:
        return raw
    raw = raw.copy()
    raw["ts"] = pd.to_datetime(raw["ts"])
    weather = store.read_samples("weather", sid, day)
    if not weather.empty:
        # 同一时刻同站的实测斜面量；GHI 或日气象模型不能替代 POA。
        cols = ["ts"] + [c for c in ("poa_w_m2", "cell_temp_c", "estimated") if c in weather]
        w = weather[cols].drop_duplicates("ts", keep="last").set_index("ts")
        for col in cols[1:]:
            aligned = raw.ts.map(w[col])
            raw[col] = raw[col].combine_first(aligned) if col in raw else aligned
    inv = store.read_samples("inverter", sid, day)
    flags = [f for f in ("maintenance", "offline", "clipped") if f in inv]
    if flags:
        index = pd.MultiIndex.from_arrays([raw.string_id.map(profiles.set_index("string_id").inverter_id), raw.ts])
        telemetry = inv.drop_duplicates(["inverter_id", "ts"], keep="last").set_index(["inverter_id", "ts"])
        for flag in flags:
            matched = telemetry[flag].reindex(index).astype("string").str.lower().isin(["true", "1", "1.0", "yes"])
            prior = raw[flag].astype("string").str.lower().isin(["true", "1", "1.0", "yes"]) if flag in raw else False
            raw[flag] = prior | matched.to_numpy()
    maintenance = store.query("SELECT scope,target_id FROM events WHERE event_date=? AND event_type='maintenance'",
                              (day.isoformat(),))
    for row in maintenance.itertuples(index=False):
        if row.scope == "station" and row.target_id == sid:
            raw["maintenance"] = True
        elif row.scope in {"string", "inverter"}:
            ids = profiles.loc[profiles[row.scope + "_id"].eq(row.target_id), "string_id"]
            raw.loc[raw.string_id.isin(ids), "maintenance"] = True
    return raw


def _save(store, sid, day, through, events, quality, assessment):
    """日快照、计数和活动事件一起提交。撤回经补采后已消失的判定，保留现场签收轨迹。"""
    day_key = day.isoformat()
    stamp = through.isoformat(timespec="seconds")
    qcols = [c for c in store.table_columns("interval_quality_daily") if c not in ("station_id", "day")]
    records = quality.reindex(columns=qcols).astype(object).where(pd.notna(quality.reindex(columns=qcols)), None)
    event_cols = ["event_id", "station_id", "scope", "target_id", "inverter_id", "kind", "state",
                  "opened_at", "last_at", "triggered_at", "severity"]
    # 内容指纹：判定结果 + 质量行（不含 through）。指纹相同且水位相同 → 这次写入没有新信息
    digest = hashlib.sha1(("|".join(f"{e.get('event_id')}:{e.get('state')}:{e.get('last_at')}" for e in events)
                           + "||" + "|".join(str(v) for v in records.itertuples(index=False, name=None))
                           ).encode("utf-8")).hexdigest()[:16]
    with store.tx() as conn:
        before = conn.execute("SELECT through, revision, content_hash FROM interval_days WHERE station_id=? AND day=?",
                              (sid, day_key)).fetchone()
        if before and before[0] == stamp and before[2] == digest:
            return True                       # 同一水位、同一内容：不重写、不 bump revision、不触发撤回
        if before and before[0] > stamp:
            # 静默丢修正是最难排查的一类问题：至少告诉现场"这一天已有更新的评估，本次回放被跳过"。
            store.alert(day, "warn", "interval_replay",
                        f"{sid} {day_key} 的已有评估截止 {before[0]} 晚于本次回放 {stamp}，"
                        f"本次结果未写入（重放更新日期，或先删除该日快照）")
            return False
        conn.execute("UPDATE interval_events SET withdrawn=1 WHERE station_id=? AND evaluated_day=?", (sid, day_key))
        conn.executemany(
            f"INSERT INTO interval_events ({','.join(event_cols)},evidence_json,evaluated_day,withdrawn) "
            f"VALUES ({','.join('?' for _ in event_cols)},?,?,0) ON CONFLICT(event_id) DO UPDATE SET "
            "state=excluded.state,last_at=excluded.last_at,triggered_at=excluded.triggered_at,severity=excluded.severity,"
            "evidence_json=excluded.evidence_json,evaluated_day=excluded.evaluated_day,withdrawn=0 "
            "WHERE excluded.evaluated_day>=interval_events.evaluated_day",
            [tuple(e.get(c) for c in event_cols) + (_json(e["evidence"]), day_key) for e in events if e["state"] != "record"])
        # 迟到重算的收尾：同一（站, 类型, 目标）上若出现两代"生命周期重叠"的活动事件
        # （典型成因：事件先被推进到 D+1，再回放 D 日时又生成了一个新 episode，而 UPSERT 的
        # evaluated_day 守卫不允许更新旧行），保留 last_at 更新的那条，旧的撤回。
        # 否则同一故障会留下两条活动事件，旧那条不再进入次日 prior，永远不会被恢复/撤回。
        conn.execute("""
            UPDATE interval_events SET withdrawn=1
            WHERE withdrawn=0 AND station_id=? AND EXISTS (
              SELECT 1 FROM interval_events n
               WHERE n.station_id=interval_events.station_id AND n.kind=interval_events.kind
                 AND n.target_id=interval_events.target_id AND n.withdrawn=0
                 AND n.opened_at <= interval_events.last_at
                 AND (n.last_at > interval_events.last_at
                      OR (n.last_at = interval_events.last_at AND n.event_id > interval_events.event_id)))
        """, (sid,))
        # 被撤回的事件必须同步结束它的 case：页面对 withdrawn 事件隐藏了全部表单，
        # 若 case 仍是 open，操作员只能改库，而且它会一直计入月度"在办"分母。
        conn.execute(
            "UPDATE interval_cases SET workflow='retracted', live=0, closed_at=COALESCE(closed_at, ?), "
            "reason=COALESCE(reason, '事件被数据修正撤回') WHERE workflow IN ('open','retest','reopened') "
            "AND event_id IN (SELECT event_id FROM interval_events WHERE station_id=? AND withdrawn=1)",
            (datetime.now().isoformat(timespec="seconds"), sid))
        conn.execute("DELETE FROM interval_quality_daily WHERE station_id=? AND day=?", (sid, day_key))
        conn.executemany(f"INSERT INTO interval_quality_daily(station_id,day,{','.join(qcols)}) VALUES "
                         f"(?,?,{','.join('?' for _ in qcols)})",
                         [(sid, day_key, *r) for r in records.itertuples(index=False,name=None)])
        # 快照必须引用"仍然活动"的那条事件：若快照里放的是刚被撤回的 episode，次日 prior 会把它
        # 再 upsert 回来（withdrawn=0），迟到重算的旧事件就"复活"了。
        snapshot = []
        for event in events:
            if event.get("state") == "record":
                snapshot.append(event)
                continue
            row = conn.execute(
                "SELECT event_id,state,opened_at,last_at,triggered_at,severity,evidence_json "
                "FROM interval_events WHERE station_id=? AND kind=? AND target_id=? AND withdrawn=0 "
                "ORDER BY last_at DESC LIMIT 1",
                (sid, event["kind"], event["target_id"])).fetchone()
            if row is None:
                snapshot.append(event)
                continue
            snapshot.append({**event, "event_id": row[0], "state": row[1], "opened_at": row[2],
                             "last_at": row[3], "triggered_at": row[4], "severity": row[5],
                             "evidence": json.loads(row[6] or "{}")})
        revision = int(before[1] or 0) + 1 if before else 1        # 单调递增，供下游判断"这一天被重算过几次"
        conn.execute(
            "INSERT INTO interval_days (station_id,day,through,snapshot_json,revision,content_hash) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(station_id,day) DO UPDATE SET through=excluded.through, snapshot_json=excluded.snapshot_json, "
            "revision=excluded.revision, content_hash=excluded.content_hash",
            (sid, day_key, stamp, _json(snapshot), revision, digest))
        conn.execute("INSERT OR REPLACE INTO interval_assessments VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (sid, day_key, stamp, datetime.now().isoformat(timespec="seconds"), *assessment))
        latest = conn.execute("SELECT MAX(day) FROM interval_assessments WHERE station_id=?", (sid,)).fetchone()
    if latest and latest[0] and latest[0] > day_key:
        # 回放了比最新评估更旧的日期：它之后那些天是用旧数据算的，必须标脏让下一次正常运行补算
        store.set_state(f"interval:stale:{sid}", {"from": day_key, "at": datetime.now().isoformat(timespec="seconds")})
    return True


def evaluate_station(store, settings, station, day, through, *, delayed=False, available=True):
    sid = station.station_id
    profiles = store.strings(sid)
    if profiles.empty:
        return {"status": "no_profiles"}
    conf = json.loads(station.extra_json or "{}").get("platform_config", {})
    raw = _load_samples(store, sid, day, profiles)
    if raw.empty and not available:
        return {"status": "awaiting_history"}
    unused, production = input_evidence(store, sid, day, settings.thresholds.zero_current_a)
    profiles = profiles[~profiles.string_id.isin(unused)].copy()
    if profiles.empty:
        return {"status": "all_unused"}
    connected = set(profiles.loc[profiles.connection_status.eq("connected") | profiles.n_modules.gt(0), "string_id"]) | set(production)
    raw = raw[raw.string_id.isin(profiles.string_id)] if not raw.empty else raw
    profiles["lat"], profiles["lon"] = station.lat, station.lon
    points = clean_intervals(raw, profiles, day, through=through, config=settings.interval_quality)
    if points.empty:
        return {"status": "awaiting_slot"}
    points["known_connected"] = points.string_id.isin(connected)
    points["channel_is_mppt"] = bool(conf.get("channel_is_mppt", station.platform == "sungrow"))
    prev = store.scalar("SELECT snapshot_json FROM interval_days WHERE station_id=? AND day=?",
                        (sid, (day - timedelta(days=1)).isoformat()))
    events = evaluate_intervals(points, station_id=sid, connected_ids=connected, unused_ids=unused,
                                settings=settings.interval_rules, prior=json.loads(prev) if prev else None)
    energy = daily_energy_summary(points, profiles, settings.interval_daily)
    quality = quality_summary(points).merge(energy, on="string_id", how="left")
    received = int(quality.received.sum())
    expected = int(quality.expected.sum())
    assess = (len(profiles), len(unused), received, expected, int(points.poa_w_m2.notna().sum()), "T-1" if delayed else "历史")
    saved = _save(store, sid, day, through, events, quality, assess)
    if saved:
        store.write_interval_points(sid,day,points)
    if saved and through.date() > day:
        # tick 独立部署时也要能把"已完成的那天"结算掉（原来只有每日链路会写 finished_at，
        # 没装每日任务时 08:00 起天天告警"尚缺结果"）。没有结算行就补一条。
        store.execute(
            "INSERT INTO interval_settlements (station_id,day,finished_at) VALUES (?,?,?) "
            "ON CONFLICT(station_id,day) DO UPDATE SET finished_at=COALESCE(finished_at,excluded.finished_at)",
            (sid, day.isoformat(), datetime.now().isoformat(timespec="seconds")))
        persist_daily_metrics(store, settings, sid, day, points, profiles, store.read_samples("inverter", sid, day), energy=energy)
        record_retest_day(store, settings, station_id=sid, day=day, through=through, points=points,
                          connected_ids=connected, unused_ids=unused)
    return {"status": "ok", "channels": len(profiles), "unused": len(unused), "received": received,
            "expected": expected, "events": sum(e["state"] != "record" for e in events)}


def _collect(settings, store, station, day, now, delayed):
    sid = station.station_id
    key = "interval:source:" + sid
    last = store.get_state(key, {})
    after = last.get("retry_at")
    if after and now < datetime.fromisoformat(after):
        return last["status"]
    # tick 每 5 分钟一次，而槽是 15 分钟：同一槽已经采过就不再打平台接口，
    # 否则华为那种"日配额 = 设备批次数 + 24"的站半天就被 tick 自己打光。
    slot = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0).isoformat()
    if last.get("slot") == slot and last.get("status") == "collected":
        return "collected"
    if delayed and last.get("complete_day") == day.isoformat() and (last.get("checked_after_8") or now.hour < 8):
        return "collected"
    cfg = json.loads(station.extra_json or "{}").get("platform_config", {})
    adapter = build_adapter(station.platform, sid, cfg, store)
    ctx = AgentContext(settings, store, day, [sid])
    ingest = IngestAgent()
    fr, err = ingest._fetch_with_retry(ctx, adapter, day, day, cfg)
    if fr is None:
        blocked = isinstance(err, PlatformAuthorizationError)
        status = "authorization_blocked" if blocked else "fetch_failed"
        retry = timedelta(hours=6) if blocked else timedelta(minutes=15)
        store.set_state(key, {"status": status, "at": now.isoformat(), "retry_at": (now+retry).isoformat()})
        return status
    if fr.strings.empty:
        store.set_state(key, {"status": "awaiting_history", "at": now.isoformat(),
                              "retry_at": (now+timedelta(minutes=60 if delayed else 15)).isoformat()})
        return "awaiting_history"
    ingest._ensure_profile(ctx, sid, adapter, fr, cfg)
    for kind, frame in (("string",fr.strings),("inverter",fr.inverters),("weather",fr.irradiance)):
        if frame is not None and not frame.empty:
            store.write_samples(kind, sid, frame)
    store.set_state(key, {"status": "collected", "at": now.isoformat(), "complete_day": day.isoformat() if delayed else None,
                          "checked_after_8": now.hour >= 8, "slot": slot})
    return "collected"


def run_intervals(settings, store, *, station=None, start=None, end=None, collect=False):
    now = _now(settings)
    replay = bool(start or end)
    if replay and collect:
        raise ValueError("历史回放仅使用已入库遥测，请移除 --collect")
    if not replay and not settings.interval_monitoring:
        return [{"status": "disabled"}]
    lo = date.fromisoformat(start or end) if replay else now.date()
    hi = date.fromisoformat(end or start) if replay else now.date()
    if not lo <= hi <= now.date():
        raise ValueError("日期范围无效")
    rows = []
    stations = store.stations()
    if station and station not in set(stations.station_id):
        raise ValueError("电站不存在")
    for st in stations.itertuples(index=False):
        if station and st.station_id != station:
            continue
        cfg = json.loads(st.extra_json or "{}").get("platform_config", {})
        delayed = st.platform == "sungrow" and not cfg.get("same_day_available", False)
        settle_previous = (not replay) and (not delayed) and now.hour < 6
        first = lo - timedelta(days=1) if (delayed and not replay) or settle_previous else lo
        last = first if not replay else hi
        days = list(pd.date_range(first, last).date)
        stale_from = None
        if not replay:
            stale = store.get_state(f"interval:stale:{st.station_id}") or {}
            try:
                stale_from = date.fromisoformat(stale["from"]) if stale.get("from") else None
            except (TypeError, ValueError):
                stale_from = None
            if stale_from and stale_from < first:
                catch = [stale_from + timedelta(days=k) for k in range(min(3, (first - stale_from).days))]
                days = catch + days
        for day in days:
            row = {"station": st.station_id, "day": day.isoformat()}
            try:
                lock_name = hashlib.sha256(st.station_id.encode()).hexdigest()[:16]
                with file_lock(settings.data_dir / f".interval-{lock_name}.lock"):
                    source = _collect(settings, store, st, day, now, delayed) if collect else "local"
                    row["source"] = source
                    through = min(now, datetime.combine(day + timedelta(days=1),time.min))
                    previous = store.get_state(f"interval:input:{st.station_id}:{day.isoformat()}", {})
                    files = [store.samples_dir / k / st.station_id / (day.isoformat()+".parquet") for k in ("string","inverter","weather")]
                    version = [p.stat().st_mtime_ns if p.exists() else 0 for p in files]
                    signature = [day.isoformat(), version, through.replace(minute=through.minute//15*15,second=0,microsecond=0).isoformat()]
                    if not replay and signature == previous.get("signature"):
                        # 同一个 15 分钟槽内重复 tick、或本日文件没变化 → 不必重算判定与通知
                        row["status"] = "current"
                    else:
                        row.update(evaluate_station(store,settings,st,day,through,delayed=delayed,available=(not replay and not delayed and source == "awaiting_history" and bool(store.available_dates("string", st.station_id)))))
                        if row["status"] == "ok" and not replay:
                            store.set_state(f"interval:input:{st.station_id}:{day.isoformat()}", {"signature": signature})
                    if row["status"] in ("ok", "current"):
                        row["dispatch"] = dispatch_intervals(store,settings,station_id=st.station_id,
                                                            now=now, deliver=not replay and not delayed and source in ("collected", "awaiting_history"))
                        if collect and delayed and source == "collected" and now.hour >= settings.interval_dispatch.digest_hour:
                            row["history_digest"] = dispatch_yesterday_digest(store, settings, station_id=st.station_id, now=now)
            except Exception as exc:
                logging.getLogger("pvdiag").exception("周期运行失败 %s %s", st.station_id, day)
                row.update(status="error", error=type(exc).__name__)
            rows.append(row)
        if not replay and stale_from is not None:
            # 补算进度存回：一次最多 3 天，剩下的下一轮继续
            catch_days = [r["day"] for r in rows if r["station"] == st.station_id and r["day"] < first.isoformat()]
            if catch_days:
                nxt = date.fromisoformat(max(catch_days)) + timedelta(days=1)
                if nxt < first:
                    store.set_state(f"interval:stale:{st.station_id}", {"from": nxt.isoformat(), "at": now.isoformat()})
                else:
                    store.execute("DELETE FROM platform_state WHERE key=?", (f"interval:stale:{st.station_id}",))
    if not replay:
        from .interval_bulletin import publish_due
        if collect and not station:
            publish_due(store, now)
        store.set_state("interval:last_run", {"at": _now(settings).isoformat(timespec="seconds"), "stations": rows})
    return rows




class IntervalHistoryAgent(Agent):
    name = "intervals"
    stage = "十五分钟历史判定与日结"

    def run(self, ctx):
        rows = []
        for station in ctx.stations():
            rows.extend(run_intervals(ctx.settings, ctx.store, station=station, start=ctx.run_date.isoformat()))
        ctx.shared["interval_stations"] = rows
        completed = sum(r["status"] == "ok" for r in rows)
        failed = sum(r["status"] == "error" for r in rows)
        return AgentResult(agent=self.name, status="fail" if failed else "ok" if completed == len(rows) else "warn",
                           summary=f"{completed}/{len(rows)} 站完成历史周期判定，{failed} 站运行失败",
                           metrics={"stations": rows})
