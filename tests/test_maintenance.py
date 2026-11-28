"""每日收尾：数据库快照 + 日志按大小轮转。

launchd 的 `>>` 重定向不会自己轮转，跑几个月 web.log/daily.log 会长到几百 MB。
"""
from types import SimpleNamespace

from pvdiag.cli import cmd_maintain
from pvdiag.storage import Store


def _args(cfg, **kw):
    base = dict(config=str(cfg), data_dir=None, verbose=False, workers=None, keep=2, log_mb=1)
    base.update(kw)
    return SimpleNamespace(**base)


def test_maintain_snapshots_db_and_rotates_big_logs(tmp_path):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    (data / "logs" / "big.log").write_bytes(b"x" * 1_500_000)      # 1.5MB > 1MB 阈值
    (data / "logs" / "small.log").write_text("ok", encoding="utf-8")
    Store(data / "pvdiag.sqlite", data / "samples").close()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"data_dir: {data}\n", encoding="utf-8")

    cmd_maintain(_args(cfg))

    assert list((data / "backups").glob("db-*.sqlite")), "应生成数据库快照"
    rotated = list((data / "logs").glob("big.*.log"))
    assert rotated, "超过阈值的日志应被重命名轮转"
    assert (data / "logs" / "small.log").exists(), "小日志不动"


def test_maintain_keep_prunes_old_snapshots(tmp_path):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    Store(data / "pvdiag.sqlite", data / "samples").close()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"data_dir: {data}\n", encoding="utf-8")
    for _ in range(4):
        cmd_maintain(_args(cfg, keep=2, log_mb=100))
    assert len(list((data / "backups").glob("db-*.sqlite"))) <= 2


def test_alerts_are_aggregated_and_pruned(tmp_path):
    from pvdiag.storage import Store as _Store
    from pvdiag.web.app import alert_groups

    data = tmp_path / "data"
    data.mkdir()
    store = _Store(data / "pvdiag.sqlite", data / "samples")
    # 同一类告警每天一条（只有数字不同）→ 应折叠成一条 ×3
    for day, lag in (("2026-11-24", 1), ("2026-11-25", 2), ("2026-11-26", 3)):
        store.alert(day, "warn", "monitor", f"数据时延 {lag} 天：检查拉数任务")
    store.alert("2026-11-26", "error", "ingest", "拉取失败：HTTP 403")
    groups = alert_groups(store, limit=8)
    assert len(groups) == 2
    delays = groups[groups["source"] == "monitor"].iloc[0]
    assert {"count", "oldest", "message"} <= set(groups.columns)
    assert int(delays["count"]) == 3 and str(delays["oldest"]) == "2026-11-24"
    assert groups.iloc[0]["level"] == "error"          # error 排前面

    # 保留策略：已处理超期删除、长期未处理归档
    store.execute("INSERT INTO alerts (run_date,level,source,message,created_at,resolved) "
                  "VALUES ('2026-01-01','warn','x','老已处理','2026-01-01T00:00:00',1)")
    result = store.prune_alerts(resolved_days=90, stale_days=1)     # 1 天前的未处理告警视为"长期"
    assert result["deleted"] >= 1 and result["archived"] >= 2
    store.close()


def test_slo_check_names_worst_station(tmp_path):
    """一个站掉一半、其它站 100%：总体 94.9% 看似正常，必须点名最差站。"""
    from pvdiag.config import Settings
    from pvdiag.health import _slo_check
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    s.interval_monitoring = True
    store = Store(s.db_path, s.samples_dir)
    # C 站一个通道满、一个通道只有一半 → 相对在线窗口应该被判为掉数
    for sid, sid2, recv in (("A", "A-pv1", 96), ("B", "B-pv1", 96), ("C", "C-pv1", 96), ("C", "C-pv2", 46)):
        store.execute("INSERT INTO interval_quality_daily (station_id, day, string_id, received, expected, valid) "
                      "VALUES (?,?,?,?,?,?)", (sid, "2026-11-27", sid2, recv, 96, recv))
    for sid in ("A", "B", "C"):
        store.execute("INSERT INTO interval_assessments (station_id, day, through, finished_at) "
                      "VALUES (?,?,?,?)", (sid, "2026-11-27", "2026-11-28T00:05:00", "2026-11-28T00:05:00"))
    status, detail = _slo_check(s, store)
    assert status in ("warn", "fail")
    assert "C" in detail and "最差" in detail


def test_slo_check_tolerates_night_offline_loggers(tmp_path):
    """记录仪夜间不上报（全天只报 48 个点）不该被当成丢数：按在线窗口算到位率。"""
    from pvdiag.config import Settings
    from pvdiag.health import _slo_check
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    s.interval_monitoring = True
    store = Store(s.db_path, s.samples_dir)
    for string_id, recv in (("A-pv1", 48), ("A-pv2", 47), ("A-pv3", 48)):
        store.execute("INSERT INTO interval_quality_daily (station_id, day, string_id, received, expected, valid) "
                      "VALUES ('A','2026-11-27',?,?,96,?)", (string_id, recv, recv))
    store.execute("INSERT INTO interval_assessments (station_id, day, through, finished_at) VALUES "
                  "('A','2026-11-27','2026-11-28T00:05:00','2026-11-28T00:05:00')")
    status, detail = _slo_check(s, store)
    assert status == "ok", detail
    assert "在线窗口" in detail
    store.close()
    store.close()


