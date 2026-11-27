"""整机工单的复查证据：不能因为"没有组串列表"就直接判定已归零。

线上事故形态：逆变器级（MPPT）案例生成的工单 string_ids_json 为空，
复查循环 `for s in strings` 一次都不执行 → ok_all 保持 True → 直接 verified 并把
全部嫌疑 closed，即使那台机仍然低发 30%。
"""
import json
from datetime import date, timedelta

import pytest

from pvdiag.agents.base import AgentContext
from pvdiag.agents.workorder import WorkOrderAgent
from pvdiag.config import Settings
from pvdiag.storage import Store

DAY = date(2026, 11, 20)


def _env(tmp_path, dev_after: float):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO inverters (inverter_id,station_id,model) VALUES ('S1-INV01','S1','X')")
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('S1-INV01-pv1','S1','S1-INV01',1)")
    store.execute(
        "INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,rule_cause,"
        "persist_days,status) VALUES ('S1-INV01@inv@2026-11-18',NULL,'S1-INV01','S1','2026-11-18','2026-11-18',"
        "'inverter','B','MPPT异常',2,'dispatched')")
    closed = DAY - timedelta(days=1)
    store.execute(
        "INSERT INTO workorders (wo_id,station_id,roof_area,suspect_ids_json,string_ids_json,cause,status,closed_at,recheck_due) "
        "VALUES ('WO-1','S1','A区',?,?,'MPPT异常','done',?,?)",
        (json.dumps(["S1-INV01@inv@2026-11-18"]), json.dumps([]), closed.isoformat(), DAY.isoformat()))
    for k in range(4):                      # 处理后 4 个晴好天
        d = (closed + timedelta(days=k + 1)).isoformat()
        store.execute("INSERT INTO inverter_baselines (inverter_id,date,norm_noon,station_median_norm,station_n,inv_dev,weather_tag) "
                      "VALUES ('S1-INV01',?,1.0,1.0,3,?,'clear')", (d, dev_after))
    ctx = AgentContext(settings=s, store=store, run_date=DAY, station_ids=["S1"])
    return s, store, ctx


def test_inverter_workorder_reopens_when_still_low(tmp_path):
    s, store, ctx = _env(tmp_path, -0.30)          # 仍低发 30%
    WorkOrderAgent().recheck(ctx)
    wo = store.query("SELECT status, recheck_result FROM workorders WHERE wo_id='WO-1'").iloc[0]
    assert wo["status"] == "reopened", wo
    assert store.scalar("SELECT status FROM suspects WHERE suspect_id='S1-INV01@inv@2026-11-18'") == "dispatched"


def test_inverter_workorder_verifies_when_recovered(tmp_path):
    s, store, ctx = _env(tmp_path, -0.005)         # 回到正常带
    WorkOrderAgent().recheck(ctx)
    assert store.scalar("SELECT status FROM workorders WHERE wo_id='WO-1'") == "verified"
    assert store.scalar("SELECT status FROM suspects WHERE suspect_id='S1-INV01@inv@2026-11-18'") == "closed"


def test_workorder_without_any_evidence_is_not_autoverified(tmp_path):
    s, store, ctx = _env(tmp_path, -0.30)
    store.execute("UPDATE workorders SET suspect_ids_json='[]' WHERE wo_id='WO-1'")
    WorkOrderAgent().recheck(ctx)
    assert store.scalar("SELECT status FROM workorders WHERE wo_id='WO-1'") == "done"
    assert store.scalar("SELECT recheck_due FROM workorders WHERE wo_id='WO-1'") is None
    assert "转人工" in store.scalar("SELECT recheck_result FROM workorders WHERE wo_id='WO-1'")


def test_stale_workorders_are_reported(tmp_path):
    """卡住的工单要在每日巡检里被点名（草稿没确认/派了没完工/完工没复查）。"""
    import json
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO workorders (wo_id,station_id,suspect_ids_json,string_ids_json,cause,status,created_at) "
                  "VALUES ('WO-OLD','S1','[]','[]','遮挡','draft','2026-11-10T10:00:00')")
    store.execute("INSERT INTO workorders (wo_id,station_id,suspect_ids_json,string_ids_json,cause,status,created_at,sent_at) "
                  "VALUES ('WO-NEW','S1','[]','[]','遮挡','sent','2026-11-26T10:00:00','2026-11-26T10:00:00')")
    stale = WorkOrderAgent.stale_workorders(store, days=7)
    ids = [r["wo_id"] for r in stale]
    assert "WO-OLD" in ids and "WO-NEW" not in ids
    assert stale[0]["age_days"] >= 7
    store.close()
