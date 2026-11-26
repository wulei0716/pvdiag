"""电站下线：清点口径、级联删除、整站备份与还原。

这套断言保护的是"删干净"与"能还原"两件事——下线一座站时最容易出的事故是
漏删某张表留下幽灵电站（看板还在/告警天天刷），或者删了库里却忘了 Parquet。
"""
from pathlib import Path

import pandas as pd

from pvdiag.station_admin import remove_station, restore_station, station_summary


def _add_station(store, station_id: str, name: str = "空站"):
    from pvdiag.agents.profile import ProfileAgent
    ProfileAgent.import_stations(store, pd.DataFrame([{
        "station_id": station_id, "name": name, "platform": "csv", "capacity_kwp": 100.0,
        "region": "浙江", "lat": 30.2, "lon": 120.1, "extra_json": "{}", "tariff_json": None,
    }]))


def test_station_summary_distinguishes_empty_from_stale(sim_env):
    s, store, data, cfg = sim_env
    _add_station(store, "EMPTY1", "从未接入")
    summary = station_summary(store, stale_days=3650).set_index("station_id")   # 合成数据是过去日期，放宽"新鲜"口径
    assert bool(summary.loc[cfg.station_id, "fresh"])
    assert summary.loc[cfg.station_id, "state"] == "正常"
    assert summary.loc["EMPTY1", "state"] == "未接入（从无数据）"
    assert summary.loc["EMPTY1", "has_data"] == False           # noqa: E712  (numpy bool)
    assert int(summary.loc["EMPTY1", "strings"]) == 0


def test_remove_refuses_recent_station_unless_forced(sim_env):
    s, store, data, cfg = sim_env
    res = remove_station(store, s, cfg.station_id, stale_days=3650)   # 有数据 → 默认拒绝
    assert res["refused"] and not res["removed"]
    assert "force" in res["reason"]
    assert not store.query("SELECT * FROM stations WHERE station_id=?", (cfg.station_id,)).empty


def test_remove_empty_station_cascades_everywhere(sim_env, tmp_path):
    s, store, data, cfg = sim_env
    _add_station(store, "EMPTY2")
    # 空站也挂了间隔结算与平台状态（这是真实库里出现过的情况）
    store.execute("INSERT OR REPLACE INTO interval_settlements (station_id,day,finished_at) VALUES ('EMPTY2','2026-11-01',NULL)")
    store.set_state("ingest:EMPTY2:failures", 12)
    store.set_state("interval:source:EMPTY2", {"status": "authorization_blocked"})
    res = remove_station(store, s, "EMPTY2")
    assert res["removed"]
    assert res["counts"]["stations"] == 1
    assert store.scalar("SELECT COUNT(*) FROM stations WHERE station_id='EMPTY2'") == 0
    assert store.scalar("SELECT COUNT(*) FROM interval_settlements WHERE station_id='EMPTY2'") == 0
    assert store.get_state("ingest:EMPTY2:failures") is None
    assert store.get_state("interval:source:EMPTY2") is None


def test_remove_forced_purges_strata_and_backup_restores(sim_env):
    s, store, data, cfg = sim_env
    sid = cfg.station_id
    victim = store.query("SELECT string_id, inverter_id FROM strings WHERE station_id=? LIMIT 1", (sid,)).iloc[0]
    store.execute("INSERT INTO events (scope,target_id,event_type,event_date,notes,created_at) VALUES (?,?,?,?,?,?)",
                  ("string", victim.string_id, "cleaning", "2026-10-01", "测试", "2026-10-01T00:00:00"))
    store.execute("INSERT INTO events (scope,target_id,event_type,event_date,notes,created_at) VALUES (?,?,?,?,?,?)",
                  ("station", sid, "maintenance", "2026-10-01", "测试", "2026-10-01T00:00:00"))
    before = {
        "strings": store.scalar("SELECT COUNT(*) FROM strings WHERE station_id=?", (sid,)),
        "suspects": store.scalar("SELECT COUNT(*) FROM suspects WHERE station_id=?", (sid,)),
        "baselines": store.scalar("SELECT COUNT(*) FROM baselines JOIN strings USING(string_id) WHERE strings.station_id=?", (sid,)),
        "daily_features": store.scalar("SELECT COUNT(*) FROM daily_features JOIN strings USING(string_id) WHERE strings.station_id=?", (sid,)),
        "events": store.scalar("SELECT COUNT(*) FROM events WHERE target_id IN (?,?)", (sid, victim.string_id)),
    }
    res = remove_station(store, s, sid, force=True)
    assert res["removed"], res
    assert store.scalar("SELECT COUNT(*) FROM strings WHERE station_id=?", (sid,)) == 0
    assert store.scalar("SELECT COUNT(*) FROM suspects WHERE station_id=?", (sid,)) == 0
    assert store.scalar("SELECT COUNT(*) FROM daily_features JOIN strings USING(string_id) WHERE strings.station_id=?", (sid,)) == 0
    assert store.scalar("SELECT COUNT(*) FROM events WHERE target_id IN (?,?)", (sid, victim.string_id)) == 0
    assert not (Path(s.samples_dir) / "string" / sid).exists()
    assert not (Path(s.samples_dir) / "inverter" / sid).exists()

    backup = Path(res["backup_path"])
    assert backup.exists() and backup.parent.name == "backups"

    restored = restore_station(store, backup)
    assert restored["strings"] == before["strings"]
    assert store.scalar("SELECT COUNT(*) FROM strings WHERE station_id=?", (sid,)) == before["strings"]
    assert store.scalar("SELECT COUNT(*) FROM suspects WHERE station_id=?", (sid,)) == before["suspects"]
    assert store.scalar("SELECT COUNT(*) FROM baselines JOIN strings USING(string_id) WHERE strings.station_id=?", (sid,)) == before["baselines"]
    assert store.scalar("SELECT COUNT(*) FROM daily_features JOIN strings USING(string_id) WHERE strings.station_id=?", (sid,)) == before["daily_features"]
    assert store.scalar("SELECT COUNT(*) FROM events WHERE target_id IN (?,?)", (sid, victim.string_id)) == before["events"]


def test_dry_run_changes_nothing(sim_env):
    s, store, data, cfg = sim_env
    n_before = store.scalar("SELECT COUNT(*) FROM strings")
    res = remove_station(store, s, cfg.station_id, dry_run=True, force=True)
    assert res["dry_run"] and res["counts"]["strings"] == n_before
    assert store.scalar("SELECT COUNT(*) FROM strings") == n_before
    assert (Path(s.samples_dir) / "string" / cfg.station_id).exists()   # 只统计不删文件
