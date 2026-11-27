"""周期事件的责任矩阵、通知凭据及现场闭环。"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
from statistics import median
from urllib.parse import urlsplit

from pydantic import BaseModel, Field


class IntervalDispatchCfg(BaseModel):
    enabled: bool = True
    freshness_minutes: int = Field(default=45, gt=0)
    manager_after_minutes: int = Field(default=10, gt=0)
    company_after_minutes: int = Field(default=30, gt=0)
    digest_hour: int = Field(default=8, ge=0, le=23)
    daily_immediate_limit: int = Field(default=3, ge=1)
    # 复测通过所需的有效证据覆盖率：分母是整段日照窗口，冬季日照短、硬辐照槽更少，
    # 0.8 会让"修好的 case"永远停在 insufficient。可按季节/现场口径调到 0.7。
    retest_coverage: float = Field(default=0.8, gt=0, le=1)
    public_base_url: str = ""   # 运维可访问的控制台 HTTPS 地址


DISPATCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS interval_cases (
    event_id TEXT PRIMARY KEY, workflow TEXT NOT NULL DEFAULT 'open', live INTEGER NOT NULL DEFAULT 0,
    owner TEXT NOT NULL DEFAULT '', assigned_env TEXT NOT NULL DEFAULT '', assignment INTEGER NOT NULL DEFAULT 0,
    received_at TEXT, repaired_at TEXT, closed_at TEXT, reason TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS interval_actions (
    id INTEGER PRIMARY KEY, event_id TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
    note TEXT NOT NULL, at TEXT NOT NULL, photo BLOB, photo_mime TEXT
);
CREATE INDEX IF NOT EXISTS idx_interval_action_event ON interval_actions(event_id);
CREATE TABLE IF NOT EXISTS interval_delivery (
    event_id TEXT NOT NULL, stage TEXT NOT NULL, receiver TEXT, status TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY(event_id,stage)
);
CREATE TABLE IF NOT EXISTS interval_contacts (
    station_id TEXT NOT NULL, area TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL, owner_env TEXT NOT NULL,
    backup TEXT NOT NULL DEFAULT '', backup_env TEXT NOT NULL DEFAULT '',
    manager_env TEXT NOT NULL DEFAULT '', company_env TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(station_id,area)
);
CREATE TABLE IF NOT EXISTS interval_merges (
    event_id TEXT PRIMARY KEY, anchor_id TEXT NOT NULL, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_interval_merges_anchor ON interval_merges(anchor_id);
CREATE TABLE IF NOT EXISTS interval_retests (
    event_id TEXT NOT NULL, repaired_at TEXT NOT NULL, day TEXT NOT NULL,
    measured INTEGER NOT NULL,expected INTEGER NOT NULL,bad INTEGER NOT NULL,result TEXT NOT NULL,
    PRIMARY KEY(event_id,repaired_at,day)
);
CREATE TABLE IF NOT EXISTS interval_switches (
    scope TEXT PRIMARY KEY, mute INTEGER NOT NULL DEFAULT 0, pause_cases INTEGER NOT NULL DEFAULT 0
);
"""


@contextmanager
def db_session(store):
    db = sqlite3.connect(str(store.db_path), timeout=15)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _route(db, settings, event):
    row = db.execute("""
        SELECT c.* FROM interval_contacts c WHERE c.station_id=? AND
        (c.area='' OR c.area=(SELECT roof_area FROM strings WHERE string_id=?))
        ORDER BY length(c.area) DESC LIMIT 1""", (event["station_id"], event["target_id"])).fetchone()
    if row:
        return dict(row)
    return dict(owner="", owner_env=settings.dispatch.station_wecom_webhook_env.get(event["station_id"], ""),
                backup="", backup_env="", manager_env="", company_env="")


def _switches(db, station, now=None):
    """静默/暂停建单：带到期时间，过期自动失效（"忘了关"不该让监控永久闭嘴）。"""
    stamp = _iso(now or datetime.now())
    row = db.execute(
        "SELECT COALESCE(MAX(CASE WHEN mute=1 AND (expires_at IS NULL OR expires_at>?) THEN 1 ELSE 0 END),0),"
        "       COALESCE(MAX(CASE WHEN pause_cases=1 AND (expires_at IS NULL OR expires_at>?) THEN 1 ELSE 0 END),0) "
        "FROM interval_switches WHERE scope IN ('*',?)", (stamp, stamp, station)).fetchone()
    return (row[0], row[1])


