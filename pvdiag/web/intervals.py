"""运维控制台的十五分钟事件、责任矩阵与现场回填。"""
from __future__ import annotations

import io
import json
import re
from datetime import datetime, timedelta
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from ..interval_dispatch import case_action, db_session, seven_day_effect
from . import actor as _actor
from .svgchart import line_chart


STATUS = {"observe": "观察", "warning": "预警", "alarm": "告警", "recovered": "遥测已恢复",
          "open": "待签收", "received": "已签收", "retest": "待复测", "verified": "已复测闭环",
          "reopened": "复测仍异常", "auto_recovered": "自动恢复", "false_alarm": "已标记误报"}
DELIVERY = {"sent": "已送达", "no_route": "缺少接收路由", "unknown": "送达待核实",
            "merged": "已合并到同设备通知", "sending": "发送中 / 待核实", "failed": "渠道失败"}
ACTIONS = {"ack": "签收", "repair": "消缺回填", "no_work": "无需处理", "false_alarm": "误报", "transfer": "转派",
           "verified": "复测通过", "reopened": "复测未通过"}
MATRIX = ("station_id", "area", "owner", "owner_env", "backup", "backup_env", "manager_env", "company_env")
HEADERS = ("电站ID", "区域（空为全站）", "责任人", "企微环境变量", "备岗", "备岗企微变量", "站长企微变量", "公司负责人企微变量")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,119}")

INDEX = """{% extends "base.html" %}{% set active='intervals' %}{% block title %}周期事件{% endblock %}{% block body %}
<div class="top"><h1>周期事件</h1><span class="sub">15 分钟粒度：槽内掉零、电压偏差、MPPT 失衡、冻结等；按严重度与时间排序</span><div class="right"><a class="btn sm" href="/interval-quality">采集质量</a><a class="btn sm" href="/intervals/contacts">责任矩阵与静默</a><a class="btn sm" href="/interval-reports">周期简报</a></div></div>
<form class="filters" method="get" action="/intervals">
 <label class="field">电站<select name="station" onchange="this.form.submit()"><option value="">全部</option>{% for s in stations %}<option value="{{s.station_id}}" {% if station==s.station_id %}selected{% endif %}>{{s.name}}</option>{% endfor %}</select></label>
 <label class="field">状态<select name="status" onchange="this.form.submit()"><option value="">全部</option>{% for k,v in states.items() %}<option value="{{k}}" {% if status==k %}selected{% endif %}>{{v}}</option>{% endfor %}</select></label>
 <label class="field">每页<select name="per_page" onchange="this.form.submit()">{% for n in (50, 100, 200) %}<option value="{{n}}" {% if per_page==n %}selected{% endif %}>{{n}} 条</option>{% endfor %}</select></label>
 <button class="sm">筛选</button>
</form>
<div class="kpis section-gap"><div class="kpi"><div class="v">{{metrics.cases}}</div><div class="l">本月已达到预警或告警门槛</div></div>
<div class="kpi"><div class="v">{{metrics.received}}</div><div class="l">已签收或回填</div></div><div class="kpi"><div class="v">{{metrics.false_n}}</div><div class="l">现场标记误报</div></div>
<div class="kpi"><div class="v">{{metrics.closed}}</div><div class="l">消缺并通过复测</div></div></div>
<p class="muted">本月即时首报中，发生后45分钟内送达 {{timing.in45}} / {{timing.delivered}} 条。
已送达的一级即时首报中，10分钟内签收 {{timing.ack10}} / {{timing.hard}} 条。</p>
{% for hint in hints %}<div class="alert">{{hint}}</div>{% endfor %}
<section class="panel"><h2>事件记录 <span class="hint">观察态仅记录，预警与告警自动生成事件单</span></h2>
<table><thead><tr><th>最近观测</th><th>电站 / 设备</th><th>类型</th><th>判定</th><th>处置</th><th>通知</th></tr></thead><tbody>
{% for r in rows %}<tr><td class="small">{{ (r.last_at or '')[:16]|replace('T',' ') }}</td><td>{{r.station_id}}<div class="small muted">{{r.target_id}}</div></td><td><a href="/intervals/{{r.event_id}}">{{r.label}}</a></td><td><span class="chip {% if r.state in ('alarm','reopened','false_alarm') %}bad{% elif r.state in ('warning','open','received','retest') %}warn{% elif r.state in ('recovered','verified','auto_recovered') %}ok{% endif %}">{{states.get(r.state,r.state)}}</span>{% if r.withdrawn %} <span class="chip dim">已撤回</span>{% endif %}</td>
<td>{{states.get(r.workflow,'—')}}{% if r.owner %} <span class="small muted">{{r.owner}}</span>{% endif %}</td><td><span class="chip {% if r.delivery=='sent' %}ok{% elif r.delivery in ('failed','no_route') %}bad{% elif r.delivery %}warn{% endif %}">{{delivery.get(r.delivery,'—')}}</span></td></tr>
{% else %}<tr><td colspan="6" class="empty">此范围内暂无周期事件</td></tr>{% endfor %}</tbody></table>
<p class="small muted" style="margin:var(--sp-3) 0 0">第 {{page}} 页 · 每页 {{per_page}} 条{% if not more %} · 已到末页{% endif %}</p>
{% if page>1 %}<a class="btn sm" href="?station={{station|urlencode}}&status={{status|urlencode}}&page={{page-1}}&per_page={{per_page}}">上一页</a>{% endif %}
{% if more %}<a class="btn sm" href="?station={{station|urlencode}}&status={{status|urlencode}}&page={{page+1}}&per_page={{per_page}}">下一页</a>{% endif %}</section>{% endblock %}"""

