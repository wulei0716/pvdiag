"""按人账户管理页 + 审计导出：能看谁在用、口令脱敏、只读不可见。"""
from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.web.app import create_app


def _app(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    s.web.users = [{"name": "张三", "token": "zhang-pass-xxxx", "role": "admin"},
                   {"name": "李四", "token": "li-pass-yyyy", "role": "viewer"}]
    return TestClient(create_app(s))


def test_users_page_lists_accounts_with_masked_tokens(tmp_path):
    c = _app(tmp_path)
    c.post("/login", data={"token": "zhang-pass-xxxx"}, follow_redirects=False)
    c.post("/review/NOPE/confirm", data={}, headers={"Origin": "http://testserver"})   # 产生一条审计（404 前不会写）
    page = c.get("/admin/users")
    assert page.status_code == 200
    assert "张三" in page.text and "李四" in page.text
    assert "zhang-pass-xxxx" not in page.text and "zhan…xx" in page.text      # 口令脱敏
    assert "管理员" in page.text and "只读" in page.text
    assert "近 30 天操作" in page.text


def test_audit_csv_export(tmp_path):
    c = _app(tmp_path)
    c.post("/login", data={"token": "zhang-pass-xxxx"}, follow_redirects=False)
    r = c.get("/audit.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.text.startswith("\ufeff")
    assert r.text.lstrip("\ufeff").splitlines()[0].startswith("时间,操作人,动作")


def test_readonly_cannot_see_accounts_or_export(tmp_path):
    c = _app(tmp_path)
    c.post("/login", data={"token": "li-pass-yyyy"}, follow_redirects=False)
    assert c.get("/admin/users").status_code == 403
    assert c.get("/audit.csv").status_code == 403