def _is_fresh(timestamp, now, minutes):
    if not timestamp:
        return False
    delta = now - datetime.fromisoformat(timestamp)
    return timedelta(0) <= delta <= timedelta(minutes=minutes)


def _webhook(env):
    value = os.getenv(env, "") if env else ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if (parsed.scheme == "https" and parsed.netloc == "qyapi.weixin.qq.com" and
            parsed.path == "/cgi-bin/webhook/send" and parsed.query.startswith("key=")):
        return value
    return None


def _send(webhook, message):
    """仅以企微明确响应为送达依据。超时可能已送达，留待核查。"""
    import requests
    try:
        response = requests.post(webhook, timeout=(3, 8), allow_redirects=False,
                                 json={"msgtype": "markdown", "markdown": {"content": message}})
        if response.status_code == 200:
            code = response.json().get("errcode")
            if type(code) is int:
                return "sent" if code == 0 else "failed"
        if 400 <= response.status_code < 500:
            return "failed"
    except (requests.RequestException, ValueError, AttributeError):
        pass
    return "unknown"


def _message(events, stage, settings, limit: int = 3200):
    """拼通知正文，返回 (文本, 真正写进正文的事件列表)。

    超过长度上限的事件留在下一轮再发：旧实现 break 掉之后仍然把整组标成 sent，
    这些事件的投递记录是假的，而 `sent` 又会抑制后续所有重发/升级。
    """
    labels = {"manager": "一级事件未签收 · 站长", "company": "一级事件未签收 · 公司负责人",
              "history": "昨日历史汇总", "initial": "组串监测事件", "digest": "监测事件日报", "transfer": "事件转派", "copy": "一级事件 · 站长抄送", "remind": "昨日未签收事件"}
    title = stage.split("-")[0]
    base = settings.interval_dispatch.public_base_url.rstrip("/")
    blocks = []
    for event in events:
        evidence = json.loads(event["evidence_json"] or "{}")
        label = evidence.get("label") or event["kind"]
        block = [f"• {event['target_id']}　{label}　{event['last_at']}",
                 f"  实测 {evidence.get('current', '—')}　基准 {evidence.get('reference', '—')}　"
                 f"判定量 {evidence.get('value', '—')}　阈值 {evidence.get('threshold', '—')}"]
        if base.startswith(("https://", "http://")):
            block.append(f"[查看证据与签收]({base}/intervals/{event['event_id']})")
        else:
            block.append(f"事件编号 {event['event_id']}")
        blocks.append("\n".join(block))
    included, parts, size = [], [], 0
    for event, block in zip(events, blocks):
        cost = len(block.encode()) + 1
        if included and size + cost > limit:
            break
        included.append(event)
        parts.append(block)
        size += cost
    head = f"**{labels[title]}**　{events[0]['station_id']}（{len(included)} 条）"
    text = "\n".join([head] + parts)
    if len(included) < len(events):
        text += "\n其余事件见控制台的周期事件列表。"
    return text, included


def _alert_once(db, now, station, detail):
    message = f"{station} 周期事件通知{detail}"
    db.execute("""INSERT INTO alerts (run_date,level,source,message,created_at)
        SELECT ?, 'warn', 'interval_dispatch', ?, ? WHERE NOT EXISTS
        (SELECT 1 FROM alerts WHERE run_date=? AND source='interval_dispatch' AND message=?)""",
               (str(now.date()), message, _iso(now), str(now.date()), message))