DETAIL = """{% extends "base.html" %}{% set active='intervals' %}{% block title %}周期事件详情{% endblock %}{% block body %}
<div class="top"><h1>{{ev.get('label') or r.kind}}</h1><span class="sub">{{r.station_id}} · {{r.target_id}}</span><div class="right"><a class="btn sm" href="/intervals">返回事件列表</a></div></div>
<div class="grid cols-2"><section class="panel"><h2>判定证据</h2><dl class="kv">
<dt>编号</dt><dd>{{r.event_id}}</dd><dt>遥测</dt><dd>{{states.get(r.state,r.state)}}{% if r.withdrawn %} · 补采重算后撤回{% endif %}</dd><dt>首次 / 最近</dt><dd>{{r.opened_at}} / {{r.last_at}}</dd>
<dt>达到通知门槛</dt><dd>{{r.triggered_at or '—'}}</dd><dt>实测 / 基准</dt><dd>{{ev.get('current')|num}} / {{ev.get('reference')|num}}</dd>
<dt>判定量 / 阈值</dt><dd>{{ev.get('value')|num(3)}} / {{ev.get('threshold')|num(3)}} {{ev.get('unit','')}}</dd></dl>{{chart|safe}}</section>
<section class="panel"><h2>现场处置</h2><p>{{states.get(r.workflow,'仅记录')}}{% if r.owner %} · {{r.owner}}{% endif %}</p>
{% if r.workflow in ['open','reopened','received','retest'] and not r.withdrawn %}
<form method="post" enctype="multipart/form-data" action="/intervals/{{r.event_id}}/action">
<p><label>经办人 <input name="actor" type="text" required maxlength="100"></label></p>
{% if r.workflow in ['open','reopened'] %}<button class="btn sm" name="action" value="ack">确认接收</button>{% endif %}
{% if r.workflow!='retest' %}<p><label>转派给 <select name="recipient"><option value="">选择责任人</option>{% for c in contacts %}<option value="{{c.owner_env}}|{{c.owner}}">{{c.owner}}</option>{% endfor %}</select></label> <button class="btn sm" name="action" value="transfer">转派</button></p>
<p><label>消缺动作与原因 <textarea name="note" maxlength="1000"></textarea></label></p><p><label>现场照片（JPEG / PNG，最多3 MB）<input type="file" name="photo" accept="image/jpeg,image/png"></label></p><button class="btn sm" name="action" value="repair">提交消缺，进入复测</button> <button class="btn sm" name="action" value="no_work">无需处置，记录原因并复测</button>{% endif %}
<p><label>误报原因 <select name="reason"><option>辐照仪漂移</option><option>采集异常</option><option>阈值问题</option><option>现场核实正常</option><option>其他</option></select></label> <button class="btn sm" name="action" value="false_alarm">标记误报</button></p></form>{% endif %}
{% if r.workflow=='retest' %}<p>已登记现场结果，等待同类故障的有效复测证据。</p>{% endif %}
{% for d in retests %}<p>{{d.day}} · 同类实测 {{d.measured}} / {{d.expected}} 期，异常 {{d.bad}} 期 · {{test_names[d.result]}}</p>{% endfor %}
{% if r.repaired_at and r.scope=='string' %}<p>{% if effect %}消缺前七日 {{effect.before|num}} kWh，消缺后七日 {{effect.after|num}} kWh。用 {{effect.peers}} 条同群通道校正天气后，估计电量变化 {{effect.delta|num}} kWh。{% else %}七日挽回电量等待消缺前后各七天及同群对照的完整 DC 计量。{% endif %}</p>{% endif %}</section></div>
<section class="panel" style="margin-top:var(--sp-7)"><h2>处置记录</h2>{% for a in actions %}<p>{{a.at}}　{{action_names.get(a.action,a.action)}}　{{a.actor}}　{{a.note}} {% if a.has_photo %}<a href="/intervals/{{r.event_id}}/photos/{{a.id}}">现场照片</a>{% endif %}</p>{% else %}<p class="muted">尚无现场回填</p>{% endfor %}
<h2>通知记录</h2>{% for d in deliveries %}<p>{{d.at}}　{{d.stage}}　{{delivery.get(d.status,d.status)}}</p>{% else %}<p class="muted">暂无投递记录</p>{% endfor %}
{% for related_id in related %}<p>同设备合并通知 · <a href="/intervals/{{related_id}}">{{related_id}}</a></p>{% endfor %}</section>{% endblock %}"""

