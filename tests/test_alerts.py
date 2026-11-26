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
