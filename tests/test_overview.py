"""运行总览页：管理者看趋势与钱，技术员看管道健康。

这页是唯一把"损失趋势 / 原因分布 / 数据新鲜度 / 智能体状态"放在一起的地方，
坏掉时很容易没人发现（它不是入口页），所以单独钉一个冒烟测试。
"""
import pandas as pd
from fastapi.testclient import TestClient

from pvdiag.agents.profile import ProfileAgent
from pvdiag.config import Settings
from pvdiag.storage import Store
from pvdiag.web.app import create_app


def _seed(settings: Settings):
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="测试站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="S1-INV01")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="S1-INV01-pv1", station_id="S1",
                                                          inverter_id="S1-INV01", pv_index=1, n_modules=20)]))
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('a','S1-INV01-pv1','S1-INV01','S1','2026-11-26',"
                  "'2026-11-24','string','B','遮挡',-0.08,3,'open')")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('b','S1-INV01-pv1','S1-INV01','S1','2026-11-25',"
                  "'2026-11-25','string','A','断线/未接',-1.0,2,'open')")
    for d, yuan in (("2026-11-25", 12.5), ("2026-11-26", 20.0)):
        store.execute("INSERT INTO loss_ledger (string_id,date,suspect_id,lost_kwh,lost_yuan,quantified) "
                      "VALUES ('S1-INV01-pv1',?,?,10,?,1)", (d, "a", yuan))
    store.execute("INSERT INTO daily_features (string_id,date,n_samples) VALUES ('S1-INV01-pv1','2026-11-26',288)")
    store.close()


