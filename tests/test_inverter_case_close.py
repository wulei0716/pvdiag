"""整机（逆变器级）案例的自愈关闭。

原来 `_reconcile_cases` 里 `if a["scope"] != "string": continue`，整机案例修好了也永远
停在 reviewing，复核队列里挂着、月度 KPI 的"在办"分母一直变大。
"""
from datetime import date, timedelta

import pandas as pd

from pvdiag.agents.base import AgentContext
from pvdiag.agents.detect import DetectAgent
from pvdiag.config import Settings
from pvdiag.storage import Store

TODAY = date(2026, 11, 26)


def _env(tmp_path, devs):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO inverters (inverter_id,station_id) VALUES ('S1-INV01','S1')")
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('S1-INV01-pv1','S1','S1-INV01',1)")
    store.execute(
        "INSERT INTO suspects (suspect_id,inverter_id,station_id,date,first_date,scope,grade,rule_cause,persist_days,status) "
        "VALUES ('inv-case','S1-INV01','S1',?,?, 'inverter','B','MPPT异常',3,'reviewing')",
        ((TODAY - timedelta(days=5)).isoformat(), (TODAY - timedelta(days=5)).isoformat()))
    for k, dev in enumerate(devs):
        d = (TODAY - timedelta(days=len(devs) - 1 - k)).isoformat()
        store.execute("INSERT INTO inverter_baselines (inverter_id,date,norm_noon,station_median_norm,station_n,inv_dev,weather_tag) "
                      "VALUES ('S1-INV01',?,1.0,1.0,3,?,'clear')", (d, dev))
    ctx = AgentContext(settings=s, store=store, run_date=TODAY, station_ids=["S1"])
    return store, ctx


def test_inverter_case_closes_after_recovery(tmp_path):
    store, ctx = _env(tmp_path, [-0.005, -0.003, -0.004])
    DetectAgent()._reconcile_cases(ctx, [], set())
    assert store.scalar("SELECT status FROM suspects WHERE suspect_id='inv-case'") == "closed"
    assert store.scalar("SELECT decision FROM reviews WHERE suspect_id='inv-case'") == "auto_close"


def test_inverter_case_stays_open_while_still_low(tmp_path):
    store, ctx = _env(tmp_path, [-0.005, -0.20, -0.004])
    DetectAgent()._reconcile_cases(ctx, [], set())
    assert store.scalar("SELECT status FROM suspects WHERE suspect_id='inv-case'") == "reviewing"
