"""阶段6 · 运维/复核控制台（FastAPI + Jinja2 + 服务端 SVG，零外网依赖）

页面：
  /                 看板：组串热力图（电站一眼看全）+ 今日待办 + 损失台账 + 流水线状态
  /strings          全站热力图（按站/按日）
  /string/{id}      任意组串详情（当日曲线 vs 群组、45 天偏差趋势、档案、案例）
  /review           复核队列 → /suspect/{id} 确认 / 驳回 / 修改原因（回写标注库）
  /workorders       工单 → /workorder/{id} 一键发送 / 现场回填
  /reports          每日巡检报告（结构化渲染 report.json）
  /api/*            JSON（供自有工单系统/下游消费）
启动：pvdiag serve --port 8080
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional
from urllib.parse import urlparse

import numpy as np
import pandas as pd
from fastapi import FastAPI, Form, HTTPException, Request
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import actor as _actor
from .actor import ACTOR as _ACTOR
from .actor import ROLE as _ROLE

from ..agents.base import AgentContext
from ..agents.loss import LossAgent
from ..agents.review import ReviewAgent
from ..agents.workorder import WorkOrderAgent
from ..config import Settings
from ..features import slot_label
from ..models import CAUSE_CHOICES, REJECT_REASONS
from ..storage import Store
from ..connections import input_evidence
from .svgchart import bar_chart, hbar_chart, heatmap, line_chart
from .templates import TEMPLATES

WEATHER_CN = {"clear": "晴好", "cloudy": "多云", "overcast": "阴雨", "nodata": "无数据"}
STATUS_CN = {"open": "待处理", "reviewing": "复核中", "confirmed": "已确认", "rejected": "已驳回（误报）",
             "dispatched": "已派单", "closed": "已关闭", "draft": "草稿", "sent": "已派发", "done": "待复查",
             "verified": "复查归零", "reopened": "已重开"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LOOPBACK_HOSTS = ["127.0.0.1", "localhost", "::1", "testserver"]
_WILD_BIND = {"0.0.0.0", "::", ""}


def safe_next(value: Optional[str], default: str = "/review") -> str:
    r"""站内跳转白名单：只允许以单个 / 开头的相对路径，挡开放重定向（``//evil.com`` 与反斜杠变体）。"""
    if not isinstance(value, str) or not value.startswith("/"):
        return default
    if value.startswith("//") or "\\" in value or ":" in value.split("/")[0]:
        return default
    return value
_NO_AUTH = ("/login", "/healthz", "/favicon.ico")

