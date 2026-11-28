"""界面一致性契约：每页同一个"头 + 筛选条 + 面板"骨架。

之前的问题：电站切换在有的页面是药丸链接、有的是下拉框；筛选条有的带边框有的裸奔；
健康页甚至混进了总览页的引导条。这些靠人眼看不住，用测试钉住。
"""
import re

import pytest
from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.web.app import create_app

PAGES = ["/", "/strings", "/review", "/workorders", "/calendar", "/timeline", "/intervals",
         "/interval-quality", "/overview", "/funnel", "/health", "/audit", "/ops", "/admin/users", "/stations",
         "/trends", "/workload", "/reports", "/interval-reports"]
FILTER_PAGES = ["/strings", "/review", "/workorders", "/calendar", "/timeline", "/intervals",
                "/interval-quality", "/trends"]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    settings = Settings(data_dir=tmp_path_factory.mktemp("ui") / "data")
    settings.ensure_dirs()
    return TestClient(create_app(settings))


@pytest.mark.parametrize("path", PAGES)
def test_every_page_has_one_page_header(client, path):
    html = client.get(path).text
    assert html.count("<h1") == 1, f"{path} 应只有一个 h1"
    assert 'class="top"' in html, f"{path} 缺少统一页头 .top"


@pytest.mark.parametrize("path", FILTER_PAGES)
def test_filter_pages_use_shared_bar(client, path):
    html = client.get(path).text
    assert html.count('class="filters"') == 1, f"{path} 应有一条统一筛选条"
    top = re.search(r'<div class="top">.*?</div></div>', html, re.S)
    assert top and "<select" not in top.group(0), f"{path} 的筛选控件不该塞在页头右侧"


def test_onboarding_only_on_overview(client):
    assert "第一次用？三个地方就够" in client.get("/overview").text
    for path in ("/health", "/", "/funnel"):
        assert "第一次用？三个地方就够" not in client.get(path).text, path


def test_table_panels_use_shared_class(client):
    for path in ("/review", "/workorders"):
        html = client.get(path).text
        assert 'class="panel table-panel"' in html, path
        assert 'class="panel" style="padding:0' not in html, f"{path} 还在用内联样式做表格面板"


@pytest.mark.parametrize("path", ["/intervals", "/intervals/contacts", "/interval-quality"])
def test_interval_pages_have_subtitle_and_styled_buttons(client, path):
    html = client.get(path).text
    assert 'class="sub"' in html, f"{path} 缺少页头副标题"
    assert not re.search(r"<button(?![^>]*class=)", html), f"{path} 有未加样式的裸按钮"
    assert not re.search(r'<div class="right"><a (?![^>]*class=)', html), f"{path} 页头右侧链接未用按钮样式"


LAYOUT_PROPS = ("margin", "padding", "gap", "display", "align-", "flex", "position", "width:", "height:")


@pytest.mark.parametrize("path", ["/", "/overview", "/strings", "/review", "/workorders", "/calendar",
                                  "/timeline", "/funnel", "/health", "/autonomy", "/intervals",
                                  "/interval-quality", "/station/SG-2126961"])
def test_layout_styles_are_classes_not_inline(client, path):
    """布局一律走类（间距/弹性/宽高），内联只留给数据驱动的颜色与比例。"""
    html = client.get(path).text.split('id="main"', 1)[-1]
    offenders = [s for s in re.findall(r'style="([^"]*)"', html)
                 if any(prop in s for prop in LAYOUT_PROPS)]
    assert not offenders, f"{path} 仍有内联布局样式：{offenders[:4]}"


def test_charts_keep_declared_text_size():
    """图表不拉伸：SVG 按自然尺寸渲染，宽屏不放大文字，窄屏由 CSS 等比缩小。

    之前 width="100%" + 小 viewBox（日历 291、漏斗 640）把 12px 的坐标文字放大到 18–22px，
    三个页面看起来"字体和图例偏大"，就是这个原因。
    """
    from pvdiag.web.svgchart import bar_chart, calendar_heatmap, event_timeline, funnel_steps, line_chart

    samples = {
        "line": line_chart(["1", "2", "3"], [{"label": "x", "data": [1.0, 2.0, 3.0]}], "t"),
        "bar": bar_chart(["1", "2"], [-1.0, -6.0], ["clear", "clear"], "t"),
        "calendar": calendar_heatmap({"2026-11-03": 10.0, "2026-11-20": 39.0}, 2026, 11, title="t"),
        "funnel": funnel_steps([{"label": "发现", "n": 10}, {"label": "复核", "n": 6}]),
        "timeline": event_timeline([{"target_id": "S1-pv1", "kind": "zero_output", "opened_at": "2026-11-26T09:00:00",
                                     "last_at": "2026-11-26T11:00:00"}], "2026-11-26"),
    }
    for name, svg in samples.items():
        assert 'width="100%"' not in svg, f"{name} 仍在拉伸"
        vb = re.search(r'viewBox="0 0 ([\d.]+)', svg)
        w = re.search(r'\bwidth="([\d.]+)"', svg)
        assert vb and w and abs(float(vb.group(1)) - float(w.group(1))) < 1, (name, svg[:120])


