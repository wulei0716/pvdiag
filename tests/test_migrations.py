"""老库升级：建表 → 补列 → 建索引 的顺序，以及版本台账。

真实事故场景：老库的 interval_events 是旧结构（没有 evaluated_day），而索引定义写了
(station_id, evaluated_day)。如果先建索引再迁移，启动时会 `no such column` 把
CLI / Web / 每日链路全部带崩——而且是在"升级当天"才炸，现场很难归因。
"""
import sqlite3

from pvdiag.storage import SCHEMA_VERSION, Store

LEGACY_INTERVAL_EVENTS = """
CREATE TABLE interval_events (
 event_id TEXT PRIMARY KEY, station_id TEXT NOT NULL, scope TEXT NOT NULL, target_id TEXT NOT NULL,
 inverter_id TEXT, kind TEXT NOT NULL, state TEXT NOT NULL, opened_at TEXT NOT NULL, last_at TEXT NOT NULL,
 triggered_at TEXT, severity INTEGER, evidence_json TEXT NOT NULL, withdrawn INTEGER NOT NULL DEFAULT 0)
"""


def _store(path, tmp_path) -> Store:
    return Store(path, tmp_path / "samples")


def test_legacy_interval_table_is_upgraded_instead_of_crashing(tmp_path):
    db = tmp_path / "old.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(LEGACY_INTERVAL_EVENTS)
    conn.execute("INSERT INTO interval_events VALUES "
                 "('IV-X','S','string','s1','inv','zero_output','alarm','2026-11-01T10:00','2026-11-01T10:15',NULL,1,'{}',0)")
    conn.commit()
    conn.close()

    store = _store(db, tmp_path)          # 旧代码在这里抛 OperationalError: no such column
    assert "evaluated_day" in store.table_columns("interval_events")
    assert store.scalar("SELECT COUNT(*) FROM interval_events") == 1        # 历史行不丢
    assert store.scalar("SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name='idx_interval_station_day'") == 1
    store.close()


def test_schema_version_is_recorded_and_idempotent(tmp_path):
    db = tmp_path / "new.sqlite"
    store = _store(db, tmp_path)
    assert store.schema_version() == SCHEMA_VERSION
    first = store.query("SELECT version, applied_at FROM schema_migrations ORDER BY version").to_dict("records")
    store.close()

    again = _store(db, tmp_path)          # 再开一次：不应该重复写台账
    second = again.query("SELECT version, applied_at FROM schema_migrations ORDER BY version").to_dict("records")
    assert first == second
    again.close()


def test_indexes_are_created_after_migration(tmp_path):
    db = tmp_path / "idx.sqlite"
    store = _store(db, tmp_path)
    names = {r[0] for r in store.query("SELECT name FROM sqlite_master WHERE type='index'").itertuples(index=False)}
    # 这几张表原来完全没有索引，10 万行后页面由秒级变分钟级
    for expected in ("idx_reviews_suspect", "idx_alerts_open", "idx_runs_date_agent", "idx_wo_status"):
        assert expected in names, expected
    store.close()