CONTACTS = """{% extends "base.html" %}{% set active='intervals' %}{% block title %}责任矩阵{% endblock %}{% block body %}
<div class="top"><h1>责任矩阵与静默</h1><span class="sub">谁收到告警、哪些通道先静默，都在这里配</span><div class="right"><a class="btn sm" href="/intervals">返回事件列表</a></div></div>
<section class="panel"><h2>责任矩阵</h2><p>同一电站先匹配设备所在区域，区域留空表示该站默认责任人。企微地址保存在服务环境变量中。</p>
<a class="btn" href="/intervals/contacts.xlsx">导出 Excel</a>
<form class="inline" method="post" action="/intervals/contacts/import" enctype="multipart/form-data"><input type="file" name="matrix" accept=".xlsx" required><button class="btn sm">导入或更新责任人</button></form>
<table><tr><th>电站</th><th>区域</th><th>责任人</th><th>备岗</th><th>站长路由</th></tr>
{% for c in contacts %}<tr><td>{{c.station_id}}</td><td>{{c.area or '全站'}}</td><td>{{c.owner}}</td><td>{{c.backup or '—'}}</td><td>{{c.manager_env or '—'}}</td></tr>
{% else %}<tr><td class="empty" colspan="5">暂无人员映射。可导出模板填写后导入。</td></tr>{% endfor %}</table></section>
<section class="panel" style="margin-top:var(--sp-7)"><h2>自动动作开关</h2>
<table><tr><th>范围</th><th>通知</th><th>事件单</th><th>设置</th></tr>
{% for s in switches %}<tr><td>{{s.name}}</td><td>{{ '静默' if s.mute else '启用' }}</td><td>{{ '暂停创建' if s.pause_cases else '自动创建' }}</td><td>
<form class="inline" method="post" action="/intervals/switch"><input type="hidden" name="scope" value="{{s.scope}}">
<label><input type="checkbox" name="mute" value="1" {% if s.mute %}checked{% endif %}>静默通知</label><label><input type="checkbox" name="pause_cases" value="1" {% if s.pause_cases %}checked{% endif %}>暂停建单</label><button class="btn sm">保存</button></form></td></tr>{% endfor %}</table>
<p class="muted">任一范围启用静默即生效，遥测判定和历史记录继续保留。</p></section>{% endblock %}"""

INTERVAL_TEMPLATES = {"intervals.html": INDEX, "interval_detail.html": DETAIL, "interval_contacts.html": CONTACTS}


def _contact_rows(db, station=None):
    args = (station,) if station else ()
    return db.execute("SELECT * FROM interval_contacts" + (" WHERE station_id=?" if station else "") +
                      " ORDER BY station_id,area", args).fetchall()


