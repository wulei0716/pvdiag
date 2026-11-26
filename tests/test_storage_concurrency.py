"""存储层并发：同进程多线程共用一条 SQLite 连接必须串行化。

真实部署里同一个库同时被三种进程用：常驻 Web 控制台（FastAPI 同步端点跑在线程池）、
launchd 每天的巡检任务、间隔 tick。曾经的问题是最坏情况下 `database is locked`
或 "recursive use of cursors"，这里用并发读写把契约钉住。
"""
import threading

from pvdiag.config import Settings
from pvdiag.storage import Store


def test_concurrent_readers_and_writers_do_not_interleave(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    errors: list[BaseException] = []
    writers, per_writer, readers = 4, 25, 3

    def write(i: int) -> None:
        try:
            for k in range(per_writer):
                store.execute(
                    "INSERT INTO alerts (run_date, level, source, message, created_at) VALUES (?,?,?,?,?)",
                    ("2026-11-27", "info", f"t{i}", f"消息 {i}-{k}", "2026-11-27T00:00:00"))
        except BaseException as e:                    # pragma: no cover - 失败才走到
            errors.append(e)

    def read() -> None:
        try:
            for _ in range(40):
                assert isinstance(store.query("SELECT * FROM alerts").shape[0], int)
                store.scalar("SELECT COUNT(*) FROM alerts")
                store.query("SELECT name FROM sqlite_master")
        except BaseException as e:                    # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(writers)]
    threads += [threading.Thread(target=read) for _ in range(readers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, errors
    assert store.scalar("SELECT COUNT(*) FROM alerts") == writers * per_writer
    assert store.quick_check() == "ok"


def test_transaction_rolls_back_atomically(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO alerts (run_date, level, source, message, created_at) VALUES ('2026-11-27','info','a','before','-')")
    try:
        with store.tx() as conn:
            conn.execute("INSERT INTO alerts (run_date, level, source, message, created_at) VALUES ('2026-11-27','info','b','during','-')")
            raise RuntimeError("半途失败")
    except RuntimeError:
        pass
    assert store.scalar("SELECT COUNT(*) FROM alerts") == 1
    assert store.scalar("SELECT message FROM alerts") == "before"


def test_upsert_updates_only_given_columns(tmp_path):
    """只提供部分列时不能把其它列清成 NULL（INSERT OR REPLACE 的老坑）。"""
    import pandas as pd
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.upsert_df("strings", pd.DataFrame([{
        "string_id": "I1-pv1", "station_id": "S1", "inverter_id": "I1", "n_modules": 20,
        "azimuth": 180.0, "tilt": 20.0, "known_shading": 1, "shading_note": "东侧女儿墙", "notes": "现场确认"}]))
    # 只带三列做一次"补档案"式更新（模拟 import_strings 只填了朝向）
    store.upsert_df("strings", pd.DataFrame([{"string_id": "I1-pv1", "tilt": 35.0, "n_modules": 22}]))
    row = store.query("SELECT tilt, n_modules, known_shading, shading_note, notes, azimuth FROM strings "
                      "WHERE string_id='I1-pv1'").iloc[0]
    assert row["tilt"] == 35.0 and row["n_modules"] == 22
    assert row["known_shading"] == 1                  # 没提供的列保持原值
    assert row["shading_note"] == "东侧女儿墙"
    assert row["notes"] == "现场确认"
    assert row["azimuth"] == 180.0


def test_readonly_store_rejects_writes(tmp_path):
    import sqlite3
    import pytest
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    Store(s.db_path, s.samples_dir).execute(
        "INSERT INTO alerts (run_date, level, source, message, created_at) VALUES ('2026-11-27','info','x','y','-')")
    ro = Store(s.db_path, s.samples_dir, readonly=True)
    assert ro.scalar("SELECT COUNT(*) FROM alerts") == 1
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO alerts (run_date, level, source, message, created_at) VALUES ('2026-11-27','info','x','z','-')")
