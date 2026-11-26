"""反向桥：主链路工单完成 → 间隔 case 推进到 retest（不再重复通知）。"""
from datetime import date

from pvdiag.agents.workorder import WorkOrderAgent
from pvdiag.config import Settings
from pvdiag.storage import Store


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('s1','S1','I',1)")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('p','s1','I','S1','2026-11-20','2026-11-20','string','B','遮挡',3,'dispatched')")
    store.execute("INSERT INTO workorders (wo_id,station_id,roof_area,suspect_ids_json,string_ids_json,cause,symptom,"
                  "checklist_json,status) VALUES ('W1','S1','A区','[\"p\"]','[\"s1\"]','遮挡','x','[]','sent')")
    store.execute("INSERT INTO interval_events (event_id,station_id,scope,target_id,inverter_id,kind,state,opened_at,"
                  "last_at,triggered_at,severity,evidence_json,evaluated_day) VALUES "
                  "('e1','S1','string','s1','I','peer_current','warning','2026-11-20T10:00:00','2026-11-20T11:00:00',"
                  "'2026-11-20T10:15:00',2,'{}','2026-11-20')")
    store.execute("INSERT INTO interval_cases (event_id,workflow,live,created_at) VALUES ('e1','open',1,'2026-11-20T10:00:00')")
    return store


def test_closing_main_workorder_advances_interval_case(tmp_path):
    store = _env(tmp_path)
    WorkOrderAgent.close(store, "W1", "遮挡", "清洗", "已处理", done_date=date(2026, 11, 26))
    assert store.scalar("SELECT workflow FROM interval_cases WHERE event_id='e1'") == "retest"
    assert store.scalar("SELECT repaired_at FROM interval_cases WHERE event_id='e1'") == "2026-11-26"
    assert store.scalar("SELECT action FROM interval_actions WHERE event_id='e1'") == "repair"
    assert store.scalar("SELECT status FROM workorders WHERE wo_id='W1'") == "done"


def test_sync_is_idempotent_and_reports_count(tmp_path):
    store = _env(tmp_path)
    assert WorkOrderAgent.sync_interval_cases(store, ["s1"], date(2026, 11, 26), "第一次") == 1
    assert WorkOrderAgent.sync_interval_cases(store, ["s1"], date(2026, 11, 26), "第二次") == 0
