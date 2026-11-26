"""日结与"凌晨补昨天"：只部署 tick 时，日结不能永远挂 NULL。

原逻辑只有 `through.date() > day` 才结算，而当日站的 through 永远停在当天 23:5x，
于是 interval_settlements.finished_at 一直是 NULL，08:00 起每天告警"尚缺结果"。
"""
from datetime import date, datetime

import pandas as pd

from pvdiag.agents.profile import ProfileAgent
from pvdiag.config import Settings
from pvdiag.storage import Store


def _env(tmp_path, monkeypatch, now):
    settings = Settings(data_dir=tmp_path, interval_monitoring=True)
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="T", name="T", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="T", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([
        dict(string_id=f"P{n}", station_id="T", inverter_id="I", mppt=n, n_modules=20, connection_status="connected")
        for n in range(4)]))
    times = pd.date_range("2026-11-26 09:00", periods=32, freq="15min")
    raw = pd.DataFrame([dict(ts=t, string_id=f"P{n}", current_a=4 + j / 4, voltage_v=360, poa_w_m2=650)
                        for n in range(4) for j, t in enumerate(times)])
    store.write_samples("string", "T", raw)
    monkeypatch.setattr("pvdiag.interval_run._now", lambda settings: now)
    return settings, store


def test_tick_settles_previous_day_after_midnight(tmp_path, monkeypatch):
    from pvdiag.interval_run import run_intervals
    settings, store = _env(tmp_path, monkeypatch, datetime(2026, 11, 27, 2, 0))
    rows = run_intervals(settings, store, station="T")          # 非回放：凌晨应回头结算 11-26
    by_day = {r["day"]: r for r in rows}
    assert by_day["2026-11-26"]["status"] == "ok", rows
    assert store.scalar("SELECT COUNT(*) FROM interval_daily_metrics WHERE day='2026-11-26'") > 0
    assert store.scalar("SELECT finished_at FROM interval_settlements WHERE station_id='T' AND day='2026-11-26'")
    store.close()


def test_daytime_tick_does_not_reprocess_previous_day(tmp_path, monkeypatch):
    from pvdiag.interval_run import run_intervals
    settings, store = _env(tmp_path, monkeypatch, datetime(2026, 11, 26, 14, 0))
    rows = run_intervals(settings, store, station="T")
    assert [r["day"] for r in rows] == ["2026-11-26"]
    store.close()
