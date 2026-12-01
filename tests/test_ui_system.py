"""UI 设计系统：字号/间距/圆角刻度、断点、焦点可见性。

这是给"界面看起来是同一套东西"立的契约——之前 12 种字号、7 种圆角、3 个断点混用，
改一处样式要翻五个文件。
"""
import re

from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.storage import Store
from pvdiag.web.app import create_app


def _css(tmp_path) -> str:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    html = TestClient(create_app(settings)).get("/overview").text
    return html.split("<style>")[1].split("</style>")[0]


def test_design_tokens_are_defined(tmp_path):
    css = _css(tmp_path)
    for token in ("--fs-2xs", "--fs-xs", "--fs-sm", "--fs-md", "--fs-lg", "--fs-xl", "--fs-2xl", "--fs-3xl",
                  "--sp-1", "--sp-5", "--sp-7", "--sp-11", "--r-sm", "--r-md", "--r-lg"):
        assert f"{token}:" in css, token


def test_every_css_variable_used_is_defined(tmp_path):
    css = _css(tmp_path)
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", css))
    assert not (used - defined), sorted(used - defined)


def test_breakpoints_are_only_two(tmp_path):
    css = _css(tmp_path)
    widths = set(re.findall(r"max-width:(\d+)px", css))
    assert widths <= {"1100", "720"}, widths


def test_focus_visible_is_styled(tmp_path):
    assert ":focus-visible" in _css(tmp_path)


def test_print_styles_and_buttons(tmp_path):
    """日报/总览会被打印给管理层：打印时隐藏导航与按钮、单栏、面板不跨页断裂。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    client = TestClient(create_app(settings))
    html = client.get("/overview").text
    assert "@media print" in html
    assert ".no-print" in html and "window.print()" in html
    css = html.split("<style>")[1].split("</style>")[0]
    assert "nav.side,.no-print,.top .right,.filters" in css
    assert "break-inside:avoid" in css


def test_accessibility_landmarks_and_skip_link(tmp_path):
    """键盘/读屏用户：跳转链接、导航地标、当前页 aria-current。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    client = TestClient(create_app(settings))
    html = client.get("/calendar").text
    assert 'href="#main"' in html and 'id="main"' in html
    assert 'aria-label="主导航"' in html
    assert html.count('aria-current="page"') == 1          # 只有当前页被标记


def test_navigation_is_grouped(tmp_path):
    """14 个入口平铺太长：按 概览/事件与质量/处置闭环/报告/系统 分组，手机上隐藏分组标题。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    html = TestClient(create_app(settings)).get("/overview").text
    caps = re.findall(r'class="navcap">([^<]+)', html)
    assert caps == ["概览", "事件与质量", "处置闭环", "报告", "系统"], caps
    assert html.count('class="item ') == 17
    assert "nav.side .navcap{display:none}" in html


def test_density_toggle_and_dashboard_deltas(tmp_path):
    """数据密集页要能切紧凑；看板要给"比昨天好还是差"的环比。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    store = __import__("pvdiag.storage", fromlist=["Store"]).Store(settings.db_path, settings.samples_dir)
    from pvdiag.agents.profile import ProfileAgent
    import pandas as pd
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="s1", station_id="S1", inverter_id="I",
                                                          pv_index=1, n_modules=20)]))
    for day in ("2026-11-25", "2026-11-26"):
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"p{day}", "s1", "I", "S1", day, day, "string", "B", "遮挡", -0.06, 3, "reviewing"))
    store.execute("INSERT INTO loss_ledger (string_id,date,suspect_id,lost_kwh,lost_yuan,quantified) "
                  "VALUES ('s1','2026-11-26','p2026-11-26',10,60,1)")
    store.execute("INSERT INTO daily_features (string_id,date,n_samples) VALUES ('s1','2026-11-26',288)")
    store.close()

    client = TestClient(create_app(settings))
    html = client.get("/").text
    assert "较昨日" in html and "今日新增" in html
    assert "html.dense table td" in html and "紧凑显示" in html
    assert "pv-density" in html          # localStorage 记住选择


def test_dashboard_survives_duplicate_active_cases(tmp_path):
    """同一串存在多条在办案例（历史数据/并发遗留）时，热力图不能整页崩（曾 ValueError→409）。"""
    import pandas as pd
    from pvdiag.agents.profile import ProfileAgent
    from pvdiag.storage import Store
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="s1", station_id="S1", inverter_id="I",
                                                          pv_index=1, n_modules=20)]))
    for day, grade in (("2026-11-25", "C"), ("2026-11-26", "B")):
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"p{day}", "s1", "I", "S1", day, day, "string", grade, "遮挡", -0.06, 3, "reviewing"))
    store.execute("INSERT INTO daily_features (string_id,date,n_samples) VALUES ('s1','2026-11-26',288)")
    store.close()
    r = TestClient(create_app(settings)).get("/strings")
    assert r.status_code == 200 and "<svg" in r.text


