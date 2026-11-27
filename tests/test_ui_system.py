"""UI 设计系统：字号/间距/圆角刻度、断点、焦点可见性。

这是给"界面看起来是同一套东西"立的契约——之前 12 种字号、7 种圆角、3 个断点混用，
改一处样式要翻五个文件。
"""
import re

from fastapi.testclient import TestClient

from pvdiag.config import Settings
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
    assert "nav.side,.no-print,.top .right{display:none" in css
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
    assert html.count('class="item ') == 14
    assert "nav.side .navcap{display:none}" in html
