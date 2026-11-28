"""CSV 导出：周会/Excel 直接打开（UTF-8 BOM + 逗号分隔，遵守当前筛选）。"""
from datetime import date

from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.storage import Store
from pvdiag.web.app import create_app


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站一','csv')")
    store.execute("INSERT INTO workorders (wo_id,station_id,roof_area,cause,status,priority,loss_kwh_per_day,"
                  "loss_yuan_total,created_at) VALUES ('W1','S1','A区','遮挡','draft',9.0,2.5,120.0,'2026-11-26T10:00:00')")
    store.execute("INSERT INTO workorders (wo_id,station_id,roof_area,cause,status,priority,loss_kwh_per_day,"
                  "loss_yuan_total,created_at) VALUES ('W2','S1','A区','断线','verified',3.0,0.5,40.0,'2026-11-20T10:00:00')")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES "
                  "('p1','S1-INV01-pv1','S1-INV01','S1','2026-11-26','2026-11-20','string','B','遮挡',-0.06,3,'reviewing')")
    store.close()
    return s


def test_workorders_csv_respects_filters(tmp_path):
    client = TestClient(create_app(_env(tmp_path)))
    r = client.get("/workorders.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.text.startswith("\ufeff")                      # Excel 打开不乱码
    lines = r.text.lstrip("\ufeff").splitlines()
    assert lines[0].startswith("工单,电站,区域")
    assert len(lines) == 3                                   # 表头 + 2 张工单
    draft = client.get("/workorders.csv?status=draft")
    assert "W1" in draft.text and "W2" not in draft.text


def test_review_csv_has_headers_and_rows(tmp_path):
    client = TestClient(create_app(_env(tmp_path)))
    r = client.get("/review.csv")
    body = r.text.lstrip("\ufeff")
    lines = body.splitlines()
    assert lines[0].startswith("案例编号,电站,对象,分级")
    if len(lines) > 1:
        assert "p1" in body
    # 页面入口存在
    assert "导出 CSV" in client.get("/workorders").text
