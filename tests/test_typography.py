"""全站字号必须来自同一套刻度。

之前混排着 10 / 10.5 / 11 / 11.5 / 12 / 12.5 / 13 / 14 / 15 / 18 / 20 / 24px 十二种字号，
同一个页面里标题、表格、图表注释肉眼可见地不齐。现在只允许 --fs-* 八档。
"""
import re

from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.web.app import create_app

PAGES = ["/", "/overview", "/strings", "/calendar", "/funnel", "/timeline", "/health",
         "/review", "/workorders", "/autonomy", "/intervals", "/interval-quality", "/interval-reports"]


def _app(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    return TestClient(create_app(settings))


def test_scale_is_defined_once_and_pages_use_it(tmp_path):
    client = _app(tmp_path)
    html = client.get("/overview").text
    for token in ("--fs-2xs:11px", "--fs-xs:12px", "--fs-sm:13px", "--fs-md:14px",
                  "--fs-lg:16px", "--fs-xl:18px", "--fs-2xl:20px", "--fs-3xl:24px"):
        assert token in html, token


def test_no_raw_pixel_font_sizes_in_any_page(tmp_path):
    client = _app(tmp_path)
    bad = []
    for path in PAGES:
        r = client.get(path)
        assert r.status_code in (200, 303), (path, r.status_code)
        if r.status_code != 200:
            continue
        for m in re.finditer(r"font-size:\s*([0-9.]+)px", r.text):
            bad.append((path, m.group(0)))
    assert not bad, bad


def test_error_and_login_pages_use_the_scale(tmp_path):
    client = _app(tmp_path)
    assert client.get("/login").status_code in (200, 303)
    err = client.get("/suspect/NOPE", headers={"accept": "text/html"})
    assert err.status_code == 404
    assert "--fs-md:14px" in err.text and "font-size:var(--fs-" in err.text
