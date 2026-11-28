"""趋势看板与处置效率看板：能不能一眼看出"在变好还是变坏""卡在哪一步"。"""
from datetime import date, timedelta

from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.storage import Store
from pvdiag.web.app import create_app


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站一','csv'),('S2','站二','csv')")
    today = date.today()
    for k in range(10):
        day = (today - timedelta(days=k)).isoformat()
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"p{k}", "S1-INV01-pv1", "I1", "S1" if k % 2 else "S2", day, day, "string", "B", "遮挡",
                       -0.06, 3, "reviewing"))
        store.execute("INSERT INTO loss_ledger (string_id,date,suspect_id,lost_kwh,lost_yuan,quantified) "
                      "VALUES ('S1-INV01-pv1',?,?,5,30,1)", (day, f"p{k}"))
    # 一张已闭环工单（派发 2 天后完工）+ 一张卡住的草稿
    created = (today - timedelta(days=20)).isoformat() + "T10:00:00"
    sent = (today - timedelta(days=19)).isoformat() + "T10:00:00"
    closed = (today - timedelta(days=17)).isoformat() + "T10:00:00"
    store.execute("INSERT INTO workorders (wo_id,station_id,cause,status,priority,loss_kwh_per_day,created_at,sent_at,closed_at) "
                  "VALUES ('W1','S1','遮挡','done',10,2.0,?,?,?)", (created, sent, closed))
    store.execute("INSERT INTO workorders (wo_id,station_id,cause,status,priority,loss_kwh_per_day,created_at) "
                  "VALUES ('W2','S2','断线','draft',5,1.0,?)", (created,))
    store.close()
    return s


def test_trends_page_renders_kpis_and_charts(tmp_path):
    client = TestClient(create_app(_env(tmp_path)))
    html = client.get("/trends").text
    assert "趋势看板" in html and "新增案例" in html
    assert html.count("<svg") >= 3
    assert "每天新增案例 vs 关闭" in html
    assert client.get("/trends?days=7").status_code == 200
    assert client.get("/trends?days=9999").status_code == 200       # 越界夹取


def test_workload_page_reports_latency_and_stale(tmp_path):
    client = TestClient(create_app(_env(tmp_path)))
    html = client.get("/workload").text
    assert "处置效率" in html and "派发时延" in html and "修复周期" in html
    assert "W2" in html                                             # 卡住的草稿进"最慢"表
    assert html.count("<svg") >= 1


def test_workload_reports_sla_breaches(tmp_path):
    """SLA 超时是只读统计：草稿超 1 天、派发超 3 天、完工待复查超 2 天都要点名。"""
    s = _env(tmp_path)
    client = TestClient(create_app(s))
    store = Store(s.db_path, s.samples_dir)
    old = (date.today() - timedelta(days=9)).isoformat() + "T09:00:00"
    store.execute("INSERT INTO workorders (wo_id,station_id,cause,status,priority,created_at) "
                  "VALUES ('W-SLA','S1','积灰','draft',5,?)", (old,))
    store.close()
    html = client.get("/workload").text
    assert "SLA 超时" in html and "草稿未派发" in html and "超时张数" in html


def test_monthly_board_filters_and_kpis(tmp_path):
    """月度看板：本月新增/关闭/损失/挽回，按站与月份筛选都要能用。"""
    from datetime import date as _d
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    this_month = _d.today().strftime("%Y-%m")
    mid = _d.today().replace(day=1).isoformat()
    store.execute("INSERT INTO workorders (wo_id,station_id,cause,status,priority,loss_yuan_total,created_at,sent_at,closed_at) "
                  "VALUES ('W-V','S1','遮挡','verified',10,120.0,?,?,?)", (mid, mid, mid))
    store.close()
    client = TestClient(create_app(s))
    html = client.get(f"/monthly?month={this_month}").text
    assert "月度看板" in html and "本月新增案例" in html
    assert "各站本月新增案例" in html
    # 筛选：单站只显示该站行
    one = client.get(f"/monthly?month={this_month}&station=S2").text
    assert one.count("<tr><td>站一</td>") == 0 and "站二" in one
    # 没有数据的月份不 500
    assert client.get("/monthly?month=2020-01").status_code == 200


def test_stations_matrix_compares_stations(tmp_path):
    """站点矩阵：每站一行，数据新鲜度、在办、损失、卡单都要有。"""
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO station_daily (station_id,date,noon_power,peak_ref,noon_cv,weather_tag) "
                  "VALUES ('S1',?,10,10,0.1,'clear')", ((date.today() - timedelta(days=9)).isoformat(),))
    store.close()
    client = TestClient(create_app(s))
    html = client.get("/stations").text
    assert "站点矩阵" in html and "在管电站" in html
    assert html.count("<tr>") >= 3              # 表头 + 两站
    assert "站一" in html and "站二" in html
    assert "9 天前" in html


def test_station_bars_are_clickable(tmp_path):
    """横条图可下钻：点趋势看板的站名进单站，点月度看板的站进该站当月。"""
    s = _env(tmp_path)
    client = TestClient(create_app(s))
    trends = client.get("/trends").text
    monthly = client.get("/monthly").text
    for html in (trends, monthly):
        assert "<a href=" in html and "svg" in html
    assert "/station/" in trends
    assert "month=" in monthly and "station=" in monthly


