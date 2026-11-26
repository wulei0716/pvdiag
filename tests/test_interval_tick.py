"""tick 的采集幂等：同一个 15 分钟槽只打一次平台接口。

原来每 5 分钟 tick 都向平台重拉一遍：华为那种"日配额 = 设备批次数 + 24"的站，
半天就被自己的 tick 打光配额，晚上日回补反而拿不到额度。
"""
from datetime import date, datetime

import pandas as pd
import pytest

from pvdiag.adapters.base import FetchResult
from pvdiag.agents.ingest import IngestAgent
from pvdiag.config import Settings
from pvdiag.interval_run import _collect
from pvdiag.storage import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform,extra_json) VALUES ('S1','站','csv','{}')")
    station = store.query("SELECT * FROM stations WHERE station_id='S1'").iloc[0]

    calls = []

    def fake_fetch(self, ctx, adapter, lo, hi, pconf):
        calls.append((lo, hi))
        ts = pd.date_range(f"{lo} 10:00", periods=2, freq="5min")
        return FetchResult(
            strings=pd.DataFrame({"string_id": ["S1-INV01-pv1"] * 2, "ts": ts,
                                  "current_a": [5.0, 6.0], "voltage_v": [600.0, 600.0]}),
            inverters=pd.DataFrame({"inverter_id": ["S1-INV01"] * 2, "ts": ts, "pac_kw": [3.0, 3.5]}),
        ), None

    monkeypatch.setattr(IngestAgent, "_fetch_with_retry", fake_fetch)
    monkeypatch.setattr("pvdiag.interval_run.build_adapter", lambda *a, **k: object())
    yield store, s, station, calls
    store.close()


def test_same_slot_is_collected_once(env):
    store, s, station, calls = env
    day = date(2026, 11, 26)
    first = _collect(s, store, station, day, datetime(2026, 11, 26, 10, 2), delayed=False)
    again = _collect(s, store, station, day, datetime(2026, 11, 26, 10, 7), delayed=False)
    assert first == again == "collected"
    assert len(calls) == 1, "同一 15 分钟槽内重复 tick 不应再打平台接口"

    _collect(s, store, station, day, datetime(2026, 11, 26, 10, 17), delayed=False)   # 下一槽
    assert len(calls) == 2