def test_overview_renders_kpis_and_charts(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    client = TestClient(create_app(settings))
    r = client.get("/overview")
    assert r.status_code == 200
    for text in ("运行总览", "待修复损失", "已挽回损失", "在办案例", "原因分布",
                 "数据与管道健康", "更多分析"):
        assert text in r.text, text
    assert r.text.count("<svg") >= 2          # 最贵案例 + 原因分布
    # 去重后的总览不再重复趋势/站点/确认率面板
    for gone in ("近 30 天：每天新增异常案例", "近 8 周：复核确认率", "各电站：还没修回来的损失",
                 "这套系统怎么工作"):
        assert gone not in r.text
    assert "{{" not in r.text                  # 模板变量没渲染残留


def test_calendar_and_funnel_pages_render(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    client = TestClient(create_app(settings))

    cal = client.get("/calendar")
    assert cal.status_code == 200 and "月度日历" in cal.text
    assert cal.text.count("<svg") == 2                    # 损失 + 案例 两张日历
    assert "本月合计" in cal.text

    fun = client.get("/funnel")
    assert fun.status_code == 200 and "闭环漏斗" in fun.text
    assert fun.text.count("<svg") >= 1 and "发现" in fun.text and "复查归零" in fun.text
    assert "卡住的在办" in fun.text


def test_timeline_page_renders_events(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    store.execute("INSERT INTO interval_events (event_id,station_id,scope,target_id,inverter_id,kind,state,opened_at,"
                  "last_at,triggered_at,severity,evidence_json,evaluated_day) VALUES "
                  "('e1','S1','string','S1-INV01-pv1','S1-INV01','zero_output','alarm','2026-11-26T09:45:00',"
                  "'2026-11-26T11:00:00','2026-11-26T10:00:00',1,'{}','2026-11-26')")
    store.close()
    client = TestClient(create_app(settings))
    r = client.get("/timeline")
    assert r.status_code == 200 and "事件时间轴" in r.text
    assert r.text.count("<svg") == 1 and "S1-INV01-pv1" in r.text


def test_mobile_viewport_and_responsive_rules(tmp_path):
    """手机端：表格要能横向滚动、KPI 两列、导航横排——管理者多半在手机上看。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    html = TestClient(create_app(settings)).get("/overview").text
    assert "width=device-width" in html
    assert "@media (max-width:720px)" in html
    assert "overflow-x:auto" in html
    assert 'name="theme-color"' in html


def test_suspect_page_shows_rule_vs_model_disagreement(tmp_path):
    """复核员必须一眼看出"规则说 A、模型说 B"，以及冷启动意味着什么。"""
    from pvdiag.config import Settings as _S
    from pvdiag.storage import Store as _Store
    settings = _S(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    store = _Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="s1", station_id="S1", inverter_id="I", pv_index=1)]))
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,low_confidence,status) VALUES ('sp','s1','I','S1','2026-11-26',"
                  "'2026-11-20','string','B','遮挡',-0.08,3,1,'reviewing')")
    store.execute("INSERT INTO verdicts (suspect_id,cause,confidence,action,explanation,proba_json,created_at) "
                  "VALUES ('sp','组件衰减/积灰',0.72,'review','解释','{\"遮挡\": 0.28, \"组件衰减/积灰\": 0.72}','2026-11-26T10:00:00')")
    store.execute("INSERT INTO baselines (string_id,date,cold_start,baseline_n,dev_today,weather_tag) "
                  "VALUES ('s1','2026-11-26',1,3,-0.08,'clear')")
    store.close()
    client = TestClient(create_app(settings))
    html = client.get("/suspect/sp").text
    assert "判定链路" in html and "与规则不一致" in html and "冷启动" in html
    assert "组件衰减/积灰" in html and "72%" in html


def test_autonomy_page_shows_confidence_calibration(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    for i, (conf, decision) in enumerate([(0.86, "confirm"), (0.88, "reject"), (0.90, "reject")]):
        store.execute("INSERT INTO verdicts (suspect_id,cause,confidence,action,explanation,proba_json,created_at) "
                      "VALUES (?,?,?,?,?,?,?)", (f"a{i}", "遮挡", conf, "review", "x", "{}", "2026-11-26T10:00:00"))
        store.execute("INSERT INTO reviews (suspect_id,reviewer,decision,true_cause,reviewed_at) VALUES (?,?,?,?,?)",
                      (f"a{i}", "t", decision, "遮挡", "2026-11-26T11:00:00"))
    store.close()
    html = TestClient(create_app(settings)).get("/autonomy").text
    assert "模型置信校准" in html and "过度自信" in html


def test_health_page_shows_trend_and_failing_checks(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    for day in ("2026-11-25", "2026-11-26"):
        store.execute("INSERT INTO health_checks (run_date,name,status,detail,created_at) VALUES (?,?,?,?,?)",
                      (day, "sqlite 完整性", "ok", "PRAGMA ok", day))
        store.execute("INSERT INTO health_checks (run_date,name,status,detail,created_at) VALUES (?,?,?,?,?)",
                      (day, "数据新鲜度 S1", "fail", "最后数据 2026-11-20（时延 6 天）", day))
    store.close()
    html = TestClient(create_app(settings)).get("/health").text
    assert "系统自检" in html and "近 30 天检查结果走势" in html
    assert "数据新鲜度 S1" in html and "连续无失败天数" in html
    assert html.count("<svg") >= 1


def test_station_page_renders_kpis_and_inverters(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    client = TestClient(create_app(settings))
    r = client.get("/station/S1")
    assert r.status_code == 200
    for text in ("待修复损失", "在办案例", "逆变器", "最近的案例"):
        assert text in r.text, text
    assert r.text.count("<svg") >= 2          # 损失趋势 + 原因分布
    assert client.get("/station/NOPE").status_code == 404
    assert 'href="/station/S1"' in client.get("/overview").text


def test_review_and_workorders_are_paginated(tmp_path):
    """51 条待复核一屏刷完找不着北：分页 + 页码信息。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    for i in range(58):
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"p{i}", "S1-INV01-pv1", "S1-INV01", "S1", "2026-11-26", "2026-11-20", "string", "B", "遮挡",
                       -0.06, 3, "reviewing"))
    for i in range(23):
        store.execute("INSERT INTO workorders (wo_id,station_id,roof_area,cause,status,priority,created_at) "
                      "VALUES (?,?,?,?,?,?,?)",
                      (f"W{i}", "S1", "A区", "遮挡", "draft", 1.0, "2026-11-26T10:00:00"))
    store.close()
    client = TestClient(create_app(settings))

    first = client.get("/review")
    assert first.status_code == 200 and "第 1 / 2 页" in first.text and "共 60 条" in first.text
    second = client.get("/review?page=2")
    assert "第 2 / 2 页" in second.text
    assert client.get("/review?page=99").status_code == 200          # 越界自动夹到最后页

    wow = client.get("/workorders?per_page=10")
    assert "第 1 / 3 页" in wow.text and "下一页" in wow.text


def test_timeline_has_mobile_vertical_view(tmp_path):
    """手机端：横向 24h 时间轴太挤，改成竖列表 + 条内长度表示时长。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    store.execute("INSERT INTO interval_events (event_id,station_id,scope,target_id,inverter_id,kind,state,opened_at,"
                  "last_at,triggered_at,severity,evidence_json,evaluated_day) VALUES "
                  "('e1','S1','string','S1-INV01-pv1','S1-INV01','zero_output','alarm','2026-11-26T09:45:00',"
                  "'2026-11-26T11:00:00','2026-11-26T10:00:00',1,'{}','2026-11-26')")
    store.close()
    html = TestClient(create_app(settings)).get("/timeline").text
    assert "vtl-row" in html and "09:45–11:00" in html and "75 分" in html
    assert "@media (max-width:720px){.vtl{display:block}" in html
    assert ".wide-timeline{display:none}" in html


def test_station_page_pr_trend_when_irradiance_available(tmp_path):
    """有装机容量与面辐照时画 PR 趋势；没有时明确说"无法计算"，不硬画。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    store.execute("UPDATE stations SET capacity_kwp=100 WHERE station_id='S1'")
    for d, irr, kwh in (("2026-11-25", 3.0, 240.0), ("2026-11-26", 3.5, 280.0)):
        store.execute("INSERT OR REPLACE INTO station_daily (station_id,date,noon_power,peak_ref,noon_cv,weather_tag,"
                      "irradiance_kwh_m2,irradiance_source) VALUES ('S1',?,10,10,0.1,'clear',?,'measured')", (d, irr))
        store.execute("INSERT OR REPLACE INTO baseline_tmp_dummy (x) SELECT 1 WHERE 0") if False else None
        store.execute("INSERT OR REPLACE INTO daily_features (string_id,date,n_samples,day_energy_kwh) "
                      "VALUES ('S1-INV01-pv1',?,288,?)", (d, kwh))
    store.close()
    html = TestClient(create_app(settings)).get("/station/S1").text
    assert "站级性能比 PR" in html and "PR %" in html
    # 100kWp × 3.0 kWh/m² = 300 kWh 理想发电，实际 240 → PR 80%
    assert "80" in html


def test_report_diff_compares_key_metrics():
    """日报对比是纯函数：嫌疑数、损失、待复核、草稿工单四处变化。"""
    from pvdiag.web.app import report_diff
    cur = {"suspects": [{}, {}, {}], "workorders": [{"status": "draft"}, {"status": "verified"}],
           "loss": {"totals": {"lost_yuan": 180.0}}, "agents": {"review": {"metrics": {"pending_total": 6}}}}
    prev = {"suspects": [{}], "workorders": [{"status": "draft"}],
            "loss": {"totals": {"lost_yuan": 100.0}}, "agents": {"review": {"metrics": {"pending_total": 2}}}}
    diff = {row["label"]: row for row in report_diff(cur, prev)}
    assert diff["嫌疑总数"]["delta"] == 2
    assert diff["待修复损失（元）"]["delta"] == 80.0
    assert diff["待复核"]["delta"] == 4
    assert "草稿工单" not in diff                 # 草稿数没变就不显示
    assert report_diff(cur, {}) == []


def test_doctor_flags_duplicate_active_cases(tmp_path):
    """同一组串两条在办案例会让分级与损失重复计算：doctor 要判失败。"""
    from pvdiag.health import _consistency_check
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    _seed(settings)
    store = Store(settings.db_path, settings.samples_dir)
    for i in range(2):
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"dup{i}", "S1-INV01-pv1", "S1-INV01", "S1", "2026-11-26", "2026-11-20", "string", "B",
                       "遮挡", -0.06, 3, "reviewing"))
    status, detail = _consistency_check(store)
    assert status == "fail" and "组串" in detail
    store.close()


def test_heatmap_only_bad_mode(tmp_path):
    """手机端"只看异常"：正常串与空洞格子都不画，异常串才看得清。"""
    from pvdiag.web.svgchart import heatmap
    # 与 station_heatmap 的 only_bad 一致：正常串已被上游过滤掉，只剩异常串
    rows = [{"inverter_id": "I1", "name": "I1", "cells": {1: {"string_id": "s1", "dev": -0.06, "grade": None}}}]
    dense = heatmap(rows, 4)
    sparse = heatmap(rows, 4, sparse=True)
    assert dense.count("<rect") == 4           # 3 个空洞占位 + 1 个异常格子
    assert sparse.count("<rect") == 1          # 只看异常：空洞也不画

    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    html = TestClient(create_app(settings)).get("/strings").text
    assert "只看异常" in html and 'name="only"' in html
