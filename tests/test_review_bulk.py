"""复核队列批量操作：51 条排队时不该一条条点，但每条仍要写独立标注（可追溯到人）。"""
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
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="s1", station_id="S1", inverter_id="I",
                                                          pv_index=1, n_modules=20)]))
    for i in range(3):
        store.execute(
            "INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
            "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"p{i}", "s1", "I", "S1", "2026-11-26", "2026-11-20", "string", "B", "遮挡", -0.06, 3, "reviewing"))
    store.close()
    return s


def test_bulk_confirm_writes_one_review_per_case(tmp_path):
    s = _env(tmp_path)
    client = TestClient(create_app(s))
    page = client.get("/review")
    assert page.text.count('name="ids"') == 3 and "批量确认" in page.text

    resp = client.post("/review/batch", data={"action": "confirm", "ids": ["p0", "p1"], "true_cause": "遮挡"},
                       follow_redirects=False)
    assert resp.status_code == 303 and "bulk=2" in resp.headers["location"]

    store = Store(s.db_path, s.samples_dir)
    assert store.scalar("SELECT COUNT(*) FROM suspects WHERE status='confirmed'") == 2
    assert store.scalar("SELECT COUNT(*) FROM reviews WHERE decision='confirm'") == 2
    assert store.scalar("SELECT COUNT(*) FROM suspects WHERE status='reviewing'") == 1
    store.close()


def test_bulk_reject_and_unknown_ids_are_skipped(tmp_path):
    s = _env(tmp_path)
    client = TestClient(create_app(s))
    resp = client.post("/review/batch", data={"action": "reject", "ids": ["p2", "NOPE"], "reason": "云影"},
                       follow_redirects=False)
    assert resp.status_code == 303 and "bulk=1" in resp.headers["location"]
    store = Store(s.db_path, s.samples_dir)
    assert store.scalar("SELECT reject_reason FROM reviews WHERE suspect_id='p2'") == "云影"
    store.close()
