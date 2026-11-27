"""tick 主循环：同槽只跑一次、失败落告警、心跳中断能报警。

审计指出 `interval_tick.py` 之前零测试——它恰恰是唯一"每 5 分钟自动跑"的入口，
出错就是静默停摆。
"""
from datetime import datetime

import pytest

from pvdiag import interval_tick as tick
from pvdiag.config import Settings
from pvdiag.storage import Store


class FakeDateTime:
    fixed = datetime(2026, 11, 27, 10, 3)

    @classmethod
    def now(cls, tz=None):
        return cls.fixed.replace(tzinfo=tz) if tz else cls.fixed

    @classmethod
    def fromisoformat(cls, s):
        return datetime.fromisoformat(s)

    @classmethod
    def combine(cls, *a, **k):
        return datetime.combine(*a, **k)


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", interval_monitoring=True)
    settings.ensure_dirs()
    store = Store(settings.db_path, settings.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.close()
    monkeypatch.setattr(tick.Settings, "load", classmethod(lambda cls, path=None: settings))
    monkeypatch.setattr(tick, "datetime", FakeDateTime)
    calls = []
    monkeypatch.setattr(tick.subprocess, "run", lambda *a, **k: calls.append(a))
    return settings, calls


def test_same_slot_runs_once(env):
    settings, calls = env
    tick.main()
    tick.main()                      # 同槽第二次：直接返回
    assert len(calls) == 1
    store = Store(settings.db_path, settings.samples_dir)
    state = store.get_state("interval:watchdog")
    assert state["slot"].startswith("2026-11-27T10:00:00")
    # 当天结算行已建
    assert store.scalar("SELECT COUNT(*) FROM interval_settlements WHERE station_id='S1' AND day='2026-11-27'") == 1
    store.close()


def test_disabled_does_nothing(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", interval_monitoring=False)
    settings.ensure_dirs()
    monkeypatch.setattr(tick.Settings, "load", classmethod(lambda cls, path=None: settings))
    calls = []
    monkeypatch.setattr(tick.subprocess, "run", lambda *a, **k: calls.append(a))
    tick.main()
    assert calls == []


def test_failure_alerts_and_exits_nonzero(env, monkeypatch):
    settings, _ = env

    def boom(*a, **k):
        raise tick.subprocess.CalledProcessError(1, ["pvdiag"])

    monkeypatch.setattr(tick.subprocess, "run", boom)
    with pytest.raises(SystemExit):
        tick.main()
    store = Store(settings.db_path, settings.samples_dir)
    assert store.scalar("SELECT COUNT(*) FROM alerts WHERE source='interval_watchdog' AND level='error'") == 1
    store.close()


def test_heartbeat_gap_raises_watchdog_alert(env, monkeypatch):
    settings, _ = env
    store = Store(settings.db_path, settings.samples_dir)
    store.set_state("interval:watchdog", {"heartbeat": "2026-11-27T09:30:00", "slot": "2026-11-27T09:30:00"})
    store.close()
    tick.main()
    store = Store(settings.db_path, settings.samples_dir)
    assert store.scalar("SELECT COUNT(*) FROM alerts WHERE source='interval_watchdog' AND level='warn'") == 1
    store.close()