def _deliver_group(db, rows, stage, contact, backup, settings, now, send):
    # 同一事件/通知阶段只有一个执行者可认领；网络请求在提交后执行。
    db.execute("BEGIN IMMEDIATE")
    mute, _ = _switches(db, rows[0]["station_id"])
    if mute:
        db.commit()
        return "skipped", 0
    eligible = []
    for event in rows:
        if stage == "copy" and db.execute("SELECT 1 FROM interval_merges WHERE event_id=?", (event["event_id"],)).fetchone():
            continue
        current = db.execute("""SELECT e.state,e.withdrawn,c.workflow FROM interval_events e
            JOIN interval_cases c USING(event_id) WHERE e.event_id=? AND (c.live=1 OR ?=1)""",
                             (event["event_id"], int(stage.startswith("history-")))).fetchone()
        if current and not current["withdrawn"] and (current["workflow"] in ("open", "reopened") or
                (stage == "digest" or stage.startswith("history-")) and current["workflow"] == "auto_recovered"):
            eligible.append(event)
    rows = eligible
    if stage == "initial":
        remaining = []
        for event in rows:
            anchor = db.execute("""SELECT e.event_id FROM interval_events e JOIN interval_delivery d USING(event_id)
                WHERE e.event_id!=? AND e.withdrawn=0 AND e.station_id=? AND e.kind=?
                AND COALESCE(NULLIF(e.inverter_id,''),e.target_id)=? AND d.stage='initial' AND d.status='sent'
                AND d.at BETWEEN ? AND ? AND d.receiver IN (?,?) ORDER BY d.at DESC LIMIT 1""",
                                (event["event_id"], event["station_id"], event["kind"],
                                 event["inverter_id"] or event["target_id"], _iso(now-timedelta(minutes=30)),
                                 _iso(now),contact,backup)).fetchone()
            existing = db.execute("SELECT status,at FROM interval_delivery WHERE event_id=? AND stage=?",
                                  (event["event_id"], stage)).fetchone()
            if existing and existing[0] not in ("no_route", "failed") and not (
                    existing[0] == "sending" and str(existing[1] or "") < _iso(now - timedelta(minutes=15))):
                continue
            if anchor:
                db.execute("INSERT OR IGNORE INTO interval_merges VALUES (?,?,?)", (event["event_id"],anchor[0],_iso(now)))
                db.execute("INSERT OR REPLACE INTO interval_delivery VALUES (?,?,?,'merged',?)",
                           (event["event_id"],stage,contact,_iso(now)))
                continue
            remaining.append(event)
        rows = remaining
    if not rows:
        db.commit()
        return "skipped", 0
    targets = [route for route in dict.fromkeys([contact, backup]) if _webhook(route)]
    if not targets:
        pending = 0
        for event in rows:
            pending += db.execute("INSERT OR IGNORE INTO interval_delivery VALUES (?,?,?,'no_route',?)",
                       (event["event_id"], stage, "", _iso(now))).rowcount
        if pending:
            _alert_once(db, now, rows[0]["station_id"], "缺少可用的责任人路由")
        db.commit()
        return "no_route", pending
    # 先按长度上限算出这一批能发多少，只认领这些；其余留到下一轮（不能假装已送达）
    _, bump = _message(rows, stage, settings)
    stale_before = _iso(now - timedelta(minutes=15))
    claimed = []
    for event in bump:
        cursor = db.execute("""INSERT INTO interval_delivery VALUES (?,?,?,'sending',?)
            ON CONFLICT(event_id,stage) DO UPDATE SET status='sending',at=excluded.at,
            receiver=excluded.receiver
            WHERE interval_delivery.status IN ('no_route','failed')
               OR (interval_delivery.status='sending' AND interval_delivery.at < ?)""",
                            (event["event_id"], stage, targets[0], _iso(now), stale_before))
        if cursor.rowcount:
            claimed.append(event)
    db.commit()
    if not claimed:
        return "skipped", 0
    message, _ = _message(claimed, stage, settings)
    result = "failed"
    receiver = targets[0]
    for receiver in targets:
        result = send(_webhook(receiver), message)
        if result != "failed":
            break
    delivered_at = datetime.now() if send is _send else now
    db.executemany("UPDATE interval_delivery SET receiver=?,status=?,at=? WHERE event_id=? AND stage=?",
                   [(receiver, result, _iso(delivered_at), event["event_id"], stage) for event in claimed])
    if result != "sent":
        _alert_once(db, now, claimed[0]["station_id"], "渠道均未送达" if result == "failed" else "送达状态待核实")
    db.commit()
    return result, len(claimed)