def _import_matrix(data, db):
    from openpyxl import load_workbook
    with ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 12_000_000:
            raise ValueError("责任矩阵工作簿过大")
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        sheet = book.active
        sheet.reset_dimensions()
        if not sheet.calculate_dimension(force=True):
            raise ValueError("请使用导出的模板")
        if sheet.max_row > 5001 or sheet.max_column != len(HEADERS):
            raise ValueError("请使用导出的8列表头，最多5000条")
        rows = sheet.values
        if tuple(next(rows, ())) != HEADERS:
            raise ValueError("请使用控制台导出的责任矩阵模板")
        stations = {r[0] for r in db.execute("SELECT station_id FROM stations")}
        keys, clean = set(), []
        for idx, raw in enumerate(rows, start=2):
            values = [str(v).strip() if v is not None else "" for v in raw]
            if not any(values):
                continue
            station, area, owner, env, backup, backup_env, manager, company = values
            if (station not in stations or not owner or not env or (station, area) in keys or
                    bool(backup) != bool(backup_env) or any(len(v) > 120 or v.startswith("=") for v in values) or
                    any(not ENV_NAME.fullmatch(v) for v in (env, backup_env, manager, company) if v)):
                raise ValueError(f"第{idx}行电站、责任人、环境变量名或区域主键有误")
            keys.add((station, area))
            clean.append(values)
        db.executemany("INSERT OR REPLACE INTO interval_contacts VALUES (?,?,?,?,?,?,?,?)", clean)
    finally:
        book.close()


def _event_chart(ev):
    points = ev.get("curve") or []
    if not points:
        return ""
    series = [{"label": "实测", "data": [p[1] for p in points]},
              {"label": "基准", "data": [p[2] for p in points]}]
    if not any(v is not None for s in series for v in s["data"]):
        return ""
    return line_chart([str(p[0])[11:16] for p in points], series, title="近24小时证据", label_every=12)


