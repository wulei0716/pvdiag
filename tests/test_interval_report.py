from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import DictLoader, Environment
from starlette.responses import HTMLResponse

from pvdiag.config import Settings
from pvdiag.storage import Store
from pvdiag.web.interval_quality import QUALITY_TEMPLATES, quality_report, quality_router
from pvdiag.web.templates import BASE


def test_quality_uses_observed_denominators_and_three_completed_dates(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.samples_dir)
    store.execute("INSERT INTO stations(station_id,name,platform) VALUES('S','实际站','sungrow')")
    for day in (1, 2, 3, 4):
        key = f"2026-11-{day:02d}"
        through = key + "T16:00:00" if day == 4 else f"2026-11-{day+1:02d}T00:00:00"
        store.execute("INSERT INTO interval_assessments(station_id,day,through,finished_at) VALUES(?,?,?,?)",
                      ("S", key, through, through))
        store.execute("""INSERT INTO interval_quality_daily(station_id,day,string_id,inverter_id,
            expected,received,valid,health_valid,health_expected,invalid_slots,frozen_slots,drift_slots)
            VALUES(?,?,?, ?,96,86,48,18,20,3,0,0)""", ("S", key, "s1", "inv"))
    store.execute("INSERT INTO interval_settlements VALUES('S','2026-11-01','2026-11-02T07:59:59')")
    store.execute("INSERT INTO interval_settlements VALUES('S','2026-11-02',NULL)")
    store.set_state("interval:source:S", {"status": "authorization_blocked", "at": "2026-11-03T12:00:00",
                                         "retry_at": "2026-11-03T18:00:00", "secret": "should_not_render"})
    result = quality_report(store, settings, month="2026-11", now=datetime(2026, 11, 4, 12))
    assert result["stations"][0]["mode"] == "T-1"
    assert result["stations"][0]["evaluated_day"] == "2026-11-04"
    assert result["stations"][0]["source_label"] == "平台授权受阻"
    assert result["maintenance"] == [{"station_id": "S", "string_id": "s1", "inverter_id": "inv",
                                      "last_day": "2026-11-03", "worst_rate": 0.9}]
    metrics = {m["name"]: m for m in result["metrics"]}
    # 只统计 4 天里"已完成"的 3 天（第 4 天 through=当天 16:00，进行中的半天不进月报分母）
    assert (metrics["采集完整率"]["numerator"], metrics["采集完整率"]["denominator"]) == (258, 288)
    assert metrics["查准率"]["value"] is None
    assert metrics["日终按时完成率"]["value"] == 0.5
    assert metrics["对时超差槽数"]["value"] is None
    assert "should_not_render" not in str(result)
    assert result["rankings"]["无效值"][0]["slots"] == 12
    store.execute("DELETE FROM interval_assessments WHERE day='2026-11-02'")
    assert not quality_report(store, settings, month="2026-11")["maintenance"]
    assert not quality_report(store, settings, month="2026-12")["maintenance"]
    with pytest.raises(ValueError):
        quality_report(store, settings, month="20-12")


def test_quality_acceptance_tallies_missed_online_deliveries_and_scopes_stations(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(settings.db_path, settings.samples_dir)
    store.execute("INSERT INTO stations(station_id,name,platform) VALUES('S','检验站','csv')")
    events = [("E1", 1, "verified"), ("E2", 1, "false_alarm"), ("E3", 0, "open")]
    for event, live, workflow in events:
        store.execute("""INSERT INTO interval_events(event_id,station_id,scope,target_id,kind,state,
                      opened_at,last_at,triggered_at,severity,evidence_json,evaluated_day)
                      VALUES(?,'S','string','s1','zero_output','alarm','2026-11-01T12:00:00',
                      '2026-11-01T12:15:00','2026-11-01T12:30:00',1,'{}','2026-11-01')""", (event,))
        store.execute("""INSERT INTO interval_cases(event_id,workflow,live,created_at)
                      VALUES(?,?,?,'2026-11-01T12:30:00')""", (event, workflow, live))
    store.execute("INSERT INTO interval_delivery VALUES('E1','initial','a','sent','2026-11-01T12:45:00')")
    env = Environment(loader=DictLoader({"base.html": BASE, **QUALITY_TEMPLATES}), autoescape=True)
    app = FastAPI()
    app.include_router(quality_router(store, settings,
        lambda name, **kw: HTMLResponse(env.get_template(name).render(stations=[], **kw))))
    client = TestClient(app)
    data = quality_report(store, settings, month="2026-11", station="S", now=datetime(2026, 11, 2, 12))
    assert client.get("/api/interval-quality", params={"month": "2026-11", "station": "S"}).status_code == 200
    rows = {r["name"]: r for r in data["metrics"]}
    assert rows["45 分钟内送达率"]["value"] == 0.5
    assert rows["查准率"]["denominator"] == 2 and rows["误报率"]["value"] == 0.5
    assert client.get("/interval-quality?month=2026-11").status_code == 200
    assert "数据质量与验收" in client.get("/interval-quality?month=2026-11").text
    assert client.get("/api/interval-quality?month=nonsense").status_code == 422
    assert client.get("/api/interval-quality?station=invalid").status_code == 404


def test_quality_page_shows_event_trend(tmp_path):
    """数据质量页连上事件视角：近 14 天事件趋势 + 类型分布。"""
    from datetime import date, timedelta
    from fastapi.testclient import TestClient
    from pvdiag.config import Settings
    from pvdiag.storage import Store
    from pvdiag.web.app import create_app
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    today = date.today()
    for k, kind in enumerate(["zero_output", "zero_output", "partial_zero", "frozen"]):
        day = (today - timedelta(days=k)).isoformat()
        store.execute("INSERT INTO interval_events (event_id,station_id,scope,target_id,inverter_id,kind,state,"
                      "opened_at,last_at,triggered_at,severity,evidence_json,evaluated_day) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"e{k}", "S1", "string", f"S1-I-pv{k}", "I", kind, "alarm", f"{day}T10:00:00",
                       f"{day}T11:00:00", f"{day}T10:00:00", 1, "{}", day))
    store.close()
    html = TestClient(create_app(s)).get("/interval-quality").text
    assert "近 14 天周期事件" in html and "共 4 件" in html
    assert "zero_output" in html           # 类型分布图里出现