def case_action(store, event_id, action, actor, note="", *, assigned_env="", photo=None, photo_mime=None, now=None):
    now = now or datetime.now()
    actor, note = actor.strip(), note.strip()
    if not actor or len(actor) > 100 or len(note) > 1000:
        raise ValueError("请填写经办人（最多100字），备注最多1000字")
    with db_session(store) as db:
        db.execute("BEGIN IMMEDIATE")
        event = db.execute("""SELECT e.*,c.workflow FROM interval_cases c JOIN interval_events e USING(event_id)
                              WHERE event_id=?""", (event_id,)).fetchone()
        if not event:
            raise KeyError(event_id)
        if event["withdrawn"] or event["workflow"] in ("false_alarm", "verified", "auto_recovered"):
            raise ValueError("事件已结束")
        when = _iso(now)
        if action == "ack":
            if event["workflow"] not in ("open", "reopened"):
                raise ValueError("该事件已签收或已提交处理结果")
            db.execute("UPDATE interval_cases SET workflow='received',owner=?,received_at=? WHERE event_id=?",
                       (actor, when, event_id))
        elif action == "transfer":
            target = db.execute("""SELECT owner,owner_env FROM interval_contacts
                WHERE station_id=? AND owner=? AND owner_env=? UNION SELECT backup,backup_env FROM interval_contacts
                WHERE station_id=? AND backup=? AND backup_env=? LIMIT 1""",
                                (event["station_id"], note, assigned_env, event["station_id"], note, assigned_env)).fetchone()
            if not target or not assigned_env or event["workflow"] == "retest":
                raise ValueError("请选择本电站责任矩阵中的接收人")
            db.execute("""UPDATE interval_cases SET workflow='open',owner=?,assigned_env=?,assignment=assignment+1,
                          received_at=NULL WHERE event_id=?""", (note, assigned_env, event_id))
        elif action == "false_alarm":
            if note not in ("辐照仪漂移", "采集异常", "阈值问题", "现场核实正常", "其他"):
                raise ValueError("请选择误报原因")
            db.execute("UPDATE interval_cases SET workflow='false_alarm',reason=?,closed_at=? WHERE event_id=?",
                       (note, when, event_id))
        elif action in ("repair", "no_work"):
            if not note or event["workflow"] == "retest":
                raise ValueError("请填写处理动作和原因，已经提交的结果请等待复测")
            db.execute("""UPDATE interval_cases SET workflow='retest',repaired_at=?,owner=?,reason=?,
                          received_at=COALESCE(received_at,?) WHERE event_id=?""", (when, actor, note, when, event_id))
            if action == "repair":
                db.execute("INSERT INTO events (scope,target_id,event_type,event_date,notes,created_at) VALUES (?,?,?,?,?,?)",
                           (event["scope"], event["target_id"], "repair", str(now.date()), f"{event_id} {note}", when))
        else:
            raise ValueError("无法识别的操作")
        db.execute("""INSERT INTO interval_actions (event_id,action,actor,note,at,photo,photo_mime)
                      VALUES (?,?,?,?,?,?,?)""", (event_id, action, actor, note, when, photo, photo_mime))


def record_retest_day(store, settings, *, station_id, day, through, points, connected_ids, unused_ids):
    """仅对消缺后的完整日复算相同规则，采集缺失/天气豁免不能充当恢复证据。"""
    if through.date() <= day:
        return
    from .interval_events import assess_retests
    with db_session(store) as db:
        pending = db.execute("""SELECT e.*,c.repaired_at FROM interval_events e
            JOIN interval_cases c USING(event_id) WHERE e.station_id=? AND e.withdrawn=0
            AND c.workflow='retest' AND substr(c.repaired_at,1,10)<?""", (station_id,str(day))).fetchall()
        if not pending:
            return
        stats = assess_retests(points, station_id=station_id, connected_ids=connected_ids, unused_ids=unused_ids,
                               settings=settings.interval_rules, targets={(r["kind"], r["target_id"]) for r in pending})
        weather = db.execute("SELECT weather_tag FROM station_daily WHERE station_id=? AND date=?",
                             (station_id,str(day))).fetchone()
        for r in pending:
            check = stats.get((r["kind"],r["target_id"]), {})
            measured, bad, expected = (check.get(k,0) for k in ("measured","bad","daylight_expected"))
            # 白天电气指标需有晴好日记录。漏电/通信/冻结复测按自身的实际有效时段。
            weather_ok = (r["kind"] not in {"zero_output","peer_current","voltage_deviation","mppt_imbalance","group_common"}
                          or weather and weather[0] == "clear")
            enough = expected > 0 and measured >= max(settings.interval_rules.clear_slots,
                                                       expected * settings.interval_dispatch.retest_coverage)
            relapse = db.execute("""SELECT 1 FROM interval_events WHERE station_id=? AND target_id=? AND kind=?
                AND withdrawn=0 AND substr(triggered_at,1,10)=? LIMIT 1""",
                                 (station_id,r["target_id"],r["kind"],str(day))).fetchone()
            if bad and (relapse or (r["state"] in ("warning","alarm") and r["last_at"][:10] == str(day))):
                verdict = "failed"
            elif enough and weather_ok and bad == 0:
                verdict = "passed"
            else:
                verdict = "insufficient"
            db.execute("INSERT OR REPLACE INTO interval_retests VALUES (?,?,?,?,?,?,?)",
                       (r["event_id"],r["repaired_at"],str(day),measured,expected,bad,verdict))


