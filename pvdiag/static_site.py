"""把控制台导出成静态站点，用于 GitHub Pages 公网演示 / 手机预览。

服务端渲染的页面（内联 CSS、服务端 SVG）可以整页导出；需要取舍的是：
- 内部链接改成相对路径（静态站没有 /review 这种路由）
- 带查询参数的链接（筛选）退化为页面本身
- 页面上的写操作按钮在静态站里没有意义，直接隐藏
- 真实电站名/编号做脱敏（公网可访问）
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import warnings

with warnings.catch_warnings():
    # 导出只用到 TestClient 的同步调用；这条 Deprecation 提示会污染 sync_demo.log，导入时静音
    warnings.filterwarnings("ignore", message=r".*httpx.*starlette\.testclient.*")
    from fastapi.testclient import TestClient

from .clock import now as _now
from .config import Settings
from .storage import Store
from .web.app import create_app

BANNER = (
    '<div class="demo-banner" style="margin:0 0 var(--sp-5);padding:var(--sp-3) var(--sp-5);'
    'border:1px solid var(--line);border-radius:var(--r-md);background:var(--panel2);font-size:var(--fs-sm);color:var(--muted)">'
    '{note} · 生成于 {ts}</div>'
)
NOTE_MASKED = "静态快照：交互按钮不可用，数据已脱敏，每 30 分钟自动更新"
NOTE_REAL = "静态快照（真实电站实时数据）：交互按钮不可用，每 30 分钟自动更新"
DEMO_CSS = """
.demo-banner{position:relative}
form{display:none!important}
"""


def _routes(settings: Settings) -> List[Tuple[str, str]]:
    """(后台路径, 静态文件名) 列表；顺序决定导航映射。"""
    routes = [
        ("/", "index.html"),
        ("/overview", "overview.html"),
        ("/strings", "strings.html"),
        ("/calendar", "calendar.html"),
        ("/timeline", "timeline.html"),
        ("/funnel", "funnel.html"),
        ("/review", "review.html"),
        ("/workorders", "workorders.html"),
        ("/intervals", "intervals.html"),
        ("/interval-quality", "interval-quality.html"),
        ("/stations", "stations.html"),
        ("/monthly", "monthly.html"),
        ("/trends", "trends.html"),
        ("/workload", "workload.html"),
        ("/autonomy", "autonomy.html"),
        ("/health", "health.html"),
        # 完整版：运维、审计、账户也导出（账户页口令是脱敏的；页面写操作在静态站不可用）
        ("/ops", "ops.html"),
        ("/audit", "audit.html"),
        ("/admin/users", "users.html"),
    ]
    store = Store(settings.db_path, settings.samples_dir)
    try:
        stations = store.query("SELECT station_id FROM stations ORDER BY station_id")["station_id"].tolist()
        reports = sorted((p.name for p in settings.reports_dir.iterdir() if (p / "report.json").exists()), reverse=True) \
            if settings.reports_dir.exists() else []
    finally:
        store.close()
    for i, sid in enumerate(stations):
        routes.append((f"/station/{sid}", f"station-{i + 1}.html"))
    if reports:
        routes.append((f"/report/{reports[0]}", "report.html"))
    return routes


def _link_map(routes: List[Tuple[str, str]]) -> Dict[str, str]:
    mapping = {path: name for path, name in routes}
    # 没有日报可导出时，导航里的"每日报告"要退化成 #，否则演示站会出现死链
    mapping["/reports"] = "report.html" if any(name == "report.html" for _, name in routes) else "#"
    mapping["/login"] = "#"
    return mapping


def _anonymize(html: str, settings: Settings) -> str:
    store = Store(settings.db_path, settings.samples_dir)
    try:
        rows = store.query("SELECT station_id, name FROM stations ORDER BY station_id").to_dict("records")
    finally:
        store.close()
    for i, row in enumerate(rows, 1):
        sid = str(row["station_id"])
        html = html.replace(sid, f"DEMO-{i}")
        name = str(row.get("name") or "")
        if name and name != sid:
            html = html.replace(name, f"示例电站 {i}")
    # 组串编号里的电站前缀（可能已被替换）
    return html


def _rewrite_links(html: str, mapping: Dict[str, str]) -> str:
    def repl(match: re.Match) -> str:
        attr, url = match.group(1), match.group(2)
        path = url.split("?", 1)[0].split("#", 1)[0]
        target = mapping.get(path) or mapping.get(path.rstrip("/")) or "#"
        return f'{attr}="{target}"'

    html = re.sub(r'(href|action)="([^"]*)"', lambda m: repl(m) if m.group(2).startswith("/") else m.group(0), html)
    # 静态站里没有后端处理表单
    html = html.replace("<body ", f'<body data-demo="1" ', 1) if "<body " in html else html
    return html


def export_site(settings: Settings, out_dir: Path, *, anonymize: bool = True) -> Dict[str, object]:
    out_dir = Path(out_dir)
    if out_dir.exists():
        for child in out_dir.iterdir():
            if child.is_file():
                child.unlink()
            else:
                import shutil
                shutil.rmtree(child)
    out_dir.mkdir(parents=True, exist_ok=True)

    client = TestClient(create_app(settings))
    # 配了按人账户时，运维/审计/账户页需要登录：用第一个管理员账户登进去再导出，
    # 否则导出的会是登录页（看起来"页面存在"，实际是空的）。
    users = getattr(getattr(settings, "web", None), "users", None) or []
    admin = next((u for u in users if (getattr(u, "role", "") or (u.get("role") if isinstance(u, dict) else "")) == "admin"),
                 users[0] if users else None)
    if admin is not None:
        token = getattr(admin, "token", None) or (admin.get("token") if isinstance(admin, dict) else "")
        if token:
            client.post("/login", data={"token": token}, follow_redirects=False)
    routes = _routes(settings)
    mapping = _link_map(routes)
    ts = _now().strftime("%Y-%m-%d %H:%M")
    store = Store(settings.db_path, settings.samples_dir)
    try:
        data_date = store.scalar("SELECT MAX(date) FROM station_daily") or "—"
    finally:
        store.close()
    written: List[str] = []
    failed: Dict[str, int] = {}
    for path, name in routes:
        resp = client.get(path)
        if resp.status_code != 200:
            failed[path] = resp.status_code
            continue
        html = resp.text
        html = html.replace("</style>", f"{DEMO_CSS}</style>", 1)
        note = (NOTE_MASKED if anonymize else NOTE_REAL) + f"，数据截止 {data_date}"
        html = html.replace("<main id=\"main\" tabindex=\"-1\">",
                            "<main id=\"main\" tabindex=\"-1\">" + BANNER.format(ts=ts, note=note), 1)
        # 先改链接再脱敏：链接映射用的是真实站号（/station/SG-xxx → station-1.html），
        # 先脱敏会把站号换成 DEMO-n，链接就映射不到了。
        html = _rewrite_links(html, mapping)
        if anonymize:
            html = _anonymize(html, settings)
        (out_dir / name).write_text(html, encoding="utf-8")
        written.append(name)

    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    landing = out_dir / "index.html"
    if landing.exists():
        html = landing.read_text(encoding="utf-8")
        html = html.replace("<title>", "<title>演示 · ", 1)
        landing.write_text(html, encoding="utf-8")
    return {"files": written, "failed": failed, "out": str(out_dir)}