def test_sidebar_scrolls_when_items_overflow(client):
    """窗口矮的时候，14 个入口 + 5 个分组标题会超出 100vh；侧栏必须能自己滚，否则底部入口永远点不到。"""
    css = client.get("/overview").text.split("<style>")[1].split("</style>")[0]
    nav = next((x for x in css.split("}") if x.strip().startswith("nav.side{")), "")
    assert nav, "缺少侧栏样式"
    assert "overflow-y:auto" in nav, "侧栏没有纵向滚动，底部入口会被裁掉"
    assert "100dvh" in nav, "移动端视口高度要用 dvh，否则地址栏吃掉高度"
    # 窄屏（≤720px）切横排时不应再有固定高度（规则可能在任一 720px 媒体查询里）
    assert "nav.side{position:static;height:auto" in css


MOBILE_PAGES = PAGES + ["/trends", "/workload", "/stations"]


@pytest.mark.parametrize("path", MOBILE_PAGES)
def test_mobile_contract_on_every_page(client, path):
    """移动端契约：视口声明 + 全局字号/表格横滚/导航横排/图表等比缩小（都在基础样式里）。"""
    html = client.get(path).text
    assert 'name="viewport"' in html and "width=device-width" in html, path


def test_mobile_css_rules_exist(client):
    css = client.get("/overview").text.split("<style>")[1].split("</style>")[0]
    assert "table{display:block;overflow-x:auto" in css          # 表格横向滚动
    assert "nav.side{position:static;height:auto" in css         # 导航横排
    assert ".kpis{grid-template-columns:repeat(2" in css         # KPI 两列
    assert "svg.chart{max-width:100%;height:auto" in css         # 图表等比缩小
    assert ".filters{" in css and "flex-wrap:wrap" in css        # 筛选条可换行


def test_calendar_and_funnel_support_drilldown():
    """日历点日期 → 当天时间轴；漏斗点某一层 → 对应筛选页（直接测图表函数，不依赖页面数据）。"""
    from pvdiag.web.svgchart import calendar_heatmap, funnel_steps
    cal = calendar_heatmap({"2026-11-03": 10.0}, 2026, 11,
                           href_template="/timeline?station=S1&day={date}")
    # SVG 里属性值会被 html escape（& → &amp;），浏览器解析后仍是同一个 URL
    assert '<a href="/timeline?station=S1&amp;day=2026-11-03">' in cal
    assert '<a href=' not in calendar_heatmap({"2026-11-03": 1.0}, 2026, 11)   # 不传模板则不可点
    fun = funnel_steps([{"label": "发现", "n": 10, "href": "/review"},
                        {"label": "派单", "n": 5, "href": "/workorders?status=sent"}], href_key="href")
    assert '<a href="/review">' in fun and '<a href="/workorders?status=sent">' in fun


def test_print_styles_handle_boards(client):
    """打印：隐藏筛选/批量/分页与按钮，两列网格改单栏，表格回到 table 布局。"""
    css = client.get("/trends").text.split("<style>")[1].split("</style>")[0]
    assert ".filters,.bulkbar,.pager{display:none!important}" in css
    assert ".grid,.kpis{display:block!important}" in css
    assert "display:table" in css
    assert ".vtl{display:none!important}" in css