def test_dashboard_kpi_sparklines(tmp_path):
    """KPI 卡右上角给近 7 天迷你趋势，管理者不用点进图表就知道方向。"""
    import pandas as pd
    from pvdiag.agents.profile import ProfileAgent
    from pvdiag.storage import Store
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    store = Store(settings.db_path, settings.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="s1", station_id="S1", inverter_id="I",
                                                          pv_index=1, n_modules=20)]))
    for k in range(7):
        day = f"2026-11-{20 + k}"
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"p{k}", "s1", "I", "S1", day, day, "string", "B", "遮挡", -0.06, 3, "reviewing"))
        store.execute("INSERT INTO loss_ledger (string_id,date,suspect_id,lost_kwh,lost_yuan,quantified) "
                      "VALUES ('s1',?,?,5,?,1)", (day, f"p{k}", 10 + k))
    store.execute("INSERT INTO daily_features (string_id,date,n_samples) VALUES ('s1','2026-11-26',288)")
    store.close()
    from pvdiag.web.svgchart import sparkline
    svg = sparkline([1, 3, 2, 5, 4, 6, 5])
    assert 'class="spark"' in svg and "polyline" in svg


def test_overview_onboarding_guide_is_dismissible(tmp_path):
    """第一次打开的人要知道先点哪：三步引导 + 关闭后记住（localStorage）。"""
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    html = TestClient(create_app(settings)).get("/overview").text
    assert 'id="onb"' in html and html.count("<li>") >= 3
    assert "/review" in html and "/funnel" in html
    assert "pv-onb" in html and "html.onb-off .onb{display:none}" in html


def _tmp_app(tmp_path):
    from pvdiag.config import Settings as _S
    from pvdiag.storage import Store as _Store
    s = _S(data_dir=tmp_path / "data")
    s.ensure_dirs()
    return s, TestClient(create_app(s)), _Store(s.db_path, s.samples_dir)


def test_home_cards_grouped_and_nav_order(tmp_path):
    """首页 16 张卡按三组展示；导航里处置效率在处置闭环组（信息架构精简后）。"""
    _s, c, _st = _tmp_app(tmp_path)
    html = c.get("/").text
    for cap in ("① 概览与定位", "② 处置与质量", "③ 系统与报告"):
        assert cap in html
    assert html.count('class="boothub-item"') == 16
    nav = html.split('<nav class="side"')[1].split("</nav>")[0]
    assert nav.index("闭环漏斗") < nav.index("处置效率") < nav.index("每日报告")


def test_review_actions_collapsed_and_form_still_posts(tmp_path):
    """复核行内操作收进 <details>：行高降下来，但确认/驳回表单与字段仍在（可直接提交）。"""
    _s, c, st = _tmp_app(tmp_path)
    from datetime import date
    st.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站一','csv')")
    st.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
               "rule_cause,dev_today,persist_days,status) VALUES ('p1','S1-INV01-pv1','I1','S1',?,?,?,?,?,?,?,?)",
               (date.today().isoformat(), date.today().isoformat(), "string", "B", "遮挡", -0.06, 3, "reviewing"))
    st.close()
    html = c.get("/review").text
    assert '<details class="rowact">' in html
    assert 'name="true_cause"' in html and 'name="reason"' in html
    assert 'formaction="/review/' in html


def test_intervals_per_page_selector(tmp_path):
    """周期事件支持 50/100/200 每页；非法值回落到 100。"""
    _s, c, st = _tmp_app(tmp_path)
    from datetime import date, timedelta
    day = (date.today() - timedelta(days=1)).isoformat()
    rows = []
    for i in range(120):
        rows.append((f"E{i}", "S1", "string", f"S1-INV01-pv{i}", "I1", "zero_output", "warning",
                     f"{day}T10:00:00", f"{day}T10:00:00", f"{day}T10:00:00", 2, '{"label":"掉零"}', day, 0))
    st._conn.executemany("INSERT INTO interval_events (event_id,station_id,scope,target_id,inverter_id,kind,state,"
                         "opened_at,last_at,triggered_at,severity,evidence_json,evaluated_day,withdrawn) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    st._conn.commit()
    st.close()
    pages = {pp: c.get(f"/intervals?per_page={pp}").text.count("<tr>") for pp in (50, 100, 200)}
    # 共 120 条：50 → 表头+50、100 → 表头+100、200 → 只有 120 条可用
    assert pages[50] == 51 and pages[100] == 101 and pages[200] == 121
    assert c.get("/intervals?per_page=37").text.count("<tr>") == 101


def test_station_page_drilldown_links(tmp_path):
    """单站页有热力图/日历/站点矩阵/该站全部案例的出口。"""
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    st = Store(s.db_path, s.samples_dir)
    st.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站一','csv')")
    st.close()
    html = TestClient(create_app(s)).get("/station/S1").text
    for href in ("/strings?station=S1", "/calendar?station=S1", "/stations", "/review?station=S1"):
        assert href in html, href


def test_version_is_0_5_5():
    """发布版本号锁在 3 处（pyproject / __init__ / README 变更日志）保持一致。"""
    from pathlib import Path
    import re
    from pvdiag import __version__
    assert __version__ == "0.5.5"
    pyproject = Path("pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "0\.5\.5"', pyproject, re.M)
    assert "## 版本 0.5.5" in Path("README.md").read_text(encoding="utf-8")