MAIN_ACTIVE = ("open", "reviewing", "confirmed", "dispatched")


def sync_main_chain(db, event, note: str, now) -> int:
    """单向桥：间隔诊断把同一目标的处置做完后，主链路里的在办案例同步关闭。

    两套体系（suspects/workorders 与 interval_events/cases）各自记账，以前会出现
    "间隔工单修完复查通过，主链路案例还挂在 reviewing"。这里只做 interval → 主链路
    的关闭同步，不反向建单（避免双份工单）。返回同步关闭的案例数。
    """
    scope, target = event["scope"], event["target_id"]
    if scope == "string":
        rows = db.execute("SELECT suspect_id FROM suspects WHERE string_id=? AND status IN (?,?,?,?)",
                          (target, *MAIN_ACTIVE)).fetchall()
    elif scope == "inverter":
        rows = db.execute("SELECT suspect_id FROM suspects WHERE inverter_id=? AND status IN (?,?,?,?)",
                          (target, *MAIN_ACTIVE)).fetchall()
    else:
        rows = db.execute("SELECT suspect_id FROM suspects WHERE station_id=? AND status IN (?,?,?,?)",
                          (target, *MAIN_ACTIVE)).fetchall()
    stamp = _iso(now)
    for r in rows:
        db.execute("UPDATE suspects SET status='closed' WHERE suspect_id=?", (r["suspect_id"],))
        db.execute("INSERT INTO reviews (suspect_id, reviewer, decision, true_cause, reject_reason, note, reviewed_at) "
                   "VALUES (?,?,?,?,?,?,?)",
                   (r["suspect_id"], "system", "auto_close", None, None, note, stamp))
    return len(rows)


def _retest(db, event, now):
    days = db.execute("""SELECT day,result FROM interval_retests WHERE event_id=? AND repaired_at=?
        AND day<? ORDER BY day DESC LIMIT 2""", (event["event_id"],event["repaired_at"],str(now.date()))).fetchall()
    if not days:
        return
    if days[0]["result"] == "failed":
        status, note = "reopened", f"{days[0]['day']} 同类异常复现"
    elif len(days)==2 and all(d["result"]=="passed" for d in days) and (
            datetime.fromisoformat(days[0]["day"])-datetime.fromisoformat(days[1]["day"]) == timedelta(days=1)):
        status, note = "verified", f"{days[1]['day']}、{days[0]['day']} 连续两个完整日同类复测通过"
    else:
        return
    cursor = db.execute("UPDATE interval_cases SET workflow=?,live=?,closed_at=? WHERE event_id=? AND workflow='retest'",
                        (status, 1 if status == "reopened" else 0,
                         _iso(now) if status == "verified" else None, event["event_id"]))
    if cursor.rowcount:
        db.execute("INSERT INTO interval_actions(event_id,action,actor,note,at) VALUES (?,?,?,?,?)",
                   (event["event_id"], status, "周期智能体", note, _iso(now)))
        if status == "reopened":
            # 修了又坏：清掉首报/转派记录，让下一轮重新通知责任人（否则永远停在静默）
            db.execute("DELETE FROM interval_delivery WHERE event_id=? AND stage LIKE 'initial%'", (event["event_id"],))
        elif status == "verified":
            # 间隔侧复查通过 → 主链路里同一目标的在办案例同步关闭
            sync_main_chain(db, event, f"{note}（间隔诊断复查通过，自动关闭主链路案例）", now)