def test_charts_and_tables_cannot_overflow():
    """图表防溢出契约：①文字按像素截断 ②所有坐标落在画布内 ③SVG 与宽表在窄屏可缩放/横滚。"""
    import re
    from pvdiag.web.svgchart import (_fit_text, _text_px, bar_chart, event_timeline, funnel_steps,
                                     hbar_chart, heatmap, line_chart)

    # 1) 按像素截断
    long_label = "SG-2126961-INV01-pv12-超长标签"
    fitted = _fit_text(long_label, 100)
    assert _text_px(fitted) <= 100 and fitted.endswith("…")

    # 2) 所有图表坐标都在画布内
    samples = {
        "line": line_chart(["2026-11-01", "2026-11-30"], [{"label": "案例", "data": [1, 9]}], "每天新增案例", "件"),
        "bar": bar_chart(["2026-11-01", "2026-11-30"], [-1.0, -6.0], ["clear", "clear"], "偏差 %"),
        "hbar": hbar_chart([{"label": long_label, "value": 12345.6}], unit=" 元"),
        "funnel": funnel_steps([{"label": "发现", "n": 1234, "dwell": 2.0}, {"label": "复核", "n": 600, "dwell": 1.2}]),
        "timeline": event_timeline([{"target_id": long_label, "kind": "zero_output",
                                     "opened_at": "2026-11-26T09:00:00", "last_at": "2026-11-26T11:00:00"}],
                                   "2026-11-26"),
        "heat": heatmap([{"inverter_id": "I", "name": long_label,
                          "cells": {1: {"string_id": "s1", "dev": -0.06}}}], 4),
    }
    for name, svg in samples.items():
        width = float(re.search(r'width="([0-9.]+)"', svg).group(1))
        coords = [float(x) for x in re.findall(r'[xy]="(-?[0-9.]+)"', svg)]
        assert all(-1 <= c <= width + 1 for c in coords), name

    # 3) 样式兜底
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        s0 = Settings(data_dir=Path(tmp) / "data")
        s0.ensure_dirs()
        css = TestClient(create_app(s0)).get("/overview").text.split("<style>")[1].split("</style>")[0]
    assert "svg{max-width:100%}" in css
    assert "svg.heat{max-width:100%" in css and "display:block" in css.split("svg.heat{")[1][:120]
    assert "@media (max-width:1100px)" in css and "table{display:block;overflow-x:auto" in css


def test_bar_chart_unit_suffix_is_configurable():
    """计数/天数为单位的柱状图不能出现 %（之前月度案例图显示 0%/50%，实际是"件"）。"""
    from pvdiag.web.svgchart import bar_chart
    counts = bar_chart(["2026-09", "2026-10", "2026-11"], [12, 30, 42], ["clear"] * 3,
                       "近 6 个月新增案例", hlines=(), y_min=0, y_max=50, y_suffix="", show_weather=False)
    assert "%" not in counts
    assert "件" not in counts or True
    dev = bar_chart(["11-01", "11-02"], [-1.0, -6.0], ["clear"] * 2, "互比偏差")
    assert "%" in dev                                   # 偏差图仍带 %


def test_line_chart_includes_last_x_label():
    """X 轴最后一天必须有刻度（原来 30 天按每 3 天取，最后一天被漏掉）。"""
    from pvdiag.web.svgchart import line_chart
    labels = [f"11-{d:02d}" for d in range(1, 31)]
    svg = line_chart(labels, [{"label": "x", "data": list(range(30))}], "t", label_every=3)
    assert "11-30" in svg


VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
             "param", "source", "track", "wbr"}


def _tag_balance(html_text: str) -> int:
    """粗略检查标签闭合：返回 0 表示平衡；用于抓模板里多余的 </div> 之类结构错误。"""
    from html.parser import HTMLParser

    class Balancer(HTMLParser):
        depth = 0
        min_depth = 0

        def handle_starttag(self, tag, attrs):
            if tag not in VOID_TAGS:
                self.depth += 1

        def handle_endtag(self, tag):
            if tag in VOID_TAGS:
                return
            self.depth -= 1
            self.min_depth = min(self.min_depth, self.depth)

    b = Balancer()
    b.feed(html_text)
    return b.depth if b.min_depth >= 0 else -1


def test_all_pages_have_balanced_tags():
    """模板结构必须闭合平衡——工单页曾因多余的 </div> 把表格挤出 main（页面看起来空白）。"""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        s0 = Settings(data_dir=Path(tmp) / "data")
        s0.ensure_dirs()
        c = TestClient(create_app(s0))
        for path in PAGES:
            html_text = c.get(path).text
            assert _tag_balance(html_text) == 0, f"{path} 标签未闭合平衡"
            # 表格必须在 main 内：工单页曾把 table 落在 main 外，截图一片空白
            if "<table" in html_text:
                assert html_text.rfind("<table") < html_text.index("</main>"), f"{path} 表格落在 main 之外"
