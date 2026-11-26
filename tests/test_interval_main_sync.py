"""两套事件体系的单向桥：间隔诊断复查通过 → 主链路案例同步关闭。

以前 interval 工单修完、复查通过，主链路 suspects 还挂在 reviewing，
首页 KPI 与复核队列继续把它算成"在办"，人会重复上门。
"""
from datetime import datetime, timedelta

from pvdiag.config import Settings
from pvdiag.interval_dispatch import _retest, db_session, sync_main_chain
from pvdiag.storage import Store

NOW = datetime(2026, 11, 27, 9, 0)


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO inverters (inverter_id,station_id) VALUES ('I','S1')")
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('s1','S1','I',1)")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('sus1','s1','I','S1','2026-11-20','2026-11-20','string',"
                  "'B','断线/未接',3,'reviewing')")
    store.execute("INSERT INTO interval_events (event_id,station_id,scope,target_id,inverter_id,kind,state,opened_at,"
                  "last_at,triggered_at,severity,evidence_json,evaluated_day) VALUES "
                  "('e1','S1','string','s1','I','zero_output','alarm','2026-11-20T09:00:00','2026-11-20T10:00:00',"
                  "'2026-11-20T09:15:00',1,'{}','2026-11-20')")
    store.execute("INSERT INTO interval_cases (event_id,workflow,live,repaired_at,created_at) "
                  "VALUES ('e1','retest',1,'2026-11-24','2026-11-20T09:00:00')")
    for day in ("2026-11-24", "2026-11-25"):
        store.execute("INSERT INTO interval_retests (event_id,repaired_at,day,measured,expected,bad,result) "
                      "VALUES ('e1','2026-11-24',?,60,60,0,'passed')", (day,))
    return store


def test_verified_retest_closes_main_case(tmp_path):
    store = _env(tmp_path)
    with db_session(store) as db:
        event = dict(db.execute("SELECT * FROM interval_events WHERE event_id='e1'").fetchone())
        event["repaired_at"] = "2026-11-24"
        _retest(db, event, NOW)
    assert store.scalar("SELECT workflow FROM interval_cases WHERE event_id='e1'") == "verified"
    assert store.scalar("SELECT status FROM suspects WHERE suspect_id='sus1'") == "closed"
    assert store.scalar("SELECT decision FROM reviews WHERE suspect_id='sus1'") == "auto_close"
    store.close()


def test_sync_scopes_string_inverter_and_station(tmp_path):
    store = _env(tmp_path)
    store.execute("INSERT INTO suspects (suspect_id,inverter_id,station_id,date,first_date,scope,grade,rule_cause,"
                  "persist_days,status) VALUES ('inv1','I','S1','2026-11-20','2026-11-20','inverter','B','MPPT异常',3,'reviewing')")
    with db_session(store) as db:
        assert sync_main_chain(db, {"scope": "string", "target_id": "s1"}, "测", NOW) == 1
        assert sync_main_chain(db, {"scope": "inverter", "target_id": "I"}, "测", NOW) == 1
        assert sync_main_chain(db, {"scope": "station", "target_id": "S1"}, "测", NOW) == 0   # 都已关闭
    store.close()
