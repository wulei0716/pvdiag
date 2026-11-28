"""工单 SLA 自动升级：超时提优先级 + 审计留痕 + 3 天内不重复升级。"""
from datetime import date, timedelta

from pvdiag.agents.workorder import WorkOrderAgent
from pvdiag.config import Settings
from pvdiag.storage import Store


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    old = (date.today() - timedelta(days=6)).isoformat() + "T09:00:00"
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO workorders (wo_id,station_id,suspect_ids_json,string_ids_json,cause,status,"
                  "priority,created_at) VALUES ('W-OLD','S1','[]','[]','遮挡','draft',10.0,?)", (old,))
    store.execute("INSERT INTO workorders (wo_id,station_id,suspect_ids_json,string_ids_json,cause,status,"
                  "priority,created_at) VALUES ('W-NEW','S1','[]','[]','遮挡','draft',10.0,?)",
                  (date.today().isoformat() + "T09:00:00",))
    return s, store


def test_overdue_draft_is_escalated_once(tmp_path):
    s, store = _env(tmp_path)
    escalated = WorkOrderAgent.escalate_sla(store, s)
    assert [r["wo_id"] for r in escalated] == ["W-OLD"]
    assert escalated[0]["new_priority"] == 13.0                     # 10 × 1.3
    row = store.query("SELECT priority, escalation_count FROM workorders WHERE wo_id='W-OLD'").iloc[0]
    assert float(row["priority"]) == 13.0 and int(row["escalation_count"]) == 1
    audit = store.recent_audit(limit=3)
    assert audit.iloc[0]["action"] == "workorder.escalate" and audit.iloc[0]["actor"] == "system"
    # 3 天内不重复升级
    assert WorkOrderAgent.escalate_sla(store, s) == []
    store.close()


def test_escalation_can_be_disabled(tmp_path):
    s, store = _env(tmp_path)
    s.dispatch.sla_escalate = False
    assert WorkOrderAgent.escalate_sla(store, s) == []
    store.close()


def test_within_sla_is_ignored(tmp_path):
    s, store = _env(tmp_path)
    store.execute("UPDATE workorders SET status='verified' WHERE wo_id='W-OLD'")
    assert WorkOrderAgent.escalate_sla(store, s) == []
    store.close()


def test_workorder_page_marks_escalated(tmp_path):
    from fastapi.testclient import TestClient
    from pvdiag.web.app import create_app
    s, store = _env(tmp_path)
    WorkOrderAgent.escalate_sla(store, s)
    store.close()
    html = TestClient(create_app(s)).get("/workorders").text
    assert "↑" in html and "自动升级" in html