LOGIN_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>登录 · 组串诊断控制台</title>
<style>:root{--fs-xs:12px;--fs-sm:13px;--fs-md:14px;--fs-lg:16px}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#eef1f5;color:#17202b;
font-size:var(--fs-md);line-height:1.6;font-family:-apple-system,"PingFang SC","Noto Sans SC",system-ui,sans-serif}
@media (prefers-color-scheme:dark){body{background:#0f141a;color:#e6ebf2}.card{background:#161c25!important;border-color:#2a3441!important}}
.card{background:#fff;border:1px solid #d9dfe8;border-radius:12px;padding:28px 30px;width:320px;box-shadow:0 2px 12px rgba(23,32,43,.08)}
h1{font-size:var(--fs-lg);margin:0 0 4px}p{color:#5f6b7a;margin:0 0 18px;font-size:var(--fs-xs)}
input{width:100%;box-sizing:border-box;padding:9px 11px;border:1px solid #d9dfe8;border-radius:8px;
background:transparent;color:inherit;font:inherit;margin-bottom:12px}
button{width:100%;padding:9px 11px;border:0;border-radius:8px;background:#b85c1f;color:#fff;font:inherit;font-weight:600;cursor:pointer}
.err{color:#c0392b;font-size:var(--fs-xs);margin:0 0 10px}</style></head><body>
<form class="card" method="post" action="/login"><h1>组串诊断控制台</h1>
<p>此控制台已启用访问口令（服务器 PVDIAG_WEB_TOKEN）</p>
{{err}}<input type="password" name="token" placeholder="访问口令" required autofocus>
<button type="submit">进入控制台</button></form></body></html>"""


def _same_origin(request: Request) -> bool:
    """跨站写操作拦截：Origin/Referer 的 host 必须与本次请求的 Host 一致。

    控制台没有登录态时，恶意网页可以借用户的浏览器向 127.0.0.1:8080 提交表单
    （确认复核、发送工单、触发 LLM 追问）。浏览器对 POST 一定会带 Origin，
    因此比对 Origin 就能挡住 CSRF；非浏览器客户端（curl/脚本）不带 Origin 时放行。
    """
    host = (request.headers.get("host") or "").lower()
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if not value:
            continue
        netloc = urlparse(value).netloc.lower()
        if header == "origin" and value == "null":
            return False
        if netloc and netloc != host:
            return False
    return True


class _Auth:
    """可选的口令登录：admin（全权）/ viewer（只读，不能确认复核、派单、改开关）。

    口令只存服务器端；cookie 里是口令的 sha256，登录时按两个口令比对判断角色。
    """

    def __init__(self, token: Optional[str], readonly_token: Optional[str] = None, users: Optional[list] = None):
        self.token = token or None
        self.readonly = readonly_token or None
        self.cookie = self._digest(self.token)
        self.viewer_cookie = self._digest(self.readonly)
        # 按人账户：cookie(sha256 of token) → (姓名, 角色)
        self.people = {}
        self.user_tokens = []          # (原始口令, cookie 摘要) 用于登录比对
        for u in (users or []):
            name = getattr(u, "name", None) or (u.get("name") if isinstance(u, dict) else None)
            tok = getattr(u, "token", None) or (u.get("token") if isinstance(u, dict) else None)
            role = getattr(u, "role", None) or (u.get("role") if isinstance(u, dict) else None) or "admin"
            if name and tok:
                digest = self._digest(tok)
                self.people[digest] = (name, role)
                self.user_tokens.append((tok, digest))

    @staticmethod
    def _digest(value: Optional[str]) -> Optional[str]:
        return hashlib.sha256(f"pvdiag-web-auth:{value}".encode()).hexdigest() if value else None

    def identity(self, request: Request) -> Optional[tuple]:
        """返回 (角色, 操作人名)；未启用口令时是匿名管理员。"""
        if not self.token and not self.readonly and not self.people:
            return ("admin", "admin")
        got = request.cookies.get("pv_auth") or ""
        for digest, (name, role) in self.people.items():
            if digest and hmac.compare_digest(got, digest):
                return (role, name)
        if self.cookie and hmac.compare_digest(got, self.cookie):
            return ("admin", "admin")
        if self.viewer_cookie and hmac.compare_digest(got, self.viewer_cookie):
            return ("viewer", "viewer")
        return None

    def role(self, request: Request) -> Optional[str]:
        ident = self.identity(request)
        return ident[0] if ident else None

    def authed(self, request: Request) -> bool:
        return self.role(request) is not None


def create_app(settings: Optional[Settings] = None, token: Optional[str] = None,
               allowed_hosts: Optional[List[str]] = None, readonly_token: Optional[str] = None,
               users: Optional[list] = None) -> FastAPI:
    settings = settings or Settings.load()
    settings.ensure_dirs()
    store = Store(settings.db_path, settings.samples_dir)
    auth = _Auth(token if token is not None else os.environ.get("PVDIAG_WEB_TOKEN"),
                 readonly_token if readonly_token is not None else os.environ.get("PVDIAG_WEB_READONLY_TOKEN"),
                 users if users is not None else getattr(settings, "web", None).users if settings and getattr(settings, "web", None) else None)
    from .intervals import INTERVAL_TEMPLATES, interval_router
    from .interval_quality import QUALITY_TEMPLATES, quality_router
    from .boards import BOARDS_TEMPLATES, boards_router
    from .overview import OVERVIEW_TEMPLATES, overview_router
    env = Environment(loader=DictLoader({**TEMPLATES, **INTERVAL_TEMPLATES, **QUALITY_TEMPLATES,
                                        **OVERVIEW_TEMPLATES, **BOARDS_TEMPLATES}),
                      autoescape=select_autoescape(["html"]))
    env.filters["pct"] = lambda x: ("—" if _isnan(x) else f"{float(x):+.1%}")
    env.filters["num"] = lambda x, d=1: ("—" if _isnan(x) else f"{float(x):,.{d}f}")
    env.filters["cn"] = lambda x: STATUS_CN.get(x, x) if x else "—"
    env.filters["wcn"] = lambda x: WEATHER_CN.get(x, x or "—")
    env.filters["md"] = lambda s: md_to_html(s or "")
    app = FastAPI(title="pvdiag · 组串异常诊断控制台")
    # DNS rebinding 兜底：只接受已知 Host（请求的 Host 头必须是我们认识的名字），
    # Origin/Referer 校验在 rebinding 场景下会失效（攻击者域名同时出现在 Origin 与 Host 里）。
    hosts = allowed_hosts if allowed_hosts is not None else list(_LOOPBACK_HOSTS)
    if "*" not in hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(dict.fromkeys(hosts)))

    # ------------------------------------------------------------------ 网关
    def _harden(response):
        """安全响应头统一在这里加：错误/重定向响应也要有（否则漏掉的就是最常见的那几类页）。"""
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'; font-src 'self' data:; "
            "frame-ancestors 'self'; base-uri 'self'; form-action 'self'")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.middleware("http")
    async def gateway(request: Request, call_next):
        path = request.url.path
        # 1) 跨站写操作拦截（未启用口令时的 CSRF 兜底）
        if request.method not in ("GET", "HEAD", "OPTIONS") and not _same_origin(request):
            return _harden(PlainTextResponse("403 已拒绝：跨站写操作（Origin 与本站不一致）", status_code=403))
        # 2) 可选口令：未登录一律先登录（API 直接 401，避免把 HTML 登录页喂给下游）
        ident = auth.identity(request)
        role = ident[0] if ident else None
        if role == "viewer" and request.method not in ("GET", "HEAD", "OPTIONS"):
            if path.startswith("/api"):
                return _harden(JSONResponse({"error": "readonly", "hint": "只读账号不能执行写操作"}, status_code=403))
            return _harden(PlainTextResponse("403 只读账号不能执行该操作（复核/派单/改开关需要管理员口令）", status_code=403))
        if role is None and path not in _NO_AUTH:
            if path.startswith("/api"):
                return _harden(JSONResponse({"error": "unauthorized", "hint": "先登录控制台获取 pv_auth cookie"}, status_code=401))
            return _harden(RedirectResponse(f"/login?next={path}", status_code=303))
        token = _ROLE.set(role or "guest")
        actor_token = _ACTOR.set(ident[1] if ident else "")
        try:
            response = await call_next(request)
        finally:
            _ROLE.reset(token)
            _ACTOR.reset(actor_token)
        return _harden(response)

    def alert_page(code: int, title: str, detail: str) -> HTMLResponse:
        """独立的错误页也套全站字号刻度，别让浏览器默认 h1 大小跳出来。"""
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{code} · pvdiag</title><style>'
            ':root{--fs-xs:12px;--fs-sm:13px;--fs-md:14px;--fs-xl:22px}'
            'body{margin:0;min-height:100vh;display:grid;place-items:center;background:#eef1f5;color:#17202b;'
            'font-size:var(--fs-md);line-height:1.6;font-family:-apple-system,"PingFang SC","Noto Sans SC",system-ui,sans-serif}'
            '@media (prefers-color-scheme:dark){body{background:#0f141a;color:#e6ebf2}'
            '.card{background:#151c25;border-color:#2a3440}a{color:#6ea0ff}}'
            '.card{background:#fff;border:1px solid #dbe2ea;border-radius:14px;padding:28px 32px;max-width:560px;'
            'box-shadow:0 8px 24px rgba(16,32,64,.06)}'
            'h1{font-size:var(--fs-xl);margin:0 0 10px;letter-spacing:0}'
            'p{font-size:var(--fs-sm);color:#5f6b7a;margin:0 0 18px}'
            '.links{display:flex;gap:10px;flex-wrap:wrap}'
            'a{font-size:var(--fs-sm);color:#b4541f;text-decoration:none;border:1px solid #dbe2ea;border-radius:8px;'
            'padding:6px 10px}'
            'a:hover{border-color:#b4541f}</style></head><body><div class="card">'
            f'<h1>{code} · {html.escape(title)}</h1><p>{html.escape(detail)}</p>'
            '<div class="links"><a href="/">返回看板</a><a href="/overview">运行总览</a><a href="/trends">趋势看板</a>'
            '<a href="/ops">运维看板</a><a href="/health">系统自检</a></div></div></body></html>',
            status_code=code)

    # 业务异常翻译成 4xx：不把 KeyError/ValueError 变成 500 堆栈页（也不会泄漏本地路径）
    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        """未匹配路由的 404 抛的是 Starlette 的 HTTPException（不是 FastAPI 的子类），
        只注册 FastAPI 那个的话浏览器会看到裸 JSON。这里统一兜住。"""
        if request.url.path.startswith("/api") or request.headers.get("accept", "").startswith("application/json"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return alert_page(exc.status_code, "页面不存在" if exc.status_code == 404 else "请求无法完成", str(exc.detail))

    @app.exception_handler(KeyError)
    async def _not_found(request: Request, exc: KeyError):
        msg = str(exc).strip("'\"")
        if request.url.path.startswith("/api"):
            return JSONResponse({"error": msg}, status_code=404)
        return alert_page(404, "对象不存在", msg)

    @app.exception_handler(ValueError)
    async def _conflict(request: Request, exc: ValueError):
        msg = str(exc) or "请求无法处理"
        if request.url.path.startswith("/api"):
            return JSONResponse({"error": msg}, status_code=409)
        return alert_page(409, "请求无法处理", msg)

    @app.get("/audit", response_class=HTMLResponse)
    def audit_page(request: Request, actor: str = "", action: str = "", page: int = 1, per_page: int = 100):
        if _ROLE.get() == "viewer":
            raise HTTPException(403, "只读账号不能查看操作审计")
        per_page = max(20, min(int(per_page or 100), 500))
        page = max(1, int(page or 1))
        total = len(store.recent_audit(limit=per_page * page, actor=actor or None, action=action or None))
        rows = store.recent_audit(limit=per_page * page, actor=actor or None, action=action or None)
        rows = rows.iloc[(page - 1) * per_page:] if not rows.empty else rows
        return render("audit.html", rows=rows.pipe(recs), actors=store.audit_actors(), actor=actor, action=action,
                      page=page, total=total, per_page=per_page,
                      base=f"/audit?actor={actor}&action={action}&per_page={per_page}")

    @app.get("/admin/users", response_class=HTMLResponse)
    def admin_users(request: Request):
        """账户一览：只读展示 + 最近操作活跃度；增删仍走 config.yaml（不在这里写配置，避免渲染请求改权限）。"""
        if _ROLE.get() == "viewer":
            raise HTTPException(403, "只读账号不能查看账户管理")
        from datetime import datetime as _dt, timedelta as _td
        since = (_dt.now() - _td(days=30)).isoformat()
        people = getattr(getattr(settings, "web", None), "users", None) or []
        accounts = []
        for u in people:
            name = getattr(u, "name", "") or (u.get("name") if isinstance(u, dict) else "")
            role = getattr(u, "role", "admin") or "admin"
            token = getattr(u, "token", "") or (u.get("token") if isinstance(u, dict) else "")
            masked = (token[:4] + "…" + token[-2:]) if token and len(token) > 8 else "****"
            row = store.query("SELECT COUNT(*) n, MAX(at) last_at FROM audit_log WHERE actor=? AND at>=?",
                              (name, since)).iloc[0]
            last = store.query("SELECT action FROM audit_log WHERE actor=? ORDER BY audit_id DESC LIMIT 1", (name,))
            accounts.append({"name": name, "role": role, "masked": masked, "count": int(row["n"] or 0),
                             "last_at": row["last_at"], "last_action": last.iloc[0]["action"] if not last.empty else ""})
        return render("users.html", accounts=accounts,
                      admins=sum(1 for a in accounts if a["role"] == "admin"),
                      viewers=sum(1 for a in accounts if a["role"] == "viewer"),
                      silent=sum(1 for a in accounts if a["count"] == 0))

    @app.post("/jobs/run")
    def jobs_run_now(request: Request):
        """运维页一键处理到期作业（管理员）；失败会按退避重排，不会卡住。"""
        from .. import jobs as _joblib
        stats = _joblib.run_jobs(settings, store, limit=5)
        _actor.record(store, request, "jobs.run", "",
                      f"领取 {stats['claimed']}，成功 {stats['done']}，重排 {stats['retried']}，失败 {stats['failed']}")
        return RedirectResponse("/ops", status_code=303)

    @app.get("/audit.csv")
    def audit_csv(actor: str = "", action: str = ""):
        """审计导出（留档/交接用）：UTF-8 BOM，Excel 直接打开。"""
        import csv as _csv
        import io as _io
        if _ROLE.get() == "viewer":
            raise HTTPException(403, "只读账号不能导出审计")
        rows = store.recent_audit(limit=5000, actor=actor or None, action=action or None)
        buf = _io.StringIO()
        writer = _csv.writer(buf)
        writer.writerow(["时间", "操作人", "动作", "对象", "详情", "来源IP"])
        for r in rows.to_dict("records"):
            writer.writerow([r.get("at"), r.get("actor"), r.get("action"), r.get("target"), r.get("detail"), r.get("ip")])
        return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="audit-{date.today().isoformat()}.csv"'})

    @app.get("/healthz")
    def healthz(deep: int = 0):
        """探活：给 supervisor/monit 用。默认只做 SELECT 1（快、不占锁）；
        deep=1 才跑全库 quick_check（会持锁扫全库，别让外部随便打）。"""
        try:
            store.scalar("SELECT 1")
        except Exception as exc:                       # noqa: BLE001 - 探活就要吞掉异常并报 503
            return JSONResponse({"ok": False, "error": str(exc)[:120]}, status_code=503)
        body = {"ok": True, "latest": latest_date()}
        if deep:
            body["integrity"] = store.quick_check()
            body["ok"] = body["integrity"] == "ok"
        return JSONResponse(body, status_code=200 if body["ok"] else 503)

    _login_failures: Dict[str, list] = {}

    def _login_throttled(ip: str) -> bool:
        """登录失败限流：滑动窗口，防止把口令当密码字典撞。"""
        import time as _time
        now = _time.time()
        hits = [t for t in _login_failures.get(ip, []) if now - t < 300]
        _login_failures[ip] = hits
        return len(hits) >= 8

    def _note_login_failure(ip: str) -> None:
        import time as _time
        _login_failures.setdefault(ip, []).append(_time.time())

    @app.get("/login", response_class=HTMLResponse)
    def login_page(next: Optional[str] = None):
        if not auth.token and not auth.readonly and not auth.people:
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(LOGIN_HTML.replace("{{err}}", ""))

    @app.post("/login")
    def login_submit(request: Request, token: str = Form("")):
        ip = (request.client.host if request.client else "") or "unknown"
        if _login_throttled(ip):
            return HTMLResponse(LOGIN_HTML.replace("{{err}}", '<p class="err">失败次数过多，请 5 分钟后再试</p>'),
                                status_code=429)
        cookie = None
        for raw, digest in auth.user_tokens:
            if hmac.compare_digest(token, raw):
                cookie = digest
                break
        if cookie is None and auth.token and hmac.compare_digest(token, auth.token):
            cookie = auth.cookie
        elif cookie is None and auth.readonly and hmac.compare_digest(token, auth.readonly):
            cookie = auth.viewer_cookie
        if not cookie:
            _note_login_failure(ip)
            return HTMLResponse(LOGIN_HTML.replace("{{err}}", '<p class="err">口令不正确</p>'), status_code=401)
        _login_failures.pop(ip, None)                     # 登录成功清空该 IP 的失败记录
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie("pv_auth", cookie, httponly=True, samesite="lax", max_age=30 * 86400)
        return resp

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie("pv_auth")
        return resp

    # ------------------------------------------------------------------ 公共
    def render(name: str, **kw) -> HTMLResponse:
        kw.setdefault("role", _ROLE.get())
        kw.setdefault("actor", _actor.current_actor())
        kw.setdefault("now", datetime.now().strftime("%m-%d %H:%M"))
        kw.setdefault("stations", store.stations()[["station_id", "name"]].pipe(recs))
        kw.setdefault("latest", latest_date())
        kw.setdefault("pending_n", int(store.scalar(
            "SELECT COUNT(*) FROM suspects WHERE status IN ('open','reviewing') AND grade!='已备案'") or 0))
        kw.setdefault("draft_n", int(store.scalar("SELECT COUNT(*) FROM workorders WHERE status IN ('draft','reopened')") or 0))
        return HTMLResponse(env.get_template(name).render(**kw))

    def latest_date() -> Optional[str]:
        return store.scalar("SELECT MAX(date) FROM daily_features")

    def station_latest(station_id: str) -> Optional[str]:
        return store.scalar("SELECT MAX(f.date) FROM daily_features f JOIN strings s USING(string_id) "
                            "WHERE s.station_id=?", (station_id,))

    def review_queue(station=None, grades=None):
        return ReviewAgent.queue(store, station, grades, zero_current_a=settings.thresholds.zero_current_a)

    def report_json(d: str) -> Dict:
        if not d or not _DATE_RE.match(d):        # 只认 YYYY-MM-DD，防目录穿越与任意文件读
            return {}
        folder = (settings.reports_dir / d).resolve()
        if settings.reports_dir.resolve() not in folder.parents:
            return {}
        p = folder / "report.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    # ------------------------------------------------------------------ 看板
    @app.get("/", response_class=HTMLResponse)
    def index():
        """首页 = 看板目录 + 6 个摘要数字：不重复各看板的明细，只告诉人"去哪看"。"""
        d = latest_date()
        q = review_queue()
        by_grade = q["grade"].value_counts().to_dict() if not q.empty else {}
        pending = int(len(q))
        today_new = int(store.scalar("SELECT COUNT(*) FROM suspects WHERE date=?", (d,)) or 0) if d else 0
        prev_new = 0
        if d:
            prev_new = int(store.scalar("SELECT COUNT(*) FROM suspects WHERE date=?",
                                        ((date.fromisoformat(d) - timedelta(days=1)).isoformat(),)) or 0)
        open_cases = int(store.scalar(
            "SELECT COUNT(*) FROM suspects WHERE status IN ('open','reviewing','confirmed','dispatched')") or 0)
        lost_yuan = float(store.scalar("SELECT SUM(lost_yuan) FROM loss_ledger WHERE quantified=1") or 0)
        draft_wo = int(store.scalar("SELECT COUNT(*) FROM workorders WHERE status IN ('draft','reopened')") or 0)
        open_alerts = store.open_alert_problems()
        jobs = store.job_counts()
        health_last = store.scalar("SELECT MAX(run_date) FROM health_checks")
        doctor = {"ok": 0, "warn": 0, "fail": 0}
        if health_last:
            for r in store.query("SELECT status, COUNT(*) n FROM health_checks WHERE run_date=? GROUP BY status",
                                 (health_last,)).itertuples():
                doctor[str(r.status)] = int(r.n)
        n_stations = int(len(store.stations()))
        n_strings = int(store.scalar("SELECT COUNT(*) FROM strings") or 0)
        month = (d or date.today().isoformat())[:7]
        month_loss = float(store.scalar(
            "SELECT SUM(l.lost_yuan) FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE l.quantified=1 AND substr(l.date,1,7)=?", (month,)) or 0)
        events_today = int(store.scalar(
            "SELECT COUNT(*) FROM interval_events WHERE withdrawn=0 AND substr(opened_at,1,10)=?", (d,)) or 0) if d else 0
        interval_open = int(store.scalar(
            "SELECT COUNT(*) FROM interval_events WHERE withdrawn=0 AND state IN ('alarm','warning')") or 0)
        try:
            from ..health import _slo_check
            slo_status, slo_detail = _slo_check(settings, store)
        except Exception:
            slo_status, slo_detail = "ok", "未启用"
        report_dates = sorted((x.name for x in settings.reports_dir.iterdir() if (x / "report.json").exists()),
                              reverse=True) if settings.reports_dir.exists() else []
        gate = store.get_state("dispatch:gate") or {}
        def _active_jobs():
            rows = store.query("SELECT COUNT(*) n FROM jobs WHERE status IN ('pending','running')")
            return int(rows.iloc[0]["n"] or 0) if not rows.empty else 0

        boards = [
            {"title": "运行总览", "href": "/overview", "desc": "待修复/已挽回损失、在办案例、确认率、数据新鲜度",
             "value": open_cases, "unit": " 在办"},
            {"title": "组串热力图", "href": "/strings", "desc": "每格一串，颜色=当日偏差；可只看异常",
             "value": n_strings, "unit": " 串", "tone": "info"},
            {"title": "趋势看板", "href": "/trends", "desc": "近 30 天新增 vs 关闭、损失走势、6 个月案例",
             "value": today_new, "unit": " 今日"},
            {"title": "站点矩阵", "href": "/stations", "desc": "各站数据新鲜度、欠损、采集到位、卡单、确认率",
             "value": n_stations, "unit": " 站"},
            {"title": "闭环漏斗", "href": "/funnel", "desc": "发现→复核→派单→完工→复查，卡在哪一层",
             "value": pending, "unit": " 待复核"},
            {"title": "处置效率", "href": "/workload", "desc": "派发/修复时长、复查通过率、SLA 超时与自动升级",
             "value": draft_wo, "unit": " 待派"},
            {"title": "月度日历", "href": "/calendar", "desc": "哪几天在漏钱、哪几天案例集中",
             "value": round(month_loss), "unit": " 元"},
            {"title": "事件时间轴", "href": "/timeline", "desc": "当天 24h 周期事件的起止与持续时长",
             "value": events_today, "unit": " 件"},
            {"title": "周期事件", "href": "/intervals", "desc": "15 分钟事件明细、派发、回执与复测",
             "value": interval_open, "unit": " 在办"},
            {"title": "数据质量", "href": "/interval-quality", "desc": "采集完整率/冻结/多源不一致、待检修清单",
             "value": {"ok": "OK", "warn": "注意", "fail": "差"}.get(slo_status, slo_status), "unit": ""},
            {"title": "复核队列", "href": "/review", "desc": "异常待人工确认/驳回，支持批量与搜索",
             "value": pending, "unit": " 条"},
            {"title": "工单", "href": "/workorders", "desc": "草稿→派发→完工→复查，超期自动升级",
             "value": draft_wo, "unit": " 待确认"},
            {"title": "系统自检", "href": "/health", "desc": "每天 27 项自检、连续无失败天数、失败排名",
             "value": f"{doctor['ok']}✓{doctor['warn']}⚠{doctor['fail']}✖"},
            {"title": "运维看板", "href": "/ops", "desc": "作业队列、告警、操作、自检、最近巡检一屏",
             "value": f"{jobs.get('pending', 0)} 待跑", "unit": "",
             "tone": "bad" if jobs.get("failed") else ""},
            {"title": "自主运行", "href": "/autonomy", "desc": "派单门控、模型、调参、冷启动、置信校准",
             "value": gate.get("effective", "—")},
            {"title": "每日报告", "href": f"/report/{report_dates[0]}" if report_dates else "#",
             "desc": "当日巡检报告：嫌疑/损失/工单/交叉对比，可导出 Excel",
             "value": report_dates[0][5:] if report_dates else "—"},
        ]
        # 首页卡片按"定位 → 处置 → 系统"分组，避免 16 张卡平铺难扫读
        group_of = {
            "运行总览": "① 概览与定位", "组串热力图": "① 概览与定位", "趋势看板": "① 概览与定位",
            "站点矩阵": "① 概览与定位", "月度日历": "① 概览与定位", "事件时间轴": "① 概览与定位",
            "闭环漏斗": "② 处置与质量", "处置效率": "② 处置与质量", "复核队列": "② 处置与质量",
            "工单": "② 处置与质量", "周期事件": "② 处置与质量", "数据质量": "② 处置与质量",
            "系统自检": "③ 系统与报告", "运维看板": "③ 系统与报告", "自主运行": "③ 系统与报告",
            "每日报告": "③ 系统与报告",
        }
        for b in boards:
            b["group"] = group_of.get(b["title"], "")
        boards.sort(key=lambda b: b["group"])
        summary = {"new_today": today_new, "delta": today_new - prev_new,
                   "pending_review": pending, "open_cases": open_cases,
                   "lost_yuan": round(lost_yuan, 1), "draft_workorders": draft_wo,
                   "alerts": open_alerts, "grade_a": by_grade.get("A", 0)}
        status = (f"巡检日 {d or '—'} · 自检 {doctor['ok']}✓/{doctor['warn']}⚠/{doctor['fail']}✖ · "
                  f"作业 {_active_jobs()} 待跑 · 未处理告警 {open_alerts} · 采集 {slo_detail[:40]}")
        return render("index.html", date=d, summary=summary, boards=boards, status=status)

    # ------------------------------------------------------------------ 热力图 / 组串
    @app.get("/strings", response_class=HTMLResponse)
    def strings(station: Optional[str] = None, d: Optional[str] = None, only: str = ""):
        only_bad = only == "bad"
        explicit_date = d
        d = d or (station_latest(station) if station else latest_date())
        stations = store.stations().to_dict("records")
        if not d:
            return render("strings.html", heat=[], date=None, station=station or "", dates=[], only=only,
                          stations=stations)
        sids = [station] if station else [x["station_id"] for x in stations]
        heat = [station_heatmap(store, s, explicit_date or station_latest(s),
                                settings.thresholds.zero_current_a, only_bad=only_bad) for s in sids]
        dates = store.query("SELECT DISTINCT date FROM daily_features ORDER BY date DESC LIMIT 14")["date"].tolist()
        return render("strings.html", heat=heat, date=d, station=station or "", dates=dates, only=only,
                      stations=stations)

    @app.get("/string/{string_id}", response_class=HTMLResponse)
    def string_detail(string_id: str, d: Optional[str] = None):
        p = store.query("SELECT * FROM strings WHERE string_id=?", (string_id,))
        if p.empty:
            raise HTTPException(404, "组串不存在")
        prof = p.iloc[0].to_dict()
        d = d or store.scalar("SELECT MAX(date) FROM daily_features WHERE string_id=?", (string_id,)) or latest_date()
        b = store.query("SELECT * FROM baselines WHERE string_id=? AND date=?", (string_id, d))
        bl = b.iloc[0].to_dict() if not b.empty else {}
        case = store.query("SELECT s.*, v.cause ai_cause, v.confidence, v.action FROM suspects s LEFT JOIN verdicts v ON v.suspect_id=s.suspect_id "
                           "WHERE s.string_id=? ORDER BY s.date DESC", (string_id,))
        sig = store.query("SELECT * FROM signatures WHERE string_id=? ORDER BY date DESC LIMIT 10", (string_id,))
        chart = curve_chart(store, string_id, d, prof["inverter_id"])
        trend = trend_data(store, "string", string_id, d)
        events = store.query("SELECT * FROM events WHERE (scope='string' AND target_id=?) OR (scope='inverter' AND target_id=?) ORDER BY event_date DESC",
                             (string_id, prof["inverter_id"]))
        return render("string.html", prof=prof, bl=bl, date=d, cases=case.pipe(recs), sigs=sig.pipe(recs),
                      chart_svg=line_chart(chart["labels"], chart["series"], "", "A"),
                      trend_svg=bar_chart(trend["labels"], trend["dev"], trend["weather"], ""),
                      events=events.pipe(recs))

    # ------------------------------------------------------------------ 单站详情
    @app.get("/station/{station_id}", response_class=HTMLResponse)
    def station_page(station_id: str):
        st = store.query("SELECT * FROM stations WHERE station_id=?", (station_id,))
        if st.empty:
            raise HTTPException(404, "电站不存在")
        st = st.iloc[0].to_dict()
        strings = store.strings(station_id)
        inverters = store.inverters(station_id)
        latest = station_latest(station_id)
        ops = store.query(
            "SELECT rule_cause, COUNT(*) n FROM suspects WHERE station_id=? AND status IN "
            "('open','reviewing','confirmed','dispatched') AND grade!='已备案' GROUP BY rule_cause ORDER BY n DESC",
            (station_id,))
        active = store.query("SELECT inverter_id, COUNT(*) n FROM suspects WHERE station_id=? AND scope='string' "
                             "AND status IN ('open','reviewing','confirmed','dispatched') GROUP BY inverter_id",
                             (station_id,)).set_index("inverter_id")["n"].to_dict() if inverters.size else {}
        latest_ib = store.query(
            "SELECT b.inverter_id, b.inv_dev, b.weather_tag FROM inverter_baselines b JOIN inverters i USING(inverter_id) "
            "WHERE i.station_id=? AND b.date=(SELECT MAX(date) FROM inverter_baselines)", (station_id,))
        dev_by = {r.inverter_id: (r.inv_dev, r.weather_tag) for r in latest_ib.itertuples()}
        inv_rows = []
        for r in inverters.itertuples():
            d, w = dev_by.get(r.inverter_id, (None, None))
            inv_rows.append({"inverter_id": r.inverter_id,
                             "n": int((strings["inverter_id"] == r.inverter_id).sum()),
                             "cases": int(active.get(r.inverter_id, 0)),
                             "dev": None if d is None or pd.isna(d) else float(d), "weather": w})
        loss_rows = store.query(
            "SELECT l.date d, SUM(l.lost_yuan) v FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE s.station_id=? AND l.date>=? GROUP BY l.date ORDER BY l.date",
            (station_id, (date.today() - timedelta(days=30)).isoformat()))
        days = loss_rows["d"].tolist()
        chart_loss = line_chart([d[5:] for d in days], [{"label": "损失 元", "data": [round(float(v), 1) for v in loss_rows["v"]]}],
                                "每日未修复损失（元）", "元", label_every=5) if days else '<p class="empty">近 30 天没有损失记录</p>'
        chart_cause = hbar_chart([{"label": r.rule_cause, "value": int(r.n)} for r in ops.itertuples()],
                                 unit=" 个") if not ops.empty else '<p class="empty">没有在办案例</p>'
        # 站级 PR（性能比）：发电量 / (装机 × 面辐照)。没有辐照就明确说不可算，不硬画。
        pr_rows = store.query(
            "SELECT d.date, d.irradiance_kwh_m2 irr, "
            "       (SELECT SUM(f.day_energy_kwh) FROM daily_features f JOIN strings st ON st.string_id=f.string_id "
            "        WHERE st.station_id=? AND f.date=d.date) kwh "
            "FROM station_daily d WHERE d.station_id=? AND d.date>=? AND d.irradiance_kwh_m2>0 ORDER BY d.date",
            (station_id, station_id, (date.today() - timedelta(days=30)).isoformat()))
        cap = float(st.get("capacity_kwp") or 0)
        chart_pr = '<p class="empty">缺少装机容量或面辐照数据，无法计算 PR</p>'
        if not pr_rows.empty and cap > 0:
            pts = [(r.date, (r.kwh or 0) / (cap * float(r.irr))) for r in pr_rows.itertuples()]
            chart_pr = line_chart([d[5:] for d, _ in pts],
                                  [{"label": "PR %", "data": [round(v * 100, 1) for _, v in pts]}],
                                  "站级性能比 PR（%）", "%", label_every=5)
        kpi = {"lost_yuan": float(store.scalar(
            "SELECT SUM(l.lost_yuan) FROM loss_ledger l JOIN suspects s ON s.suspect_id=l.suspect_id "
            "WHERE s.station_id=? AND s.status IN ('open','reviewing','confirmed','dispatched')", (station_id,)) or 0),
            "open_cases": int(sum(active.values())), "strings": int(len(strings)), "inverters": int(len(inverters)),
            "latest": latest, "lag": (date.today() - date.fromisoformat(latest)).days if latest else None,
            "weather": WEATHER_CN.get((store.scalar(
                "SELECT weather_tag FROM station_daily WHERE station_id=? AND date=?", (station_id, latest)) or ""), "—")}
        cases = store.query(
            "SELECT suspect_id, string_id, inverter_id, grade, rule_cause, dev_today, date FROM suspects "
            "WHERE station_id=? AND status IN ('open','reviewing','confirmed','dispatched') "
            "ORDER BY CASE grade WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END, dev_today LIMIT 12", (station_id,))
        return render("station.html", st=st, kpi=kpi, chart_loss=chart_loss, chart_cause=chart_cause, chart_pr=chart_pr,
                      inverters=inv_rows, cases=cases.pipe(recs))

    # ------------------------------------------------------------------ 复核
    @app.get("/api/interval-points/{string_id}")
    def interval_points(string_id: str, day: date):
        sid = store.scalar("SELECT station_id FROM strings WHERE string_id=?", (string_id,))
        if not sid:
            raise HTTPException(404, "无此通道")
        frame = store.interval_evidence(sid, day, string_id)
        return {"station_id": sid, "day": str(day), "points": recs(frame)}

    @app.get("/review", response_class=HTMLResponse)
    def review_list(station: Optional[str] = None, grade: Optional[str] = None, page: int = 1,
                    per_page: int = 50, bulk: int = 0, q: str = ""):
        # 一次查询同时服务筛选与计数：queue() 内部要扫一遍全站"空输入"证据，调三次等于三倍代价
        needle = (q or "").strip()          # 先取搜索词：下面 q 会被复用成 DataFrame，别让 or 去判断 DataFrame 真假
        everything = review_queue(station or None)
        counts = everything["grade"].value_counts().to_dict() if not everything.empty else {}
        q = everything[everything["grade"] == grade] if grade and not everything.empty else everything
        if needle and not q.empty:
            hit = q["string_id"].fillna("").str.contains(needle, case=False, regex=False) | \
                  q["inverter_id"].fillna("").str.contains(needle, case=False, regex=False) | \
                  q["suspect_id"].fillna("").str.contains(needle, case=False, regex=False)
            q = q[hit]
        per_page = max(10, min(int(per_page or 50), 200))
        total = int(len(q))
        pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(int(page or 1), pages))
        q = q.iloc[(page - 1) * per_page: page * per_page]
        base = f"/review?station={station or ''}&grade={grade or ''}&q={needle}"
        return render("review.html", rows=q.pipe(recs), station=station or "", grade=grade or "",
                      counts=counts, causes=CAUSE_CHOICES, reasons=REJECT_REASONS, stats=ReviewAgent.stats(store),
                      page=page, pages=pages, total=total, base=base, bulk=bulk, q=needle)

    def _reviewer(request: Request, reviewer: str) -> str:
        """复核人留痕：默认填 "web" 时记来源（反代用户头或 IP），别再让所有记录都是同一个 "web"。"""
        if reviewer and reviewer != "web":
            return reviewer[:64]
        return (request.headers.get("x-forwarded-user") or request.headers.get("x-remote-user")
                or (request.client.host if request.client else "") or "web")[:64]

    @app.post("/review/batch")
    def review_batch(request: Request, action: str = Form(...), ids: List[str] = Form([]),
                     true_cause: str = Form(""), reason: str = Form("其他"), note: str = Form(""),
                     station: str = Form(""), grade: str = Form("")):
        """批量确认/驳回：51 条排队时一条条点太慢，但要逐条写标注（不是批量覆盖）。"""
        done = 0
        who = _reviewer(request, "web")
        for suspect_id in ids:
            if store.scalar("SELECT 1 FROM suspects WHERE suspect_id=?", (suspect_id,)) is None:
                continue
            try:
                if action == "confirm":
                    ReviewAgent.confirm(store, suspect_id, true_cause or None, who, note)
                else:
                    ReviewAgent.reject(store, suspect_id, reason, who, note)
                done += 1
            except KeyError:
                continue
        _actor.record(store, request, "review.batch" if len(ids) > 1 else "review.batch_one",
                      f"{action}:{len(ids)}", f"完成 {done} 条")
        back = f"/review?station={station}&grade={grade}&bulk={done}"
        return RedirectResponse(back, status_code=303)

    @app.post("/review/{suspect_id}/confirm")
    def review_confirm(request: Request, suspect_id: str, true_cause: str = Form(""), note: str = Form(""),
                       reviewer: str = Form("web"), back: str = Form("/review")):
        ReviewAgent.confirm(store, suspect_id, true_cause or None, _reviewer(request, reviewer), note)
        _actor.record(store, request, "review.confirm", suspect_id, f"原因={true_cause or '规则默认'}")
        return RedirectResponse(safe_next(back), status_code=303)

    @app.post("/review/{suspect_id}/reject")
    def review_reject(request: Request, suspect_id: str, reason: str = Form("其他"), note: str = Form(""),
                      reviewer: str = Form("web"), back: str = Form("/review")):
        ReviewAgent.reject(store, suspect_id, reason, _reviewer(request, reviewer), note)
        _actor.record(store, request, "review.reject", suspect_id, f"理由={reason}")
        return RedirectResponse(safe_next(back), status_code=303)

    @app.get("/suspect/{suspect_id}", response_class=HTMLResponse)
    def suspect_detail(suspect_id: str):
        s = store.query("SELECT s.*, v.cause ai_cause, v.confidence, v.action, v.explanation, v.model_version, v.proba_json "
                        "FROM suspects s LEFT JOIN verdicts v ON v.suspect_id=s.suspect_id WHERE s.suspect_id=?", (suspect_id,))
        if s.empty:
            raise HTTPException(404, "嫌疑不存在")
        s = s.iloc[0].to_dict()
        sig = json.loads(s.get("signature_json") or "{}")
        if s["scope"] == "inverter":
            chart = inverter_chart(store, s["inverter_id"], s["date"])
        else:
            chart = curve_chart(store, s["string_id"], s["date"], s["inverter_id"])
        trend = trend_data(store, s["scope"], s["string_id"] if s["scope"] == "string" else s["inverter_id"], s["date"])
        prof = {}
        if s["scope"] == "string":
            p = store.query("SELECT * FROM strings WHERE string_id=?", (s["string_id"],))
            prof = p.iloc[0].to_dict() if not p.empty else {}
        bl = store.query("SELECT * FROM baselines WHERE string_id=? AND date=?",
                         (s["string_id"], s["date"])) if s.get("string_id") else None
        bl = bl.iloc[0].to_dict() if bl is not None and not bl.empty else None
        reviews = store.query("SELECT * FROM reviews WHERE suspect_id=? ORDER BY reviewed_at DESC", (suspect_id,))
        loss = LossAgent.case_loss(store, suspect_id)
        wo = store.query("SELECT wo_id, status FROM workorders WHERE suspect_ids_json LIKE ?", (f"%{suspect_id}%",))
        # 上一条/下一条（按队列顺序）用于连续复核
        q = review_queue()["suspect_id"].tolist() if True else []
        nxt = q[q.index(suspect_id) + 1] if suspect_id in q and q.index(suspect_id) + 1 < len(q) else (q[0] if q and q[0] != suspect_id else None)
        from ..insights import case_advice
        advice = case_advice(store, settings, suspect_id)
        from ..llm import narrative
        try:
            analysis = narrative(settings, store, suspect_id)
        except Exception as e:      # 助手失败不影响复核页
            analysis = {"text": f"分析暂不可用：{e}", "source": "error"}
        qa = store.query("SELECT note, reviewed_at FROM reviews WHERE suspect_id=? AND decision='note' ORDER BY reviewed_at DESC LIMIT 5", (suspect_id,))
        return render("suspect.html", s=s, sig=sig, chart_svg=line_chart(chart["labels"], chart["series"], "", "A"),
                      trend_svg=bar_chart(trend["labels"], trend["dev"], trend["weather"], ""),
                      prof=prof, reviews=reviews[reviews["decision"] != "note"].pipe(recs) if not reviews.empty else [], loss=loss,
                      causes=CAUSE_CHOICES, reasons=REJECT_REASONS,
                      proba=json.loads(s.get("proba_json") or "{}"), wo=wo.pipe(recs), next_id=nxt, analysis=analysis,
                      qa=qa.pipe(recs), advice=advice, bl=bl)

    @app.post("/suspect/{suspect_id}/ask")
    def suspect_ask(request: Request, suspect_id: str, question: str = Form(...)):
        from ..llm import ask
        ask(settings, store, suspect_id, question.strip()[:300])
        _actor.record(store, request, "suspect.ask", suspect_id, question.strip()[:120])
        return RedirectResponse(f"/suspect/{suspect_id}", status_code=303)

    # ------------------------------------------------------------------ 工单
    @app.get("/workorders", response_class=HTMLResponse)
    def workorders(status: Optional[str] = None, page: int = 1, per_page: int = 50, q: str = ""):
        sql, params = "SELECT * FROM workorders", []
        needle = (q or "").strip()
        clauses, params_where = [], []
        if status:
            clauses.append("status=?")
            params_where.append(status)
        if needle:
            clauses.append("(wo_id LIKE ? OR station_id LIKE ? OR roof_area LIKE ? OR cause LIKE ? OR symptom LIKE ?)")
            params_where.extend([f"%{needle}%"] * 5)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        params = params_where
        sql += " ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'reopened' THEN 1 WHEN 'sent' THEN 2 WHEN 'done' THEN 3 ELSE 4 END, priority DESC"
        df = store.query(sql, params)
        counts = store.query("SELECT status, COUNT(*) n FROM workorders GROUP BY status")
        per_page = max(10, min(int(per_page or 50), 200))
        total = int(len(df))
        pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(int(page or 1), pages))
        df = df.iloc[(page - 1) * per_page: page * per_page]
        return render("workorders.html", rows=df.pipe(recs), status=status or "",
                      counts=counts.set_index("status")["n"].to_dict() if not counts.empty else {},
                      page=page, pages=pages, total=total, q=needle,
                      base=f"/workorders?status={status or ''}&q={needle}")

    @app.get("/workorder/{wo_id}", response_class=HTMLResponse)
    def workorder_detail(wo_id: str):
        wo = store.query("SELECT * FROM workorders WHERE wo_id=?", (wo_id,))
        if wo.empty:
            raise HTTPException(404)
        wo = wo.iloc[0].to_dict()
        return render("workorder.html", wo=wo, body_html=md_to_html(WorkOrderAgent.render(store, wo)),
                      suspect_ids=json.loads(wo["suspect_ids_json"]), checklist=json.loads(wo["checklist_json"] or "[]"),
                      recheck_days=settings.dispatch.recheck_clear_days)

    @app.post("/workorder/{wo_id}/send")
    def workorder_send(wo_id: str, request: Request):
        from ..clock import today as _today
        ctx = AgentContext(settings=settings, store=store, run_date=_today())
        try:
            WorkOrderAgent().send(ctx, wo_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _actor.record(store, request, "workorder.send", wo_id)
        return RedirectResponse(f"/workorder/{wo_id}", status_code=303)

    @app.post("/workorder/{wo_id}/close")
    def workorder_close(request: Request, wo_id: str, field_cause: str = Form(...), field_action: str = Form("维修"),
                        note: str = Form(""), done_date: str = Form("")):
        chosen = None
        if done_date:
            chosen = date.fromisoformat(done_date)
            today = date.today()
            if chosen > today:            # 未来日期会把基线分段切到未来，后续偏差全错
                raise HTTPException(422, "完成日期不能晚于今天")
            chosen = min(chosen, today)
        WorkOrderAgent.close(store, wo_id, field_cause, field_action, note,
                             done_date=chosen, recheck_clear_days=settings.dispatch.recheck_clear_days)
        _actor.record(store, request, "workorder.close", wo_id, f"{field_cause}/{field_action}")
        return RedirectResponse(f"/workorder/{wo_id}", status_code=303)

    # ------------------------------------------------------------------ 报告
    @app.get("/interval-reports", response_class=HTMLResponse)
    def interval_reports(period: str = "day", end: Optional[date] = None):
        if period not in ("day", "week", "month"):
            raise HTTPException(422, "请选择日、周或月")
        history = store.query("SELECT end_day FROM interval_bulletins WHERE period=? ORDER BY end_day DESC LIMIT 400", (period,))
        stamp = str(end) if end else (history.end_day.iloc[0] if not history.empty else None)
        row = store.query("SELECT * FROM interval_bulletins WHERE period=? AND end_day=?", (period,stamp))
        record = recs(row)[0] if len(row) else {}
        return render("interval_reports.html", kind=period, dates=history.end_day.tolist(), report=record,
                      rows=json.loads(record["payload_json"]) if record else [])

    def _workorder_rows(status: str, needle: str):
        sql, args = "SELECT * FROM workorders", []
        clauses = []
        if status:
            clauses.append("status=?")
            args.append(status)
        if needle:
            clauses.append("(wo_id LIKE ? OR station_id LIKE ? OR roof_area LIKE ? OR cause LIKE ? OR symptom LIKE ?)")
            args.extend([f"%{needle}%"] * 5)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += (" ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'reopened' THEN 1 WHEN 'sent' THEN 2 "
                "WHEN 'done' THEN 3 ELSE 4 END, priority DESC")
        return store.query(sql, args)

    @app.get("/workorders.csv")
    def workorders_csv(status: str = "", q: str = ""):
        """导出当前筛选的工单（Excel 可直接打开：UTF-8 BOM + 逗号分隔）。"""
        import csv as _csv
        import io as _io
        rows = _workorder_rows(status, (q or "").strip())
        buf = _io.StringIO()
        writer = _csv.writer(buf)
        writer.writerow(["工单", "电站", "区域", "原因", "状态", "优先级", "日损失(kWh)", "累计损失(元)",
                         "创建", "派发", "完工", "现场原因", "处理动作"])
        for r in rows.itertuples():
            writer.writerow([r.wo_id, r.station_id, r.roof_area, r.cause, r.status, r.priority,
                             r.loss_kwh_per_day, r.loss_yuan_total, r.created_at, r.sent_at, r.closed_at,
                             getattr(r, "field_cause", ""), getattr(r, "field_action", "")])
        name = f"workorders-{date.today().isoformat()}.csv"
        return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/reports", response_class=HTMLResponse)
    def reports():
        dates = sorted([p.name for p in settings.reports_dir.iterdir() if (p / "report.json").exists()], reverse=True) if settings.reports_dir.exists() else []
        return RedirectResponse(f"/report/{dates[0]}", status_code=303) if dates else render("report.html", r={}, dates=[], date=None)

    @app.get("/review.csv")
    def review_csv(station: str = "", grade: str = "", q: str = ""):
        """导出复核队列（当前筛选条件），给周会用。"""
        import csv as _csv
        import io as _io
        everything = review_queue(station or None)
        frame = everything[everything["grade"] == grade] if grade and not everything.empty else everything
        needle = (q or "").strip()
        if needle and not frame.empty:
            hit = frame["string_id"].fillna("").str.contains(needle, case=False, regex=False) | \
                  frame["inverter_id"].fillna("").str.contains(needle, case=False, regex=False) | \
                  frame["suspect_id"].fillna("").str.contains(needle, case=False, regex=False)
            frame = frame[hit]
        buf = _io.StringIO()
        writer = _csv.writer(buf)
        writer.writerow(["案例编号", "电站", "对象", "分级", "规则原因", "AI原因", "偏差(%)", "持续天数", "首报", "状态"])
        for r in frame.to_dict("records"):
            dev = r.get("dev_today")
            writer.writerow([r.get("suspect_id"), r.get("station_id"), r.get("string_id") or r.get("inverter_id"),
                             r.get("grade"), r.get("rule_cause"), r.get("ai_cause"),
                             round(float(dev) * 100, 2) if dev is not None and pd.notna(dev) else "",
                             r.get("persist_days"), r.get("date"), r.get("status")])
        name = f"review-{date.today().isoformat()}.csv"
        return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/report/{d}.xlsx")
    def report_xlsx(d: str):
        from ..report_xlsx import build_report_xlsx
        r = report_json(d)
        if not r:
            raise HTTPException(404, "无该日报告")
        content = build_report_xlsx(r, date=d)
        return Response(content,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="pvdiag-{d}.xlsx"'})

    @app.get("/report/{d}", response_class=HTMLResponse)
    def report(d: str):
        r = report_json(d)
        if not r:
            raise HTTPException(404, "无该日报告")
        dates = sorted([p.name for p in settings.reports_dir.iterdir() if (p / "report.json").exists()], reverse=True)
        # 与上一份报告对比：管理者最关心"今天比昨天多了什么/少了什么"
        prev_day = next((x for x in dates if x < d), None)
        diff = report_diff(r, report_json(prev_day)) if prev_day else []
        # 告警按"来源"归并：报告里不该出现 30 条同一采集失败的刷屏，只留每类最新一条 + 条数
        grouped = {}
        for a in (r.get("alerts") or []):
            key = str(a.get("source") or "其他")
            item = grouped.setdefault(key, {"source": key, "n": 0, "message": "", "level": a.get("level", "")})
            item["n"] += 1
            if not item["message"]:
                item["message"] = a.get("message") or ""
        alert_summary = sorted(grouped.values(), key=lambda x: -x["n"])[:8]
        return render("report.html", r=r, dates=dates[:30], date=d, diff=diff, prev_day=prev_day,
                      alert_summary=alert_summary, alert_total=len(r.get("alerts") or []))

    # ------------------------------------------------------------------ 自主运行
    @app.get("/autonomy", response_class=HTMLResponse)
    def autonomy():
        from ..agents.tuning import TuningAgent, apply_overrides
        eff = apply_overrides(settings, store)
        gate = store.get_state("dispatch:gate") or {"effective": "draft", "streak": 0}
        changes = store.query("SELECT run_date, param, old_value, new_value, status, reason FROM param_changes ORDER BY change_id DESC LIMIT 30")
        models = store.query("SELECT model_version, trained_at, n_labels, active, status, metrics_json FROM model_registry ORDER BY trained_at DESC LIMIT 10")
        if not models.empty:
            def _exam(m):
                ex = (json.loads(m or "{}").get("exam") or {})
                f = lambda d: (f"{d['accuracy']:.0%}" if d and d.get("accuracy") is not None else "—")
                return f"{f(ex.get('challenger'))} / {f(ex.get('rule_proxy'))} / {f(ex.get('incumbent'))}"
            models["exam"] = models["metrics_json"].map(_exam)
        hd = store.scalar("SELECT MAX(run_date) FROM health_checks")
        health = store.query("SELECT name, status, detail FROM health_checks WHERE run_date=? ORDER BY check_id", (hd,)) if hd else pd.DataFrame()
        ingest = [{"station_id": st, "last": (store.available_dates("string", st) or [None])[-1],
                   "failures": int(store.get_state(f"ingest:{st}:failures", 0) or 0)} for st in store.stations()["station_id"]]
        pushed = store.query("SELECT run_date, message FROM alerts WHERE source='notify' ORDER BY alert_id DESC LIMIT 10")
        latest_rep = report_json(latest_date() or "") if latest_date() else {}
        n_labels = int(store.scalar("SELECT COUNT(DISTINCT suspect_id) FROM reviews WHERE decision IN ('confirm','modify','reject')") or 0)
        from ..insights import cold_start_summary, confidence_calibration
        try:
            calib = confidence_calibration(store)
        except Exception:
            calib = {}
        try:
            cold = cold_start_summary(store, eff)
        except Exception:
            cold = {}
        return render("autonomy.html", cfg_mode=settings.dispatch.mode, gate=gate, open_days=settings.dispatch.gate_open_streak_days,
                      autotune=settings.autotune, current=TuningAgent.current_params(eff),
                      overrides=store.query("SELECT param FROM param_overrides").pipe(recs),
                      tuning_decision=(latest_rep.get("tuning") or {}).get("decision"), changes=changes.pipe(recs),
                      models=models.pipe(recs) if not models.empty else [], live=store.get_state("model:live_agreement"),
                      n_labels=n_labels, min_labels=settings.confidence.min_labels_for_ml, health=health.pipe(recs) if not health.empty else [],
                      health_date=hd, ingest=ingest, pushed=pushed.pipe(recs), calib=calib, cold=cold)

    # ------------------------------------------------------------------ JSON API
    @app.get("/api/metrics")
    def api_metrics():
        """Prometheus 文本格式指标：给监控系统抓（受口令保护，公网部署时反代可只放行本机）。"""
        lines = ["# HELP pvdiag_suspects 按分级的在办案例数", "# TYPE pvdiag_suspects gauge"]
        row = store.query("SELECT grade, COUNT(*) n FROM suspects WHERE status IN ('open','reviewing') GROUP BY grade")
        for r in row.itertuples():
            lines.append(f'pvdiag_suspects{{grade="{r.grade}"}} {int(r.n)}')
        lines += ["# HELP pvdiag_workorders 按状态的工单数", "# TYPE pvdiag_workorders gauge"]
        row = store.query("SELECT status, COUNT(*) n FROM workorders GROUP BY status")
        for r in row.itertuples():
            lines.append(f'pvdiag_workorders{{status="{r.status}"}} {int(r.n)}')
        lost = float(store.scalar("SELECT SUM(lost_yuan) FROM loss_ledger WHERE quantified=1") or 0)
        lines += ["# HELP pvdiag_loss_yuan 累计未修复损失（元）", "# TYPE pvdiag_loss_yuan gauge",
                  f"pvdiag_loss_yuan {lost:.1f}"]
        alerts = store.open_alert_problems()
        lines += ["# HELP pvdiag_open_alerts 未处理告警数", "# TYPE pvdiag_open_alerts gauge",
                  f"pvdiag_open_alerts {alerts}"]
        counts = store.job_counts()
        lines += ["# HELP pvdiag_jobs 作业队列状态计数", "# TYPE pvdiag_jobs gauge"]
        for status_name in ("pending", "running", "done", "failed"):
            lines.append(f'pvdiag_jobs{{status="{status_name}"}} {int(counts.get(status_name, 0))}')
        # 自检指标读最近一次落库结果（不在这里重跑全量检查：抓取应廉价、可高频）
        last_health = store.scalar("SELECT MAX(run_date) FROM health_checks")
        if last_health:
            rows = store.query("SELECT status, COUNT(*) n FROM health_checks WHERE run_date=? GROUP BY status",
                               (last_health,))
            rec = {r.status: int(r.n) for r in rows.itertuples()}
            lines += ["# HELP pvdiag_doctor 自检项数（按状态）", "# TYPE pvdiag_doctor gauge"]
            for status_name in ("ok", "warn", "fail"):
                lines.append(f'pvdiag_doctor{{status="{status_name}"}} {rec.get(status_name, 0)}')
        return PlainTextResponse("\n".join(lines) + "\n",
                                 media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/api/queue")
    def api_queue(station: Optional[str] = None):
        return JSONResponse(json.loads(review_queue(station).to_json(orient="records", force_ascii=False)))

    @app.get("/api/report/{d}")
    def api_report(d: str):
        r = report_json(d)
        if not r:
            raise HTTPException(404)
        return JSONResponse(r)

    @app.get("/api/heatmap/{station_id}")
    def api_heatmap(station_id: str, d: Optional[str] = None):
        return JSONResponse(station_heatmap(store, station_id, d or station_latest(station_id), settings.thresholds.zero_current_a) | {"svg": None})

    @app.get("/api/string/{string_id}/chart")
    def api_chart(string_id: str, d: Optional[str] = None):
        p = store.query("SELECT inverter_id FROM strings WHERE string_id=?", (string_id,))
        if p.empty:
            raise HTTPException(404)
        return JSONResponse(curve_chart(store, string_id, d or latest_date(), p["inverter_id"].iloc[0]))

    app.include_router(overview_router(store, settings, render))
    app.include_router(boards_router(store, settings, render))
    app.include_router(interval_router(store, settings, render))
    app.include_router(quality_router(store, settings, render))
    return app


# ---------------------------------------------------------------------- 数据组装
def report_diff(cur: Dict, prev: Dict) -> List[Dict]:
    """两份日报的关键指标对比（纯函数，方便单测；页面渲染依赖完整 report 结构）。"""
    if not cur or not prev:
        return []

    def g(rep, path, default=0):
        node = rep
        for key in path:
            node = (node or {}).get(key, default) if isinstance(node, dict) else default
        return node if node is not None else default

    def drafts(rep):
        return len([w for w in (rep.get("workorders") or []) if w.get("status") in ("draft", "reopened")])

    pairs = [
        ("嫌疑总数", len(cur.get("suspects") or []), len(prev.get("suspects") or [])),
        ("待修复损失（元）", g(cur, ("loss", "totals", "lost_yuan")), g(prev, ("loss", "totals", "lost_yuan"))),
        ("待复核", g(cur, ("agents", "review", "metrics", "pending_total")),
         g(prev, ("agents", "review", "metrics", "pending_total"))),
        ("草稿工单", drafts(cur), drafts(prev)),
    ]
    out = []
    for label, now, before in pairs:
        try:
            delta = round(float(now) - float(before), 1)
        except (TypeError, ValueError):
            continue
        if delta:
            out.append({"label": label, "now": now, "prev": before, "delta": delta})
    return out


def alert_groups(store, limit: int = 8):
    """把未处理告警按"同源同类"折叠：消息里的数字归一（14 天→# 天），同一类只显示一条并带次数。

    不加这一步，看板会被"数据时延 14 天 / 15 天 / 16 天"刷屏，真正的新问题反而看不见。
    """
    rows = store.query("SELECT run_date, level, source, message FROM alerts WHERE resolved=0 "
                       "ORDER BY alert_id DESC LIMIT 200")
    if rows.empty:
        return rows
    groups = {}
    for r in rows.itertuples(index=False):
        key = (r.source, re.sub(r"\d+", "#", str(r.message))[:120])
        if key in groups:
            groups[key]["count"] += 1
            groups[key]["oldest"] = min(groups[key]["oldest"], str(r.run_date))
        else:
            groups[key] = {"run_date": r.run_date, "level": r.level, "source": r.source,
                           "message": r.message, "count": 1, "oldest": str(r.run_date)}
    ordered = sorted(groups.values(), key=lambda g: ({"error": 0, "warn": 1}.get(g["level"], 2), -g["count"]))
    return pd.DataFrame(ordered[:limit])


def _isnan(x) -> bool:
    return x is None or (isinstance(x, float) and np.isnan(x))


def recs(df: pd.DataFrame) -> List[Dict]:
    """DataFrame → 字典列表，NaN 统一转 None（模板里 `or` 判断才正确）"""
    if df is None or df.empty:
        return []
    return df.astype(object).where(pd.notna(df), None).to_dict("records")


def station_heatmap(store: Store, station_id: str, d: Optional[str], zero_current_a: float = 0.5,
                    only_bad: bool = False) -> Dict:
    prof = store.strings(station_id)
    unused = input_evidence(store, station_id, date.fromisoformat(d), zero_current_a)[0] if d else set()
    prof = prof[~prof["string_id"].isin(unused)]
    inv = store.inverters(station_id)
    bl = store.baselines(station_id, d, d).set_index("string_id") if d else pd.DataFrame()
    ft = store.query("SELECT string_id, zero_all_day, stuck FROM daily_features WHERE date=?", (d,)).set_index("string_id") if d else pd.DataFrame()
    active = store.query("SELECT string_id, grade, rule_cause FROM suspects WHERE station_id=? AND status IN ('open','reviewing','confirmed','dispatched') "
                         "AND scope='string'", (station_id,)).set_index("string_id") if True else pd.DataFrame()
    inv_cases = store.query("SELECT inverter_id, grade, rule_cause FROM suspects WHERE station_id=? AND scope='inverter' AND status IN ('open','reviewing','confirmed','dispatched')",
                            (station_id,)).set_index("inverter_id")
    rows, max_pv, n_cases, n_dead = [], 1, 0, 0
    for r in inv.itertuples():
        cells: Dict[int, Dict] = {}
        for s in prof[prof["inverter_id"] == r.inverter_id].itertuples():
            pv = int(s.pv_index) if pd.notna(s.pv_index) else len(cells) + 1
            max_pv = max(max_pv, pv)
            dev = float(bl.loc[s.string_id, "dev_today"]) if (not bl.empty and s.string_id in bl.index and pd.notna(bl.loc[s.string_id, "dev_today"])) else None
            zero = bool(ft.loc[s.string_id, "zero_all_day"]) if (not ft.empty and s.string_id in ft.index) else False
            nodata = ft.empty or s.string_id not in ft.index
            grade = cause = None
            if not active.empty and s.string_id in active.index:
                # 同一串可能有多条在办案例（历史数据/并发遗留）：.loc 会返回 DataFrame，
                # 直接解包给 svgchart 会 ValueError（Series 真值歧义）把整个看板打挂。
                hit = active.loc[[s.string_id]]
                if len(hit) > 1:
                    hit = hit.assign(_sev=hit["grade"].map({"A": 0, "B": 1, "C": 2, "D": 3, "E": 4}).fillna(9))                              .sort_values("_sev").head(1)
                grade, cause = hit["grade"].iloc[0], hit["rule_cause"].iloc[0]
                n_cases += 1
            n_dead += int(zero)
            abnormal = bool(grade) or zero or bool(nodata) or (dev is not None and dev <= -0.03)
            if only_bad and not abnormal:
                continue                      # 手机端"只看异常"：正常串不画，一屏能看清问题串
            cells[pv] = {"string_id": s.string_id, "dev": dev, "zero": zero, "nodata": nodata, "grade": grade, "cause": cause}
        name = r.name or r.inverter_id
        if not inv_cases.empty and r.inverter_id in inv_cases.index:
            name = f"⚠ {name}"
        rows.append({"inverter_id": r.inverter_id, "name": name.replace(f"{station_id}-", ""), "cells": cells})
    weather = store.query("SELECT weather_tag, noon_power, peak_ref FROM station_daily WHERE station_id=? AND date=?", (station_id, d)) if d else pd.DataFrame()
    st = store.query("SELECT name, capacity_kwp FROM stations WHERE station_id=?", (station_id,))
    return {"station_id": station_id, "sample_date": d, "name": (st["name"].iloc[0] if not st.empty else station_id) or station_id,
            "capacity_kwp": float(st["capacity_kwp"].iloc[0]) if not st.empty and pd.notna(st["capacity_kwp"].iloc[0]) else None,
            "weather": weather.iloc[0].to_dict() if not weather.empty else {}, "n_strings": int(len(prof)), "n_cases": n_cases,
            "n_sampled": int(prof["string_id"].isin(ft.index).sum()),
            "n_cold": int(bl.loc[bl.index.isin(prof["string_id"]), "cold_start"].sum()) if not bl.empty else 0,
            "n_baselined": int(prof["string_id"].isin(bl.index).sum()), "n_unused": len(unused), "n_dead": n_dead, "svg": heatmap(rows, max_pv, sparse=only_bad), "inverters": [{"inverter_id": x["inverter_id"], "n": len(x["cells"])} for x in rows]}


def curve_chart(store: Store, sid: str, d: str, inverter_id: str) -> Dict:
    labels = [slot_label(i) for i in range(48)]
    me = store.query("SELECT i_profile_json FROM daily_features WHERE string_id=? AND date=?", (sid, d))
    bl = store.query("SELECT group_key, group_level FROM baselines WHERE string_id=? AND date=?", (sid, d))
    peers = pd.DataFrame()
    if not bl.empty:
        key, level = bl["group_key"].iloc[0], bl["group_level"].iloc[0]
        peers = store.query(
            "SELECT f.i_profile_json FROM daily_features f JOIN strings p ON p.string_id=f.string_id WHERE f.date=? AND f.string_id!=? "
            "AND f.zero_all_day=0 AND f.stuck=0 AND " + ("p.group_key=?" if level == "group" else "p.inverter_id=?"),
            (d, sid, key if level == "group" else inverter_id))
    mine = json.loads(me["i_profile_json"].iloc[0]) if not me.empty else [None] * 48
    gmed = [None] * 48
    if len(peers) >= 2:
        M = np.array([[np.nan if v is None else v for v in json.loads(x)] for x in peers["i_profile_json"]], dtype=float)
        med = np.nanmedian(M, axis=0)
        gmed = [None if np.isnan(v) else round(float(v), 3) for v in med]
    return {"labels": labels, "series": [{"label": sid, "data": mine}, {"label": "群组中位", "data": gmed}],
            "title": f"{d} 半小时平均电流（A）"}


def inverter_chart(store: Store, inverter_id: str, d: str) -> Dict:
    rows = store.query("SELECT f.string_id, f.i_profile_json FROM daily_features f JOIN strings p ON p.string_id=f.string_id "
                       "WHERE p.inverter_id=? AND f.date=?", (inverter_id, d))
    series = [{"label": r.string_id.rsplit("-", 1)[-1], "data": json.loads(r.i_profile_json)} for r in rows.itertuples()]
    return {"labels": [slot_label(i) for i in range(48)], "series": series, "title": f"{inverter_id} 各串电流 {d}"}


def trend_data(store: Store, scope: str, target: str, d: str) -> Dict:
    start = (date.fromisoformat(d) - timedelta(days=45)).isoformat()
    if scope == "inverter":
        b = store.query("SELECT date, inv_dev dev, weather_tag FROM inverter_baselines WHERE inverter_id=? AND date BETWEEN ? AND ? ORDER BY date",
                        (target, start, d))
    else:
        b = store.query("SELECT date, dev_today dev, weather_tag FROM baselines WHERE string_id=? AND date BETWEEN ? AND ? ORDER BY date",
                        (target, start, d))
    return {"labels": b["date"].tolist(), "dev": [None if pd.isna(v) else round(float(v) * 100, 2) for v in b["dev"]],
            "weather": b["weather_tag"].tolist()}


def md_to_html(md: str) -> str:
    """极简 Markdown → HTML（只覆盖工单文本用到的语法：## 标题、**粗体**、- 列表、1. 列表、段落）"""
    out, in_ul, in_ol = [], False, False

    def close():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def inline(t: str) -> str:
        t = html.escape(t)
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)

    for line in md.splitlines():
        s = line.strip()
        if not s:
            close()
            continue
        if s.startswith("## "):
            close()
            out.append(f"<h3>{inline(s[3:])}</h3>")
        elif s.startswith("- "):
            if not in_ul:
                close()
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{inline(s[2:])}</li>")
        elif re.match(r"^\d+\. ", s):
            if not in_ol:
                close()
                out.append("<ol>")
                in_ol = True
            item = re.sub(r"^\d+\. ", "", s)          # Python 3.11 的 f-string 表达式里不能带反斜杠
            out.append(f"<li>{inline(item)}</li>")
        else:
            close()
            out.append(f"<p>{inline(s)}</p>")
    close()
    return "\n".join(out)
