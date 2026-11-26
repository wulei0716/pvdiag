"""迟到数据重算的事件对账：同一故障不能留下两条活动事件。

线上成因（审计实测复现）：事件先被 tick 推进到 D+1（evaluated_day=D+1），
之后补采重算 D 日时 UPSERT 的 `WHERE excluded.evaluated_day>=...` 不允许更新旧行，
旧行既没被撤回也没被更新，而快照已按新结果重写 —— 同一故障出现两条活动事件，
旧事件不再进入次日 prior，永远不会被恢复/撤回，永远关不掉。
"""
from datetime import date, datetime

import pandas as pd

from pvdiag.interval_run import _save
from pvdiag.storage import Store
from pvdiag.config import Settings

ASSESS = (3, 0, 0, 0, 0, "历史")


def _event(event_id, opened, last, target="s1"):
    return {"event_id": event_id, "station_id": "S", "scope": "string", "target_id": target,
            "inverter_id": "inv", "kind": "zero_output", "state": "alarm",
            "opened_at": opened, "last_at": last, "triggered_at": opened, "severity": 1,
            "evidence": {"label": "零电流"}}


def _save_day(store, day, through, events):
    empty = pd.DataFrame(columns=[c for c in store.table_columns("interval_quality_daily")
                                  if c not in ("station_id", "day")])
    return _save(store, "S", day, through, events, empty, ASSESS)


def test_replay_does_not_leave_two_active_events(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)

    _save_day(store, date(2026, 11, 10), datetime(2026, 11, 11, 0, 5),
              [_event("IV-A", "2026-11-10T09:45:00", "2026-11-10T10:15:00")])
    # 次日 tick 把同一条事件推进到 D+1
    _save_day(store, date(2026, 11, 11), datetime(2026, 11, 12, 0, 5),
              [dict(_event("IV-A", "2026-11-10T09:45:00", "2026-11-11T09:00:00"))])
    assert store.scalar("SELECT evaluated_day FROM interval_events WHERE event_id='IV-A'") == "2026-11-11"

    # 补采重算 D 日：产生了一个生命周期重叠的新 episode
    _save_day(store, date(2026, 11, 10), datetime(2026, 11, 11, 0, 5),
              [_event("IV-B", "2026-11-10T09:00:00", "2026-11-10T10:30:00")])

    # 保留"最近被评估、且生命周期更长"的那条（A 已经推进到 D+1，次日 prior 还在用它），
    # 本次重算出来的历史 episode（B）撤回 —— 关键是**同一故障只能有一条活动事件**。
    active = store.query("SELECT event_id, last_at FROM interval_events WHERE withdrawn=0 ORDER BY event_id")
    assert list(active["event_id"]) == ["IV-A"], active
    assert store.scalar("SELECT withdrawn FROM interval_events WHERE event_id='IV-B'") == 1
    # 快照也必须指向仍然活动的那条：否则次日 prior 会把已撤回的 episode 又插回来（复活）
    import json as _json
    snap = _json.loads(store.scalar("SELECT snapshot_json FROM interval_days WHERE station_id='S' AND day='2026-11-10'"))
    assert [e["event_id"] for e in snap if e.get("state") != "record"] == ["IV-A"]
    store.close()


def test_separate_episodes_are_not_collapsed(tmp_path):
    """两次真正分开的故障（时间不重叠）必须各自保留。"""
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    _save_day(store, date(2026, 11, 10), datetime(2026, 11, 11, 0, 5),
              [_event("IV-1", "2026-11-10T09:00:00", "2026-11-10T09:30:00")])
    _save_day(store, date(2026, 11, 12), datetime(2026, 11, 13, 0, 5),
              [_event("IV-2", "2026-11-12T09:00:00", "2026-11-12T09:30:00")])
    assert store.scalar("SELECT COUNT(*) FROM interval_events WHERE withdrawn=0") == 2
    store.close()
