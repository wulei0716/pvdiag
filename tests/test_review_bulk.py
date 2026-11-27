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


def test_review_and_workorder_search(tmp_path):
    """51 条队列要能按组串/逆变器/编号搜；工单要能按工单号/电站/区域/原因搜。"""
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO workorders (wo_id,station_id,roof_area,cause,status,priority,created_at) "
                  "VALUES ('WO-X','S1','B区屋面','遮挡','draft',1.0,'2026-11-26T10:00:00')")
    store.close()
    client = TestClient(create_app(s))

    hit = client.get("/review?q=p1").text
    assert "p1" in hit and "共 1 条命中" in hit and "p0" not in hit.split("共 1 条命中")[-1]
    assert client.get("/review?q=").status_code == 200          # 空搜索不清空参数也不报错

    wo = client.get("/workorders?q=B区").text
    assert "WO-X" in wo
    assert "WO-X" not in client.get("/workorders?q=不存在的关键词").text
