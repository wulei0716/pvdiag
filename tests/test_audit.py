"""操作审计：复核/派单等写操作要留痕，能按人/动作查，只读账号不能看。"""
import pandas as pd
from fastapi.testclient import TestClient

from pvdiag.agents.profile import ProfileAgent
from pvdiag.config import Settings
from pvdiag.storage import Store
from pvdiag.web.app import create_app


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站一", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I1")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="S1-I1-pv1", station_id="S1", inverter_id="I1",
                                                          pv_index=1, n_modules=20)]))
    for i in range(2):
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"p{i}", "S1-I1-pv1", "I1", "S1", "2026-11-26", "2026-11-20", "string", "B", "遮挡",
                       -0.06, 3, "reviewing"))
    store.close()
    return s


def test_confirm_and_reject_write_audit_rows(tmp_path):
    s = _env(tmp_path)
    c = TestClient(create_app(s))
    c.post("/review/p0/confirm", data={"true_cause": "遮挡"}, headers={"Origin": "http://testserver"})
    c.post("/review/p1/reject", data={"reason": "云影"}, headers={"Origin": "http://testserver"})
    store = Store(s.db_path, s.samples_dir)
    rows = store.recent_audit(limit=10)
    actions = rows["action"].tolist()
    assert "review.confirm" in actions and "review.reject" in actions
    assert rows.iloc[0]["actor"] == "admin"               # 未设置口令时默认管理员
    assert any(r["target"] == "p0" for r in rows.to_dict("records"))
    store.close()

    page = c.get("/audit")
    assert page.status_code == 200 and "review.confirm" in page.text
    filtered = c.get("/audit?action=reject")
    assert "review.reject" in filtered.text and "review.confirm" not in filtered.text


def test_audit_is_hidden_from_readonly_role(tmp_path):
    s = _env(tmp_path)
    c = TestClient(create_app(s, token="admin-pass", readonly_token="viewer-pass"))
    c.post("/login", data={"token": "viewer-pass"}, follow_redirects=False)
    assert c.get("/audit").status_code == 403
    c2 = TestClient(create_app(s, token="admin-pass", readonly_token="viewer-pass"))
    c2.post("/login", data={"token": "admin-pass"}, follow_redirects=False)
    assert c2.get("/audit").status_code == 200
