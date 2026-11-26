"""正式入口可重算，原始历史和现场投递分开留痕。"""
from datetime import date, datetime
import pandas as pd
from fastapi.testclient import TestClient

from pvdiag.agents.profile import ProfileAgent
from pvdiag.config import Settings
from pvdiag.interval_bulletin import publish_due
from pvdiag.interval_run import run_intervals
from pvdiag.storage import Store
from pvdiag.web.app import create_app


def test_historical_workflow_keeps_evidence_and_never_delivers(tmp_path):
    day = date(2024, 1, 9)
    settings = Settings(data_dir=tmp_path, interval_monitoring=True)
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="T", name="T", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="T", inverter_id="I")]))
    profile = pd.DataFrame([dict(string_id=f"P{n}", station_id="T", inverter_id="I", mppt=n, n_modules=20,
                                 connection_status="unused" if n==0 else "connected") for n in range(5)])
    ProfileAgent.import_strings(store, profile)
    times = pd.date_range("2024-01-09 09:00", periods=10, freq="15min")
    raw = pd.DataFrame([dict(ts=t,string_id=f"P{n}",current_a=(0 if n<2 else 4+j/4),
                             voltage_v=360,poa_w_m2=650) for n in range(5) for j,t in enumerate(times)])
    store.write_samples("string","T",raw)
    first = run_intervals(settings,store,station="T",start=str(day))
    assert first[0]["status"] == "ok" and first[0]["unused"] == 1
    ids = store.query("SELECT event_id FROM interval_events WHERE kind='zero_output' AND withdrawn=0").event_id.tolist()
    assert len(ids) == 1
    assert store.scalar("SELECT count(*) FROM interval_cases WHERE event_id=?", ids) == 1
    repeat = run_intervals(settings,store,station="T",start=str(day))
    assert repeat[0]["dispatch"].get("created",0) == 0
    assert store.scalar("SELECT count(*) FROM interval_delivery") == 0
    publish_due(store, datetime(2024,1,10,8,1))
    publish_due(store, datetime(2024,1,10,8,3))
    assert store.scalar("SELECT COUNT(*) FROM interval_bulletins") == 1
    client = TestClient(create_app(settings))
    response = client.get("/api/interval-points/P1",params={"day":str(day)})
    assert response.status_code == 200 and len(response.json()["points"]) == 96
    assert not client.get("/api/interval-points/P0",params={"day":str(day)}).json()["points"]
    assert client.get("/interval-reports").status_code == 200
    store.close()


def test_switch_change_leaves_an_audit_trail(tmp_path):
    """静默/暂停建单是"让监控闭嘴"的开关，必须有操作留痕。"""
    from fastapi.testclient import TestClient
    from pvdiag.web.app import create_app

    settings = Settings(data_dir=tmp_path, interval_monitoring=True)
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="T", name="T", platform="csv")]))
    client = TestClient(create_app(settings))
    client.post("/intervals/switch", data={"scope": "T", "mute": "1"}, follow_redirects=False)
    row = store.query("SELECT level,source,message FROM alerts WHERE source='interval_switch'")
    assert len(row) == 1 and row["level"].iloc[0] == "warn"
    assert "静默通知" in row["message"].iloc[0] and "操作方" in row["message"].iloc[0]
    # 再点一次"保存"但值没变 → 不重复刷告警
    client.post("/intervals/switch", data={"scope": "T", "mute": "1"}, follow_redirects=False)
    assert store.scalar("SELECT COUNT(*) FROM alerts WHERE source='interval_switch'") == 1


def test_switch_expires_automatically(tmp_path):
    """有限期静默：过期后必须自动失效（"忘了关"是监控失效最常见的原因）。"""
    from datetime import datetime, timedelta

    settings = Settings(data_dir=tmp_path, interval_monitoring=True)
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="T", name="T", platform="csv")]))
    past = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
    store.execute("INSERT INTO interval_switches (scope,mute,pause_cases,expires_at) VALUES ('T',1,1,?)", (past,))
    from pvdiag.interval_dispatch import _switches
    with store.tx() as conn:
        assert _switches(conn, "T") == (0, 0)          # 已过期 → 视为未静默
        future = (datetime.now() + timedelta(hours=2)).isoformat(timespec="seconds")
        conn.execute("UPDATE interval_switches SET expires_at=? WHERE scope='T'", (future,))
        assert _switches(conn, "T") == (1, 1)
    store.close()