def test_prune_audit_keeps_recent(tmp_path):
    """审计保留：超过 180 天的删除，近期保留。"""
    data = tmp_path / "data"
    data.mkdir()
    store = Store(data / "pvdiag.sqlite", data / "samples")
    store.audit("张三", "review.confirm", "p1")
    store.execute("INSERT INTO audit_log(at,actor,action,target,detail,ip) VALUES "
                  "('2025-01-01T10:00:00+08:00','old','x','','','')")
    assert store.prune_audit(keep_days=180) == 1
    rows = store.recent_audit(limit=10)
    assert len(rows) == 1 and rows.iloc[0]["actor"] == "张三"
    store.close()


def test_demo_sync_check_reports_freshness(tmp_path):
    """公网快照新鲜度：没有日志要提醒；刚同步过（<3 小时）判正常。"""
    import os
    from pvdiag.config import Settings
    from pvdiag.health import _demo_sync_check
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    status, detail = _demo_sync_check(s)
    assert status == "warn" and "还没有" in detail
    (s.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    log = s.data_dir / "logs" / "demo.log"
    log.write_text("ok\n", encoding="utf-8")
    status, detail = _demo_sync_check(s)
    # 只有"尝试日志"、没有成功标记 → 提醒（可能推送失败）
    assert status == "warn" and "最近同步尝试" in detail


def test_demo_sync_check_prefers_success_marker(tmp_path):
    """有"最后成功推送"标记时以它为准（能区分"跑过但失败"）；没有标记时退回日志并给提醒。"""
    import json
    from pvdiag.config import Settings
    from pvdiag.health import _demo_sync_check
    from pvdiag.clock import now as _now
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    (s.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    (s.data_dir / "logs" / "demo.log").write_text("x", encoding="utf-8")
    status, detail = _demo_sync_check(s)
    assert status == "warn" and "成功记录缺失" in detail
    (s.data_dir / "logs" / "demo.last_ok").write_text(json.dumps(
        {"at": _now().isoformat(), "commit": "abc1234", "pages": 20}), encoding="utf-8")
    status, detail = _demo_sync_check(s)
    assert status == "ok" and "abc1234" in detail and "20 页" in detail


def test_demo_sync_error_is_surfaced(tmp_path):
    """同步失败标记比成功标记新时，doctor 要报"最近一次同步失败"。"""
    import json
    from pvdiag.config import Settings
    from pvdiag.health import _demo_sync_check
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    logs = s.data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "demo.last_ok").write_text(json.dumps({"at": "2026-11-28T10:00:00+08:00", "commit": "a", "pages": 20}),
                                       encoding="utf-8")
    (logs / "demo.last_error").write_text(json.dumps({"at": "2026-11-28T11:00:00+08:00", "code": 128}),
                                          encoding="utf-8")
    status, detail = _demo_sync_check(s)
    assert status == "warn" and "最近一次同步失败" in detail and "128" in detail


def test_launchd_check_reports_missing_agents():
    """定时任务检查：全部加载 → ok；缺一个 → 点名提醒（用注入 runner 避免依赖本机 launchd）。"""
    from pvdiag.health import _launchd_check
    labels = ("a", "b", "c")
    status, detail = _launchd_check(labels, runner=lambda x: True)
    assert status == "ok" and "3 个任务" in detail
    status, detail = _launchd_check(labels, runner=lambda x: x != "c")
    assert status == "warn" and "未加载：c" in detail


def test_web_code_check_detects_stale_process(tmp_path):
    """控制台进程比 web 源码旧时要提醒重启（这次页面没更新的根因就是忘了重启）。"""
    from datetime import datetime, timedelta
    from pvdiag.config import Settings
    from pvdiag.health import _web_code_check
    root = tmp_path
    (root / "pvdiag" / "web").mkdir(parents=True)
    f = root / "pvdiag" / "web" / "app.py"
    f.write_text("x", encoding="utf-8")
    s = Settings(data_dir=root / "data")
    s.ensure_dirs()
    stale = (datetime.now() - timedelta(days=1)).strftime("%a %b %d %H:%M:%S %Y")
    status, detail = _web_code_check(s, process_start=stale)
    assert status == "warn" and "重启" in detail
    fresh = (datetime.now() + timedelta(minutes=1)).strftime("%a %b %d %H:%M:%S %Y")
    status, detail = _web_code_check(s, process_start=fresh)
    assert status == "ok"


def test_maintain_folds_stale_ingest_alerts(tmp_path):
    """采集失败告警在数据恢复后不该常驻看板：维护时折叠掉隔天以前的 ingest 告警。"""
    from datetime import date, timedelta
    from pvdiag.config import Settings
    from pvdiag.maintenance import run_maintain
    from pvdiag.storage import Store
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    st = Store(s.db_path, s.samples_dir)
    old = (date.today() - timedelta(days=3)).isoformat()
    st.alert(old, "warn", "ingest", "SG-1 数据时延 3 天")
    st.alert(date.today().isoformat(), "warn", "ingest", "SG-1 今天的失败")
    st.close()
    res = run_maintain(s, keep=1)
    assert res["alerts"]["ingest_folded"] == 1
    st = Store(s.db_path, s.samples_dir)
    left = st.query("SELECT COUNT(*) n FROM alerts WHERE resolved=0")
    assert int(left.iloc[0]["n"]) == 1
    st.close()
