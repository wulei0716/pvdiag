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
    assert "静态快照" in index and "每 30 分钟自动更新" in index   # 顶部横幅
    assert "数据截止" in index                                   # 横幅标注数据日期
    assert "form{display:none!important}" in index     # 写操作在静态站里隐藏
    stations_page = (out / "stations.html").read_text(encoding="utf-8")
    assert "SG-2081843" not in stations_page and "金桥园区" not in stations_page   # 脱敏
    assert "DEMO-1" in stations_page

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


def test_all_exported_links_are_relative_and_anonymized(tmp_path):
    """下钻链接（/station/SG-xxx）必须也改成相对文件；脱敏后不能残留真实站号。"""
    from datetime import date
    s = _env(tmp_path)
    from pvdiag.storage import Store
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('p1','SG-2081843-INV01-pv1','SG-2081843-INV01',"
                  "'SG-2081843',?,'2026-11-20','string','B','遮挡',-0.06,3,'reviewing')", (date.today().isoformat(),))
    store.execute("INSERT INTO loss_ledger (string_id,date,suspect_id,lost_kwh,lost_yuan,quantified) VALUES "
                  "('SG-2081843-INV01-pv1',?,'p1',5,30,1)", (date.today().isoformat(),))
    store.close()
    out = tmp_path / "site"
    export_site(s, out)
    for f in out.glob("*.html"):
        html = f.read_text(encoding="utf-8")
        assert 'href="/station/' not in html, f
        assert "SG-2081843" not in html, f
    trends = (out / "trends.html").read_text(encoding="utf-8")
    assert "station-1.html" in trends


def test_exported_demo_links_resolve_and_mobile_ready(tmp_path):
    """演示站完整性：所有相对链接都能落到已导出的文件；每页都有 viewport（手机可看）。"""
    import re
    import pandas as pd
    from pvdiag.agents.profile import ProfileAgent
    from pvdiag.config import Settings
    from pvdiag.static_site import export_site
    from pvdiag.storage import Store

    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="SG-1", name="示例一", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="SG-1", inverter_id="SG-1-INV01")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="SG-1-INV01-pv1", station_id="SG-1",
                                                          inverter_id="SG-1-INV01", pv_index=1, n_modules=20)]))
    store.close()

    out = tmp_path / "site"
    export_site(s, out)
    files = {p.name for p in out.glob("*.html")}
    assert "index.html" in files and "review.html" in files

    for page in out.glob("*.html"):
        html = page.read_text(encoding="utf-8")
        assert 'name="viewport"' in html, page.name
        assert "@media (max-width:720px)" in html, f"{page.name} 缺少移动端断点"
        for href in re.findall(r'href="([^"#]+)"', html):
            if href.startswith(("http://", "https://", "mailto:", "data:")):
                continue
            target = href.split("?")[0]
            if target in ("", "#"):
                continue
            assert target in files, f"{page.name} 指向了不存在的文件：{href}"


def test_real_data_mode_keeps_station_ids(tmp_path):
    """--real-data：公网快照用真实电站数据（不脱敏），横幅与脱敏模式不同。"""
    s = _env(tmp_path)
    real = tmp_path / "real"
    export_site(s, real, anonymize=False)
    html = (real / "index.html").read_text(encoding="utf-8")
    assert "真实电站实时数据" in html and "数据已脱敏" not in html
    stations_page = (real / "stations.html").read_text(encoding="utf-8")
    assert "SG-2081843" in stations_page or "金桥园区" in stations_page

    masked = tmp_path / "masked"
    export_site(s, masked, anonymize=True)
    mhtml = (masked / "index.html").read_text(encoding="utf-8")
    assert "数据已脱敏" in mhtml
    assert "SG-2081843" not in (masked / "stations.html").read_text(encoding="utf-8")


def test_export_includes_ops_audit_and_users_but_no_tokens(tmp_path):
    """完整版导出：运维/审计/账户页都在；账户页只有脱敏口令、不出现原文。"""
    s = _env(tmp_path)
    s.web.users = [{"name": "张三", "token": "secret-token-1234", "role": "admin"}]
    out = tmp_path / "site"
    result = export_site(s, out)
    assert {"ops.html", "audit.html", "users.html"} <= set(result["files"])
    users = (out / "users.html").read_text(encoding="utf-8")
    assert "secret-token-1234" not in users
    assert "张三" in users
    for name in ("ops.html", "audit.html"):
        assert (out / name).exists()


def test_sync_script_has_mutex_and_force_push():
    """公网同步脚本：并发互斥、单快照提交（防仓库膨胀）、失败标记、force 推送。"""
    from pathlib import Path
    raw = Path("deploy/sync_demo.sh").read_text(encoding="utf-8")
    assert 'mkdir "$LOCK"' in raw and "已有同步在进行" in raw
    assert "commit -q --amend" in raw
    assert "push -q --force" in raw
    assert "demo.last_error" in raw and "demo.last_ok" in raw
    assert "--real-data" in raw
