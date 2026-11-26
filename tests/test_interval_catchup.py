"""回放旧日期后的级联补算。

补采后回放 D 日，D+1..今天 的结论仍然是用旧数据算出来的。_save 现在会给这类
"回放了更旧日期"的情况打 stale 标记，下一次正常运行先补算标脏的日期（每轮最多 3 天）。
"""
import pandas as pd

from pvdiag.agents.profile import ProfileAgent
from pvdiag.config import Settings
from pvdiag.interval_run import run_intervals
from pvdiag.storage import Store

D = "2026-11-25"


def _env(tmp_path, monkeypatch, now):
    settings = Settings(data_dir=tmp_path, interval_monitoring=True)
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="T", name="T", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="T", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([
        dict(string_id=f"P{n}", station_id="T", inverter_id="I", mppt=n, n_modules=20, connection_status="connected")
        for n in range(4)]))
    for day in ("2026-11-25", "2026-11-26"):
        times = pd.date_range(f"{day} 09:00", periods=24, freq="15min")
        raw = pd.DataFrame([dict(ts=t, string_id=f"P{n}", current_a=4 + j / 4, voltage_v=360, poa_w_m2=650)
                            for n in range(4) for j, t in enumerate(times)])
        store.write_samples("string", "T", raw)
    monkeypatch.setattr("pvdiag.interval_run._now", lambda settings: now)
    return settings, store


def test_replay_of_older_day_marks_and_next_run_catches_up(tmp_path, monkeypatch):
    settings, store = _env(tmp_path, monkeypatch, __import__("datetime").datetime(2026, 11, 27, 2, 0))
    run_intervals(settings, store, station="T", start="2026-11-25", end="2026-11-25")
    run_intervals(settings, store, station="T", start="2026-11-26", end="2026-11-26")
    assert store.get_state("interval:stale:T") is None

    run_intervals(settings, store, station="T", start=D, end=D)      # 回放更旧的日期
    stale = store.get_state("interval:stale:T")
    assert stale and stale["from"] == D

    rows = run_intervals(settings, store, station="T")               # 下一次正常运行应补算
    days = {r["day"] for r in rows}
    assert "2026-11-25" in days and "2026-11-26" in days, days
    assert store.get_state("interval:stale:T") is None               # 追上后清除
    store.close()
