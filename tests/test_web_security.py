"""控制台网关：CSRF 拦截、可选口令、探活与报告路径校验。

这套断言保护的是"内网控制台也不会被随手打穿"：无登录态时恶意网页可以借用户浏览器
向 127.0.0.1:8080 提交表单（确认复核/发送工单/触发 LLM），浏览器对 POST 一定带
Origin，所以比对 Origin 就能挡住；跨网段部署则用 --token 加一道口令。
"""
import pytest
from fastapi.testclient import TestClient

from pvdiag.config import Settings
from pvdiag.web.app import create_app


@pytest.fixture
def client(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    return TestClient(create_app(s)), s


def test_cross_origin_post_is_rejected(client):
    c, _ = client
    r = c.post("/review/X/confirm", data={"true_cause": "遮挡"},
               headers={"Origin": "http://evil.example.com"}, follow_redirects=False)
    assert r.status_code == 403
    assert "跨站" in r.text


def test_same_origin_post_is_allowed_to_reach_the_route(client):
    c, _ = client
    # 同源请求要穿过网关；嫌疑不存在时业务层抛 KeyError，必须翻译成 404 而不是 500 堆栈页
    r = c.post("/review/NOPE/confirm", data={"true_cause": "遮挡"},
               headers={"Origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 404
    assert "Traceback" not in r.text


def test_token_protects_pages_and_api(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    c = TestClient(create_app(s, token="s3cret"))

    assert c.get("/", follow_redirects=False).status_code == 303
    assert c.get("/api/queue").status_code == 401
    assert c.get("/healthz").status_code == 200          # 探活不需要口令
    assert c.post("/login", data={"token": "wrong"}).status_code == 401

    ok = c.post("/login", data={"token": "s3cret"}, follow_redirects=False)
    assert ok.status_code == 303 and "pv_auth" in ok.cookies
    assert c.get("/", follow_redirects=False).status_code == 200
    assert c.get("/api/queue").status_code == 200


def test_healthz_reports_db_ok(client):
    c, _ = client
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True


@pytest.mark.parametrize("bad", ["../etc", "2026-13-99abc", "20261126"])
def test_report_path_rejects_non_date(client, bad):
    c, _ = client
    assert c.get(f"/report/{bad}").status_code in (404, 422)


def test_open_redirect_is_blocked(client):
    from pvdiag.web.app import safe_next
    assert safe_next("/review?station=X") == "/review?station=X"
    assert safe_next("//evil.com") == "/review"
    assert safe_next("https://evil.com") == "/review"
    assert safe_next("/\\evil.com") == "/review"
    assert safe_next(None) == "/review"
    c, _ = client
    r = c.post("/review/NOPE/confirm", data={"true_cause": "遮挡", "back": "//evil.com"},
               headers={"Origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 404            # 嫌疑不存在，先报 404（重定向白名单另有单测）


def test_healthz_does_not_scan_whole_database_by_default(client):
    c, s = client
    body = c.get("/healthz").json()
    assert body["ok"] is True
    assert "db" not in body and "integrity" not in body      # 不泄漏路径、不做全库扫描
    deep = c.get("/healthz?deep=1").json()
    assert deep["integrity"] == "ok"


def test_foreign_host_header_is_rejected(client):
    """DNS rebinding：请求 Host 不是本站名字时必须拒绝，而不是把它当同源。"""
    c, _ = client
    r = c.get("/", headers={"Host": "evil.example.com"}, follow_redirects=False)
    assert r.status_code == 400


def test_readonly_role_can_view_but_not_write(tmp_path):
    """只读账号：管理者的看数需求与技术员的写操作要分开。"""
    from pvdiag.config import Settings
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    c = TestClient(create_app(s, token="admin-pass", readonly_token="viewer-pass"))

    # 未登录：重定向到登录
    assert c.get("/", follow_redirects=False).status_code == 303
    # 只读登录
    r = c.post("/login", data={"token": "viewer-pass"}, follow_redirects=False)
    assert r.status_code == 303
    home = c.get("/")
    assert home.status_code == 200 and "只读账号" in home.text
    assert 'data-role="viewer"' in home.text
    # 写操作被拦
    blocked = c.post("/review/X/confirm", data={"true_cause": "遮挡"}, headers={"Origin": "http://testserver"},
                     follow_redirects=False)
    assert blocked.status_code == 403
    # 管理员登录后可写（对象不存在 → 404 说明已进入业务层）
    c2 = TestClient(create_app(s, token="admin-pass", readonly_token="viewer-pass"))
    c2.post("/login", data={"token": "admin-pass"}, follow_redirects=False)
    assert c2.post("/review/X/confirm", data={"true_cause": "遮挡"}, headers={"Origin": "http://testserver"},
                   follow_redirects=False).status_code == 404


def test_browser_404_is_friendly_html_but_api_stays_json(tmp_path):
    """未匹配路由的 404 抛的是 Starlette 的 HTTPException；浏览器要看到带导航的错误页，API 要 JSON。"""
    from pvdiag.config import Settings
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    c = TestClient(create_app(s))
    html = c.get("/nope", headers={"accept": "text/html"})
    assert html.status_code == 404 and html.headers["content-type"].startswith("text/html")
    assert "返回看板" in html.text and "趋势看板" in html.text
    assert "月度看板" not in html.text          # 月度已并入趋势，错误页链接不能再指向旧页面
    api = c.get("/api/nope")
    assert api.status_code == 404 and api.headers["content-type"].startswith("application/json")
    assert api.json() == {"detail": "Not Found"}
    # 对象不存在（路由里抛 HTTPException）也走同一套页面
    obj = c.get("/station/NOPE", headers={"accept": "text/html"})
    assert obj.status_code == 404 and "电站不存在" in obj.text


def test_per_user_tokens_set_audit_actor(tmp_path):
    """按人账户：登录口令绑到具体的人，审计落真人名字；只读账户依旧禁写。"""
    from pvdiag.agents.profile import ProfileAgent
    from pvdiag.config import Settings
    from pvdiag.web.app import create_app
    import pandas as pd
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    s.web.users = [{"name": "张三", "token": "zhang-pass", "role": "admin"},
                   {"name": "李四", "token": "li-pass", "role": "viewer"}]
    from pvdiag.storage import Store
    store = Store(s.db_path, s.samples_dir)
    ProfileAgent.import_stations(store, pd.DataFrame([dict(station_id="S1", name="站", platform="csv")]))
    ProfileAgent.import_inverters(store, pd.DataFrame([dict(station_id="S1", inverter_id="I")]))
    ProfileAgent.import_strings(store, pd.DataFrame([dict(string_id="S1-I-pv1", station_id="S1", inverter_id="I",
                                                          pv_index=1, n_modules=20)]))
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('p1','S1-I-pv1','I','S1','2026-11-26',"
                  "'2026-11-20','string','B','遮挡',-0.06,3,'reviewing')")
    store.close()

    c = TestClient(create_app(s))
    assert c.get("/", follow_redirects=False).status_code == 303       # 未登录
    c.post("/login", data={"token": "zhang-pass"}, follow_redirects=False)
    c.post("/review/p1/confirm", data={"true_cause": "遮挡"}, headers={"Origin": "http://testserver"})
    store = Store(s.db_path, s.samples_dir)
    rows = store.recent_audit(limit=5)
    assert rows.iloc[0]["actor"] == "张三", rows.to_dict("records")
    store.close()

    v = TestClient(create_app(s))
    v.post("/login", data={"token": "li-pass"}, follow_redirects=False)
    assert "只读账号" in v.get("/").text
    assert v.post("/review/p1/reject", data={"reason": "云影"}, headers={"Origin": "http://testserver"},
                  follow_redirects=False).status_code == 403


def test_security_headers_and_login_throttle(tmp_path):
    """CSP 存在；同一 IP 连续错误口令 8 次后被限流（429）。"""
    from pvdiag.config import Settings
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    s.web.users = [{"name": "张三", "token": "good-pass", "role": "admin"}]
    c = TestClient(create_app(s))
    csp = c.get("/", follow_redirects=False)
    headers = {k.lower(): v for k, v in csp.headers.items()}
    assert "content-security-policy" in headers and "frame-ancestors" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"

    codes = [c.post("/login", data={"token": "bad"}).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    assert c.post("/login", data={"token": "good-pass"}).status_code == 429   # 限流期内正确口令也挡住


def test_prometheus_metrics_endpoint(tmp_path):
    """/api/metrics 给监控系统抓：Prometheus 文本格式，且受口令保护。"""
    from pvdiag.config import Settings
    from pvdiag.agents.profile import ProfileAgent
    import pandas as pd
    from pvdiag.storage import Store
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('p1','S1-I-pv1','I','S1','2026-11-26',"
                  "'2026-11-20','string','B','遮挡',-0.06,3,'reviewing')")
    store.execute("INSERT INTO loss_ledger (string_id,date,suspect_id,lost_kwh,lost_yuan,quantified) "
                  "VALUES ('S1-I-pv1','2026-11-26','p1',5,30,1)")
    store.execute("INSERT INTO health_checks (run_date,name,status,detail,created_at) VALUES "
                  "('2026-11-26','a','ok','x','t'),('2026-11-26','b','warn','x','t'),('2026-11-26','c','fail','x','t')")
    store.close()

    c = TestClient(create_app(s))
    r = c.get("/api/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert 'pvdiag_suspects{grade="B"} 1' in r.text
    assert "pvdiag_loss_yuan 30.0" in r.text
    assert "pvdiag_jobs{" in r.text and "pvdiag_doctor{" in r.text

    guarded = TestClient(create_app(s, token="admin-pass"))
    assert guarded.get("/api/metrics").status_code == 401       # 有口令时必须带 cookie