def interval_router(store, settings, render):
    router = APIRouter()

    @router.get("/intervals")
    def listing(station: str = "", status: str = "", page: int = 1, per_page: int = 100):
        page = max(page, 1)
        per_page = per_page if per_page in (50, 100, 200) else 100
        with db_session(store) as db:
            clauses = ["e.state!='record'", "(e.withdrawn=0 OR c.event_id IS NOT NULL)"]
            args = []
            if station:
                clauses.append("e.station_id=?")
                args.append(station)
            if status:
                clauses.append("(e.state=? OR c.workflow=?)")
                args.extend([status, status])
            rows = [dict(r) for r in db.execute("""SELECT e.*,c.workflow,c.owner,
                    (SELECT d.status FROM interval_delivery d WHERE d.event_id=e.event_id ORDER BY d.at DESC LIMIT 1) delivery
                    FROM interval_events e LEFT JOIN interval_cases c USING(event_id) WHERE """ +
                    " AND ".join(clauses) + " ORDER BY e.last_at DESC,e.event_id LIMIT ? OFFSET ?", [*args, per_page + 1, (page - 1) * per_page])]
            for r in rows:
                r["label"] = json.loads(r["evidence_json"]).get("label") or r["kind"]
            recent = datetime.now().replace(day=1,hour=0,minute=0,second=0,microsecond=0).isoformat()
            where = " WHERE e.triggered_at>=? AND e.withdrawn=0" + (" AND e.station_id=?" if station else "")
            scoped = (recent,station) if station else (recent,)
            join = " FROM interval_events e JOIN interval_cases c USING(event_id)"
            metrics = db.execute("""SELECT COUNT(*) cases,COUNT(c.received_at) received,
                COUNT(CASE WHEN workflow='false_alarm' THEN 1 END) false_n,
                COUNT(CASE WHEN workflow='verified' THEN 1 END) closed""" + join + where, scoped).fetchone()
            timing = db.execute("""SELECT COUNT(*) delivered,
                COUNT(CASE WHEN (julianday(d.at)-julianday(e.opened_at))*1440<=45.00001 THEN 1 END) in45,
                COUNT(CASE WHEN e.severity=1 THEN 1 END) hard,
                COUNT(CASE WHEN e.severity=1 AND (julianday(c.received_at)-julianday(d.at))*1440
                BETWEEN 0 AND 10.00001 THEN 1 END) ack10""" + join +
                " JOIN interval_delivery d ON d.event_id=e.event_id AND d.stage='initial' AND d.status='sent'" + where,
                scoped).fetchone()
            hints = []
            for r in db.execute("SELECT e.kind, COUNT(*) n, SUM(c.workflow='false_alarm') bad" +
                                join + where + " AND c.workflow IN ('verified','false_alarm') GROUP BY e.kind HAVING 1.0*bad/n>0.2", scoped):
                hints.append(f"{r['kind']} 的现场核实记录中有 {r['bad']}/{r['n']} 条误报，建议复查此类阈值。")
        return render("intervals.html", rows=rows[:per_page], page=page, more=len(rows) > per_page,
                      per_page=per_page, metrics=metrics, timing=timing,
                      status=status, states=STATUS, delivery=DELIVERY, station=station, hints=hints)

    @router.get("/intervals/contacts")
    def contacts():
        with db_session(store) as db:
            scopes = [("*", "全局")] + [tuple(r) for r in db.execute("SELECT station_id,name FROM stations ORDER BY station_id")]
            now_iso = datetime.now().isoformat(timespec="seconds")
            switches = {}
            for r in db.execute("SELECT * FROM interval_switches"):
                row = dict(r)
                if row.get("expires_at") and row["expires_at"] <= now_iso:      # 已过期 → 显示为未启用
                    row["mute"] = row["pause_cases"] = 0
                switches[row["scope"]] = row
            view = [dict(switches.get(k, dict(scope=k,mute=0,pause_cases=0)), name=n) for k,n in scopes]
            return render("interval_contacts.html", contacts=_contact_rows(db), switches=view)

    @router.get("/intervals/contacts.xlsx")
    def export():
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        book = Workbook(write_only=True)
        sheet = book.create_sheet("责任矩阵")
        sheet.append(HEADERS)
        with db_session(store) as db:
            for r in _contact_rows(db):
                cells = []
                for name in MATRIX:
                    cell = WriteOnlyCell(sheet, value=r[name])
                    cell.data_type = "s"
                    cells.append(cell)
                sheet.append(cells)
        buff = io.BytesIO()
        book.save(buff)
        return Response(buff.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="interval-contacts.xlsx"'})

    @router.post("/intervals/contacts/import")
    def import_contacts(matrix: UploadFile = File(...)):
        data = matrix.file.read(2_000_001)
        if len(data) > 2_000_000:
            raise HTTPException(413, "责任矩阵文件应小于2 MB")
        try:
            with db_session(store) as db:
                _import_matrix(data, db)
        except (BadZipFile, ValueError, KeyError, TypeError, OSError) as exc:
            raise HTTPException(422, "无法导入责任矩阵，请核对模板与字段。 " + str(exc)[:200]) from None
        _actor.record(store, None, "intervals.contacts_import", matrix.filename or "", f"{len(data)} 字节")
        return RedirectResponse("/intervals/contacts", 303)

    @router.post("/intervals/switch")
    def switch(request: Request, scope: str = Form(...), mute: bool = Form(False), pause_cases: bool = Form(False),
               ttl_hours: int = Form(2)):
        """静默/暂停建单是"让监控闭嘴"的开关，必须留痕：谁来、什么时候、对哪个范围、改成了什么。

        原来这里只有一行 UPSERT，没有操作人、没有审计，一次请求就能让全站事件不再通知。
        """
        with db_session(store) as db:
            if scope != "*" and not db.execute("SELECT 1 FROM stations WHERE station_id=?", (scope,)).fetchone():
                raise HTTPException(404, "电站不存在")
            before = db.execute("SELECT mute,pause_cases FROM interval_switches WHERE scope=?", (scope,)).fetchone()
            # 有限期静默：默认 2 小时后自动恢复（"忘了关"是监控失效最常见的原因），可在表单里改
            ttl = int(ttl_hours) if ttl_hours else 2
            expires = (datetime.now() + timedelta(hours=ttl)).isoformat(timespec="seconds") if (mute or pause_cases) else None
            db.execute("INSERT OR REPLACE INTO interval_switches (scope,mute,pause_cases,expires_at) VALUES (?,?,?,?)",
                       (scope, int(mute), int(pause_cases), expires))
        old = (before["mute"], before["pause_cases"]) if before else (0, 0)
        changed = old != (int(mute), int(pause_cases))
        if changed:
            who = request.headers.get("x-forwarded-user") or request.headers.get("x-remote-user") or request.client.host
            target = "全部电站" if scope == "*" else scope
            state = []
            if int(mute):
                state.append("静默通知")
            if int(pause_cases):
                state.append("暂停建单")
            message = (f"周期事件开关变更：{target} → {'、'.join(state) or '恢复正常'}（操作方 {who}；"
                       f"原值 mute={old[0]} pause={old[1]}" + (f"；{ttl} 小时后自动恢复" if (mute or pause_cases) else "") + "）")
            store.alert(datetime.now().date(), "warn" if (int(mute) or int(pause_cases)) else "info",
                        "interval_switch", message)
        _actor.record(store, request, "intervals.switch", scope,
                      f"mute={int(mute)} pause={int(pause_cases)} ttl={ttl_hours}h")
        return RedirectResponse("/intervals/contacts", 303)

    @router.get("/intervals/{event_id}")
    def detail(event_id: str):
        with db_session(store) as db:
            r = db.execute("""SELECT e.*,c.workflow,c.owner,c.repaired_at FROM interval_events e
                LEFT JOIN interval_cases c USING(event_id) WHERE e.event_id=?""", (event_id,)).fetchone()
            if not r:
                raise HTTPException(404, "事件不存在")
            ev = json.loads(r["evidence_json"])
            targets = {(c[name],c[env]) for c in _contact_rows(db,r["station_id"])
                       for name,env in (("owner","owner_env"),("backup","backup_env")) if c[name] and c[env]}
            history = db.execute("SELECT id,action,actor,note,at,photo IS NOT NULL has_photo FROM interval_actions WHERE event_id=? ORDER BY id", (event_id,)).fetchall()
            deliveries = db.execute("SELECT stage,status,at FROM interval_delivery WHERE event_id=? ORDER BY at", (event_id,)).fetchall()
            retests = db.execute("SELECT * FROM interval_retests WHERE event_id=? ORDER BY day DESC LIMIT 14", (event_id,)).fetchall()
            related = [row[0] for row in db.execute("SELECT event_id FROM interval_merges WHERE anchor_id=? UNION SELECT anchor_id FROM interval_merges WHERE event_id=?", (event_id,event_id))]
            return render("interval_detail.html", r=r, related=related, effect=seven_day_effect(db,r), retests=retests,
                          test_names={"passed":"通过", "insufficient":"证据不足","failed":"未通过"}, ev=ev, chart=_event_chart(ev), states=STATUS, actions=history,
                          action_names=ACTIONS, deliveries=deliveries, delivery=DELIVERY,
                          contacts=[dict(owner=n, owner_env=k) for n,k in sorted(targets)])

    @router.post("/intervals/{event_id}/action")
    def act(event_id: str, actor: str = Form(...), action: str = Form(...), note: str = Form(""), reason: str = Form(""),
            recipient: str = Form(""), photo: UploadFile | None = File(None)):
        content = mime = None
        if photo and photo.filename:
            content = photo.file.read(3_000_001)
            if len(content)>3_000_000:
                raise HTTPException(413, "照片超过3 MB")
            if content.startswith(b"\xff\xd8\xff"):
                mime = "image/jpeg"
            elif content.startswith(b"\x89PNG\r\n\x1a\n"):
                mime = "image/png"
            else:
                raise HTTPException(422, "请选择JPEG或PNG格式")
        env, _, name = recipient.partition("|")
        try:
            case_action(store,event_id,action,actor,reason if action=="false_alarm" else name if action=="transfer" else note,
                        assigned_env=env,photo=content,photo_mime=mime)
        except KeyError:
            raise HTTPException(404, "事件单不存在") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        _actor.record(store, None, "intervals.action", event_id, f"{action} actor={actor}")
        return RedirectResponse(f"/intervals/{event_id}", 303)

    @router.get("/intervals/{event_id}/photos/{photo_id}")
    def photos(event_id: str, photo_id: int):
        with db_session(store) as db:
            r = db.execute("SELECT photo,photo_mime FROM interval_actions WHERE event_id=? AND id=? AND photo IS NOT NULL",
                           (event_id,photo_id)).fetchone()
            if not r:
                raise HTTPException(404, "未找到现场照片")
            return Response(r["photo"], media_type=r["photo_mime"],headers={"X-Content-Type-Options":"nosniff"})
    return router
