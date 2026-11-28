"""告警语义：同一条不重复写、条件消失会自愈。

之前 alerts 表只增不减：`resolved` 列没人写，看板"告警"面板会把一个已经恢复的
数据时延提示挂一个月，真正的新告警反而被淹掉。这里钉住两条契约：
重复的未处理告警不新增；条件恢复后旧告警被标记已处理（自愈）。
"""
from pvdiag.config import Settings
from pvdiag.storage import Store


def _store(tmp_path) -> Store:
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    return Store(s.db_path, s.samples_dir)


def test_identical_unresolved_alert_is_not_duplicated(tmp_path):
    store = _store(tmp_path)
    msg = "T01 拉取失败 2026-11-20~2026-11-26：接口返回 HTTP 403"
    store.alert("2026-11-27", "error", "ingest", msg)
    store.alert("2026-11-27", "error", "ingest", msg)      # 重跑同一天
    store.alert("2026-11-28", "error", "ingest", msg)      # 次日仍是同一条件
    assert store.scalar("SELECT COUNT(*) FROM alerts") == 1


def test_different_message_is_kept(tmp_path):
    store = _store(tmp_path)
    store.alert("2026-11-27", "warn", "ingest", "T01 拉取失败：HTTP 403")
    store.alert("2026-11-27", "warn", "ingest", "T01 拉取失败：超时")
    assert store.scalar("SELECT COUNT(*) FROM alerts") == 2


def test_resolve_alerts_marks_only_matching_rows(tmp_path):
    store = _store(tmp_path)
    store.alert("2026-11-27", "warn", "monitor", "健康自检失败 · 数据新鲜度 T01：最后数据 2026-11-12")
    store.alert("2026-11-27", "warn", "monitor", "互比偏差分布显著漂移 PSI=0.41")
    store.alert("2026-11-27", "warn", "ingest", "T01 拉取失败：HTTP 403")

    assert store.resolve_alerts(source="monitor", contains="健康自检失败") == 1
    assert store.resolve_alerts(source="ingest", contains="T01") == 1
    left = store.query("SELECT source, message FROM alerts WHERE resolved=0")
    assert len(left) == 1
    assert "漂移" in left["message"].iloc[0]               # 漂移告警不因自检通过而消失

    # 已 resolved 的同一条件可以重新上报（不会因为去重被吞）
    store.alert("2026-11-28", "warn", "ingest", "T01 拉取失败：HTTP 403")
    assert store.scalar("SELECT COUNT(*) FROM alerts WHERE resolved=0") == 2


def test_duplicate_alert_updates_date_and_dedupe(tmp_path):
    """同一未处理告警重复写只刷新日期不新增；历史重复可由 maintain 合并。"""
    from pvdiag.storage import Store
    s = Store(tmp_path / "pvdiag.sqlite", tmp_path / "samples")
    s.alert("2026-11-01", "warn", "baseline", "冷启动")
    s.alert("2026-11-02", "warn", "baseline", "冷启动")
    assert s.scalar("SELECT COUNT(*) FROM alerts WHERE resolved=0") == 1
    assert s.scalar("SELECT run_date FROM alerts WHERE resolved=0") == "2026-11-02"
    # 模拟历史遗留的重复行：去重只留最新
    s.execute("INSERT INTO alerts (run_date,level,source,message,created_at,resolved) VALUES "
              "('2026-10-01','warn','baseline','冷启动','x',0),('2026-10-02','warn','baseline','冷启动','x',0)")
    assert s.dedupe_open_alerts() == 2
    assert s.scalar("SELECT COUNT(*) FROM alerts WHERE resolved=0") == 1
    s.close()


def test_successful_push_is_resolved_info(tmp_path, monkeypatch):
    """推送成功不该变成"未处理告警"（否则看板越积越多）。"""
    from datetime import date
    from pvdiag.config import Settings
    from pvdiag.notify import Notifier
    from pvdiag.storage import Store
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    n = Notifier(s, store)
    monkeypatch.setattr(n, "_deliver", lambda run_date, body: "outbox:ok")
    assert n.send(date(2026, 11, 26), "关键事件", ["[error] 管道断了"], level="error")
    row = store.query("SELECT level, resolved FROM alerts WHERE source='notify'")
    assert len(row) == 1 and int(row["resolved"].iloc[0]) == 1
    assert store.scalar("SELECT COUNT(*) FROM alerts WHERE resolved=0") == 0
    store.close()