def dispatch_intervals(store, settings, *, now=None, station_id=None, deliver=False, send=None):
    now = now or datetime.now()
    cfg = settings.interval_dispatch
    result = defaultdict(int)
    with db_session(store) as db:
        predicate = " AND e.station_id=?" if station_id else ""
        args = (station_id,) if station_id else ()
        candidates = db.execute("""SELECT e.*,c.workflow,c.live,c.repaired_at,c.assigned_env,c.assignment
            FROM interval_events e LEFT JOIN interval_cases c USING(event_id)
            WHERE e.withdrawn=0 AND e.triggered_at IS NOT NULL AND e.state IN ('warning','alarm','recovered')""" + predicate +
                                " ORDER BY e.triggered_at,e.event_id", args).fetchall()
        groups = defaultdict(list)
        switches = {}
        for event in candidates:
            station = event["station_id"]
            if station not in switches:
                switches[station] = _switches(db, station)
            mute, pause_cases = switches[station]
            fresh = (event["state"] in ("warning", "alarm") and
                     _is_fresh(event["triggered_at"], now, cfg.freshness_minutes) and
                     _is_fresh(event["last_at"], now, cfg.freshness_minutes))
            live = int(deliver and fresh and not mute and cfg.enabled)
            if not event["workflow"]:
                if pause_cases:
                    continue
                route = _route(db, settings, event)
                cursor = db.execute("INSERT OR IGNORE INTO interval_cases(event_id,live,owner,created_at) VALUES (?,?,?,?)",
                                    (event["event_id"], live, route["owner"], _iso(now)))
                result["created"] += cursor.rowcount
            if event["workflow"] == "retest":
                _retest(db, event, now)
                continue
            if event["workflow"] in ("false_alarm", "verified"):
                continue
            if event["state"] == "recovered" and event["workflow"] in (None, "open"):
                db.execute("UPDATE interval_cases SET workflow='auto_recovered',closed_at=? WHERE event_id=? AND workflow='open'",
                           (event["last_at"], event["event_id"]))
            if live and not event["live"]:
                db.execute("UPDATE interval_cases SET live=1 WHERE event_id=?", (event["event_id"],))
            if not deliver or mute or not cfg.enabled or not (live or event["live"]):
                continue
            if event["workflow"] == "received":
                continue
            route = _route(db, settings, event)
            route_env = event["assigned_env"] or route["owner_env"]
            backup = route["backup_env"] if not event["assigned_env"] else ""
            flags = json.loads(event["evidence_json"] or "{}")
            assigned = event["assignment"] or 0
            initial = f"transfer-{assigned}" if assigned else "initial"
            sent = db.execute("SELECT at FROM interval_delivery WHERE event_id=? AND stage IN (?,?) AND status='sent'",
                              (event["event_id"], initial, initial if assigned else "digest")).fetchone()
            if sent:
                if event["state"] == "recovered":
                    continue
                elapsed = now - datetime.fromisoformat(sent["at"])
                if event["severity"] == 1 and flags.get("delivery") != "daily":
                    for name, minutes in (("manager", cfg.manager_after_minutes), ("company", cfg.company_after_minutes)):
                        if elapsed >= timedelta(minutes=minutes):
                            groups[(station, f"{name}-{assigned}", route[name + "_env"], "")].append(event)
                if now.hour >= cfg.digest_hour and sent["at"][:10] == str(now.date() - timedelta(days=1)):
                    groups[(station, f"remind-{now.date()}", route_env, backup)].append(event)
                continue
            daily = flags.get("delivery") == "daily" or event["severity"] >= 3
            if event["severity"] == 2 and not daily:
                earlier = db.execute("""SELECT COUNT(*) FROM interval_cases c JOIN interval_events e USING(event_id)
                    WHERE c.live=1 AND e.withdrawn=0 AND e.station_id=? AND e.severity=2 AND substr(e.triggered_at,1,10)=?
                    AND (e.triggered_at,e.event_id)<(?,?)""", (station, event["triggered_at"][:10],
                                                                event["triggered_at"], event["event_id"])).fetchone()[0]
                daily = earlier >= cfg.daily_immediate_limit
            if daily and not assigned:
                due = datetime.combine(datetime.fromisoformat(event["triggered_at"]).date() + timedelta(days=1),
                                       datetime.min.time()).replace(hour=cfg.digest_hour)
                if due <= now < due + timedelta(days=1):
                    groups[(station, "digest", route_env, backup)].append(event)
                continue
            if (fresh or assigned) and event["state"] != "recovered":
                groups[(station, initial, route_env, backup)].append(event)
                if not assigned and event["severity"] == 1 and route["manager_env"] and route["manager_env"] != route_env:
                    groups[(station, "copy", route["manager_env"], "")].append(event)
        db.commit()
        for (_, stage, route_env, backup), events in groups.items():
            status, count = _deliver_group(db, events, stage, route_env, backup, settings, now, send or _send)
            result[status] += count
    return dict(result)

