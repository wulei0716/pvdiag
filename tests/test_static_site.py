"""静态演示站导出：GitHub Pages 公网/手机预览用的整站 HTML。"""
import pandas as pd

from pvdiag.agents.profile import ProfileAgent
from pvdiag.config import Settings
from pvdiag.static_site import export_site
from pvdiag.storage import Store


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="SG-2081843", name="金桥园区", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="SG-2081843", inverter_id="SG-2081843-INV01")]))
    ProfileAgent.import_strings(store, pd.DataFrame([
        dict(string_id="SG-2081843-INV01-pv1", station_id="SG-2081843", inverter_id="SG-2081843-INV01",
             pv_index=1, n_modules=20)]))
    store.close()
    return s


def test_export_writes_relative_anonymized_site(tmp_path):
    s = _env(tmp_path)
    out = tmp_path / "site"
    result = export_site(s, out)
    assert "index.html" in result["files"] and (out / ".nojekyll").exists()
    assert not result["failed"], result["failed"]

    index = (out / "index.html").read_text(encoding="utf-8")
    assert "静态演示版" in index                       # 顶部横幅
    assert "form{display:none!important}" in index     # 写操作在静态站里隐藏
    assert "SG-2081843" not in index and "金桥园区" not in index   # 脱敏
    assert "DEMO-1" in index

    # 内部链接必须改成相对文件名，静态站没有 /review 这种路由
    import re
    assert not [x for x in re.findall(r'href="(/[^"]*)"', index)], "仍有绝对内部链接"
    assert 'href="review.html"' in index


def test_export_skips_pages_without_data(tmp_path):
    s = _env(tmp_path)
    out = tmp_path / "site"
    export_site(s, out)
    # 没有报告时 /report 不导出，但不应影响其它页面
    assert (out / "index.html").exists() and (out / "review.html").exists()