def test_ops_board_shows_jobs_alerts_audit(tmp_path):
    """运维看板：失败作业、未处理告警、最近操作都要出现在同一屏。"""
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    store.alert("2026-11-27", "error", "ingest", "拉取失败：HTTP 503")
    store.audit("张三", "review.confirm", "p1", "原因=遮挡")
    store.enqueue_job("nope")                      # 未知类型 → 跑一次会判失败
    store.close()
    from pvdiag import jobs
    from pvdiag.config import Settings as _S
    store = Store(s.db_path, s.samples_dir)
    jobs.run_jobs(_S(data_dir=tmp_path / "data"), store, limit=5)
    store.close()

    html = TestClient(create_app(s)).get("/ops").text
    assert "运维看板" in html
    assert "拉取失败：HTTP 503" in html
    assert "张三" in html and "review.confirm" in html
    assert "failed" in html


def test_daily_markdown_includes_weekly_ops_summary():
    """日报正文要有"本周运维摘要"：复核量、驳回率、开关变更、失败作业。"""
    from pvdiag.orchestrator import render_markdown
    md = render_markdown({"date": "2026-11-28", "agents": {}, "suspects": [], "loss": {}, "workorders": None,
                          "board": {"ops_week": {"reviews": 40, "confirms": 26, "rejects": 14, "reject_rate": 0.35,
                                                 "audits": 57, "switch_changes": 2, "failed_jobs": 1}}})
    assert "本周运维摘要" in md
    assert "复核 40 条" in md and "驳回率 35%" in md
    assert "静默开关变更 2 次" in md
    assert "失败作业 1 个" in md


def test_workload_shows_recent_escalations(tmp_path):
    """处置效率页要能看到"真的催过"：近 30 天自动升级张数与明细。"""
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    store.audit("system", "workorder.escalate", "WO-P-1", "草稿未派发 超 2 天，优先级 10.0→13.0")
    store.close()
    html = TestClient(create_app(s)).get("/workload").text
    assert "已自动升级" in html and "最近自动升级" in html
    assert "WO-P-1" in html and "13.0" in html


def test_ops_board_shows_doctor_and_recent_runs(tmp_path):
    """运维看板要一眼看出"系统在不在干活"：自检计数 + 最近几次巡检。"""
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO health_checks (run_date,name,status,detail,created_at) VALUES "
                  "('2026-11-27','a','ok','x','t'),('2026-11-27','b','warn','x','t'),('2026-11-27','c','fail','x','t')")
    store.execute("INSERT INTO pipeline_runs (run_date,agent,status,started_at) VALUES "
                  "('2026-11-27','ingest','ok','t'),('2026-11-27','detect','fail','t')")
    store.close()
    html = TestClient(create_app(s)).get("/ops").text
    assert "自检 正常/提醒/失败" in html and "1/1/1" in html
    assert "最近巡检" in html and "有失败" in html


def test_ops_job_run_button_executes_queue(tmp_path, monkeypatch):
    """运维页一键处理作业：管理员能点，执行到期作业并留审计；只读账号不能写。"""
    from pvdiag import jobs as joblib
    s = _env(tmp_path)
    store = Store(s.db_path, s.samples_dir)
    store.enqueue_job("noop")
    store.close()
    called = {}

    def fake(settings, payload):
        called["ok"] = True
        return "done"

    monkeypatch.setitem(joblib.HANDLERS, "noop", fake)
    c = TestClient(create_app(s))
    assert "立即处理作业" in c.get("/ops").text
    r = c.post("/jobs/run", headers={"Origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/ops"
    assert called.get("ok") is True
    store = Store(s.db_path, s.samples_dir)
    assert store.job_counts().get("done") == 1
    assert any(a["action"] == "jobs.run" for a in store.recent_audit(limit=5).to_dict("records"))
    store.close()


def test_ops_shows_public_snapshot_status(tmp_path):
    """运维页要能看到公网快照的新鲜度（和 doctor 同一份成功标记）。"""
    import json
    from datetime import datetime
    s = _env(tmp_path)
    logs = s.data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "demo.last_ok").write_text(json.dumps({
        "at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "commit": "abc1234", "pages": 20}), encoding="utf-8")
    html = TestClient(create_app(s)).get("/ops").text
    assert "公网快照" in html and "commit abc1234" in html


def test_ops_public_snapshot_panel_and_error(tmp_path):
    """运维页有公网快照详情；同步失败时红色显示错误标记。"""
    import json
    from datetime import datetime
    s = _env(tmp_path)
    logs = s.data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone().replace(microsecond=0)
    (logs / "demo.last_ok").write_text(json.dumps({"at": now.isoformat(), "commit": "abc1234", "pages": 23}),
                                       encoding="utf-8")
    html = TestClient(create_app(s)).get("/ops").text
    assert "wulei0716.github.io/pvdiag" in html and "abc1234" in html and "23 页" in html

    (logs / "demo.last_error").write_text(json.dumps({"at": now.isoformat(), "code": 128}), encoding="utf-8")
    err_html = TestClient(create_app(s)).get("/ops").text
    assert "上次同步失败" in err_html and "128" in err_html