def dispatch_yesterday_digest(store, settings, *, station_id, now=None, send=None):
    """实际 T-1 采集完成后，08:00 起汇总昨日触发的事件。历史回放不调用此入口。"""
    now = now or datetime.now()
    if not settings.interval_dispatch.enabled or now.hour < settings.interval_dispatch.digest_hour:
        return {}
    day = str(now.date() - timedelta(days=1))
    result = defaultdict(int)
    with db_session(store) as db:
        if _switches(db, station_id)[0]:
            return {}
        events = db.execute("""SELECT e.* FROM interval_events e JOIN interval_cases c USING(event_id)
            WHERE e.station_id=? AND e.withdrawn=0 AND substr(e.triggered_at,1,10)=? AND e.evaluated_day=?
            AND c.workflow IN ('open','auto_recovered') AND e.state IN ('warning','alarm','recovered')
            ORDER BY e.severity,e.opened_at""", (station_id,day,day)).fetchall()
        groups = defaultdict(list)
        for e in events:
            route = _route(db,settings,e)
            groups[(route["owner_env"],route["backup_env"])].append(e)
        for (primary,backup), rows in groups.items():
            status, n = _deliver_group(db, rows, f"history-{day}", primary, backup, settings, now, send or _send)
            result[status] += n
    return dict(result)


def seven_day_effect(db, event):
    """按同群 DC 电量校正天气的七日挽回电量估计。只比较两个窗口均完整的固定同行。"""
    if not event["repaired_at"] or event["scope"] != "string":
        return None
    done = datetime.fromisoformat(event["repaired_at"]).date()
    prior = [str(done-timedelta(days=n)) for n in range(1,8)]
    after = [str(done+timedelta(days=n)) for n in range(1,8)]
    if datetime.now().date() <= done+timedelta(days=7):
        return None
    rows = db.execute("""SELECT q.string_id,q.day,q.dc_kwh FROM interval_quality_daily q
        JOIN strings s ON s.string_id=q.string_id JOIN strings t ON t.string_id=?
        WHERE s.station_id=t.station_id AND s.inverter_id=t.inverter_id AND s.group_key=t.group_key
        AND t.group_key!='' AND COALESCE(s.n_parallel,1)=COALESCE(t.n_parallel,1)
        AND COALESCE(s.known_shading,0)=0 AND q.day BETWEEN ? AND ?
        AND q.expected>=96 AND q.received>=0.99*q.expected AND q.energy_pairs>=0.95*(q.expected-1)
        AND q.dc_kwh>=0 AND COALESCE(q.frozen_slots,0)=0 AND COALESCE(q.invalid_slots,0)=0""",
                      (event["target_id"],min(prior),max(after))).fetchall()
    series = defaultdict(dict)
    for r in rows:
        series[r["string_id"]][r["day"]] = r["dc_kwh"]
    target = series.pop(event["target_id"],{})
    days = prior+after
    if not all(d in target for d in days):
        return None
    peers = [v for v in series.values() if all(v.get(d,0)>0 for d in days)]
    if len(peers)<2:
        return None
    ref = {d:median(v[d] for v in peers) for d in days}
    before_kwh, after_kwh = sum(target[d] for d in prior), sum(target[d] for d in after)
    before_ratio = before_kwh/sum(ref[d] for d in prior)
    expected = sum(ref[d] for d in after)*before_ratio
    return dict(before=before_kwh, after=after_kwh, delta=after_kwh-expected, peers=len(peers))
