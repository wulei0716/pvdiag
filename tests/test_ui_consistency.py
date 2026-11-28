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
         "/interval-quality", "/overview", "/funnel", "/health"]
FILTER_PAGES = ["/", "/strings", "/review", "/workorders", "/calendar", "/timeline", "/intervals",
                "/interval-quality"]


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
