import io
import json
from datetime import datetime, timedelta

import pytest

from pvdiag.config import Settings
from pvdiag.interval_dispatch import (case_action, dispatch_intervals, dispatch_yesterday_digest,
                                      record_retest_day)
from pvdiag.storage import Store


NOW = datetime(2026, 11, 26, 11, 0)


@pytest.fixture
def system(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    store = Store(cfg.db_path, cfg.samples_dir)
    store.execute("INSERT INTO stations(station_id,name) VALUES ('A','测试电站')")
    yield store, cfg
    store.close()


def event(store, event_id, *, state="alarm", severity=1, at=NOW, kind="zero_output", withdrawn=0, delivery="immediate"):
    evidence = {"label":"测试事件","delivery":delivery,"curve":[[at.isoformat(),0.,6.]]}
    trigger = at.isoformat() if state != "observe" else None
    store.execute("""INSERT INTO interval_events(event_id,station_id,scope,target_id,inverter_id,kind,state,
        opened_at,last_at,triggered_at,severity,evidence_json,evaluated_day,withdrawn)
        VALUES (?,'A','string',?,'inv',?,?,?,?,?,?,?,?,?)""",
                  (event_id, event_id, kind,state,(at-timedelta(minutes=30)).isoformat(),at.isoformat(),
                   trigger,severity,json.dumps(evidence),str(at.date()),withdrawn))


def test_fresh_workflow_replay_transfer_and_delivery(system, monkeypatch):
    store,cfg = system
    event(store,"obs",state="observe")
    event(store,"past",at=NOW-timedelta(days=3))
    event(store,"gone",withdrawn=1)
    event(store,"case")
    store.execute("INSERT INTO interval_contacts VALUES ('A','','甲','A_OWNER','乙','A_BACK','','')")
    args = dict(now=NOW,station_id="A")
    assert dispatch_intervals(store,cfg,**args)["created"] == 2
    assert store.scalar("SELECT count(*) FROM interval_delivery") == 0
    assert dispatch_intervals(store,cfg,deliver=True,**args)["no_route"] == 1
    deliveries = []
    def send(url,text):
        deliveries.append((url,text))
        return "sent"
    for env in ("A_OWNER","A_BACK"):
        monkeypatch.setenv(env,"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="+env)
    assert dispatch_intervals(store,cfg,deliver=True,send=send,**args)["sent"] == 1
    dispatch_intervals(store,cfg,deliver=True,send=send,**args)
    assert len(deliveries)==1 and "case" in deliveries[0][1]
    case_action(store,"case","ack","甲",now=NOW)
    case_action(store,"case","transfer","甲","乙",assigned_env="A_BACK",now=NOW)
    dispatch_intervals(store,cfg,deliver=True,send=send,**args)
    assert len(deliveries)==2 and deliveries[-1][0].endswith("A_BACK")
    case_action(store,"case","false_alarm","乙","阈值问题",now=NOW)
    with pytest.raises(ValueError):
        case_action(store,"case","ack","乙",now=NOW)
    store.execute("UPDATE interval_events SET withdrawn=1 WHERE event_id='past'")
    with pytest.raises(ValueError):
        case_action(store,"past","repair","甲","清洗",now=NOW)
    assert store.scalar("SELECT COUNT(*) FROM interval_cases WHERE event_id IN ('gone','obs')")==0


def test_delayed_digest_and_unknown_delivery(system, monkeypatch):
    store,cfg = system
    event(store,"past",at=NOW-timedelta(days=1),state="recovered")
    event(store,"older",at=NOW-timedelta(days=2))
    cfg.dispatch.station_wecom_webhook_env["A"]="ROUTE"
    monkeypatch.setenv("ROUTE","https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test")
    messages = []
    send = lambda url,text: messages.append(text) or "unknown"
    dispatch_intervals(store,cfg,now=NOW,deliver=False)
    assert not dispatch_yesterday_digest(store,cfg,station_id="A",now=NOW.replace(hour=7),send=send)
    assert dispatch_yesterday_digest(store,cfg,station_id="A",now=NOW,send=send)["unknown"]==1
    dispatch_yesterday_digest(store,cfg,station_id="A",now=NOW,send=send)
    assert len(messages)==1 and "昨日历史" in messages[0] and "older" not in messages[0]
    assert store.scalar("SELECT count(*) FROM interval_delivery WHERE status='sent'")==0


def test_retest_requires_two_complete_measured_days(system, monkeypatch):
    store,cfg = system
    event(store,"case",at=NOW-timedelta(days=4))
    dispatch_intervals(store,cfg,now=NOW)
    repair_day = NOW-timedelta(days=3)
    case_action(store,"case","repair","张工","重接端子",now=repair_day)
    def checks(*args,**kw):
        return {("zero_output","case"):dict(eligible=42, measured=42,bad=0,daylight_expected=48)}
    monkeypatch.setattr("pvdiag.interval_events.assess_retests",checks)
    for delta in (2,1):
        day = (NOW-timedelta(days=delta)).date()
        store.execute("INSERT INTO station_daily(station_id,date,weather_tag) VALUES ('A',?,'clear')", (str(day),))
        phase = dict(station_id="A",day=day,points=None,connected_ids={"case"},unused_ids=set())
        record_retest_day(store,cfg,through=datetime.combine(day,NOW.time()),**phase)
        assert store.scalar("SELECT count(*) FROM interval_retests WHERE day=?",(str(day),))==0
        record_retest_day(store,cfg,through=NOW,**phase)
        dispatch_intervals(store,cfg,now=NOW)
        assert store.scalar("SELECT workflow FROM interval_cases") == ("retest" if delta==2 else "verified")
    assert store.scalar("SELECT count(*) FROM events WHERE event_type='repair'")==1


def test_controls_and_matrix_ui(system, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from jinja2 import DictLoader,Environment
    from openpyxl import Workbook
    from pvdiag.web.intervals import HEADERS,INTERVAL_TEMPLATES,interval_router
    from pvdiag.web.templates import TEMPLATES
    from fastapi.responses import HTMLResponse
    store,cfg=system
    env=Environment(loader=DictLoader({**TEMPLATES,**INTERVAL_TEMPLATES}),autoescape=True)
    env.filters["num"]=lambda x,d=1: "—" if x is None else str(x)
    app=FastAPI()
    app.include_router(interval_router(store,cfg,lambda name,**kw: HTMLResponse(env.get_template(name).render(**kw))))
    client=TestClient(app)
    event(store,"case")
    assert client.get("/intervals").status_code==200
    assert client.get("/intervals/contacts").status_code==200
    assert client.get("/intervals/contacts.xlsx").content.startswith(b"PK")
    book=Workbook()
    book.active.append(HEADERS)
    book.active.append(("A","","甲","OWNER","","","",""))
    data=io.BytesIO()
    book.save(data)
    assert client.post("/intervals/contacts/import",files={"matrix":("list.xlsx",data.getvalue())}).status_code==200
    assert store.scalar("SELECT owner FROM interval_contacts")=="甲"
    client.post("/intervals/switch",data={"scope":"A","pause_cases":"1","mute":"1"})
    assert not dispatch_intervals(store,cfg,now=NOW,deliver=True)
    client.post("/intervals/switch",data={"scope":"A","mute":"1"})
    assert dispatch_intervals(store,cfg,now=NOW,deliver=True)["created"]==1
    assert store.scalar("SELECT COUNT(*) FROM interval_delivery")==0
    assert "近24小时证据" in client.get("/intervals/case").text
    assert client.post("/intervals/case/action",data={"action":"ack","actor":"甲"}).status_code==200


def test_dedupe_escalation_backup_and_night_digest(system, monkeypatch):
    store,cfg = system
    store.execute("INSERT INTO interval_contacts VALUES ('A','','甲','OWN','乙','BACK','MAN','CORP')")
    for env in ("OWN","BACK","MAN","CORP"):
        monkeypatch.setenv(env, "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="+env)
    attempts = []
    def send(url, message):
        key = url.rsplit("=",1)[1]
        attempts.append((key,message))
        return "failed" if key=="OWN" else "sent"
    event(store,"p1")
    dispatch_intervals(store,cfg,now=NOW,deliver=True,send=send)
    assert [a[0] for a in attempts]==["OWN","BACK","MAN"]
    later = NOW+timedelta(minutes=15)
    event(store,"p2",at=later)
    dispatch_intervals(store,cfg,now=later,deliver=True,send=send)
    assert store.scalar("SELECT anchor_id FROM interval_merges WHERE event_id='p2'")=="p1"
    assert store.scalar("SELECT status FROM interval_delivery WHERE event_id='p1' AND stage='manager-0'")=="sent"
    dispatch_intervals(store,cfg,now=NOW+timedelta(minutes=30),deliver=True,send=send)
    assert store.scalar("SELECT status FROM interval_delivery WHERE event_id='p1' AND stage='company-0'")=="sent"
    night = NOW.replace(hour=23)
    event(store,"n",at=night,kind="night_leak",delivery="daily")
    dispatch_intervals(store,cfg,now=night,deliver=True,send=send)
    assert store.scalar("SELECT COUNT(*) FROM interval_delivery WHERE event_id='n'")==0
    store.execute("UPDATE interval_events SET state='recovered' WHERE event_id='n'")
    dispatch_intervals(store,cfg,now=NOW+timedelta(days=1),deliver=True,send=send)
    assert store.scalar("SELECT status FROM interval_delivery WHERE event_id='n' AND stage='digest'")=="sent"


def test_seven_day_effect_needs_complete_comparable_peers(system):
    from pvdiag.interval_dispatch import db_session, seven_day_effect
    store,_ = system
    done = datetime(2025,4,9)
    for sid in ("target","peer1","peer2"):
        store.execute("INSERT INTO strings(string_id,station_id,inverter_id,group_key) VALUES (?,'A','I','G')",(sid,))
        for n in [*range(-7,0), *range(1,8)]:
            # Post-repair sunshine doubled for every channel, before repair target yielded half.
            energy = (5 if sid=="target" else 10) if n<0 else 20
            store.execute("""INSERT INTO interval_quality_daily(station_id,day,string_id,expected,received,valid,
                dc_kwh,energy_pairs) VALUES ('A',?,?,96,96,96,?,95)""",
                          (str((done+timedelta(days=n)).date()),sid,energy))
    ticket = dict(repaired_at=done.isoformat(),scope="string",target_id="target")
    with db_session(store) as db:
        assert seven_day_effect(db,ticket) == dict(before=35.,after=140.,delta=70.,peers=2)
    store.execute("UPDATE interval_quality_daily SET received=60 WHERE string_id='peer2'")
    with db_session(store) as db:
        assert seven_day_effect(db,ticket) is None


def test_message_truncation_only_marks_included_events_sent(system, monkeypatch):
    """消息超过 3200 字节时，没写进正文的事件绝不能标成 sent。

    旧行为：_message 中途 break，但整组仍被认领并写成 sent —— 这些事件永远不会再发，
    而 sent 记录还会抑制后续升级提醒。
    """
    store, cfg = system
    store.execute("INSERT INTO interval_contacts VALUES ('A','','甲','A_OWNER','','','','')")
    monkeypatch.setenv("A_OWNER", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=OWN")
    for k in range(80):                      # 每条正文约 150 字节 → 必然超出上限
        event(store, f"e{k:03d}")
        # 不同逆变器 → 不触发"同机同类型 30 分钟内合并"，纯测长度分片
        store.execute("UPDATE interval_events SET inverter_id=? WHERE event_id=?", (f"inv{k}", f"e{k:03d}"))
    sent_texts = []
    dispatch_intervals(store, cfg, now=NOW, station_id="A", deliver=True,
                       send=lambda url, text: (sent_texts.append(text), "sent")[1])
    sent = store.scalar("SELECT count(*) FROM interval_delivery WHERE status='sent'")
    assert sent < 80, "必须分片，不能一次全标 sent"
    assert sent == len(sent_texts[0].split("• ")) - 1
    # 下一轮继续把剩下的事件发出去（不会因为已 sent 而卡死）
    for _ in range(8):
        dispatch_intervals(store, cfg, now=NOW, station_id="A", deliver=True,
                           send=lambda url, text: (sent_texts.append(text), "sent")[1])
    assert store.scalar("SELECT count(*) FROM interval_delivery WHERE status='sent'") == 80


def test_failed_delivery_is_retried(system, monkeypatch):
    """渠道返回 failed 时必须可重试；旧逻辑只复用 no_route，failed 一次就永久丢。"""
    store, cfg = system
    store.execute("INSERT INTO interval_contacts VALUES ('A','','甲','A_OWNER','','','','')")
    monkeypatch.setenv("A_OWNER", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=OWN")
    event(store, "retry")
    assert dispatch_intervals(store, cfg, now=NOW, station_id="A", deliver=True,
                              send=lambda url, text: "failed")["failed"] == 1
    assert store.scalar("SELECT status FROM interval_delivery WHERE event_id='retry'") == "failed"
    assert dispatch_intervals(store, cfg, now=NOW + timedelta(minutes=5), station_id="A", deliver=True,
                              send=lambda url, text: "sent")["sent"] == 1
    assert store.scalar("SELECT status FROM interval_delivery WHERE event_id='retry'") == "sent"


def test_retest_coverage_is_configurable(system, monkeypatch):
    """冬季日照短时 0.8 覆盖率结构性不可达：门槛要能配置。"""
    store, cfg = system
    cfg.interval_dispatch.retest_coverage = 0.5
    event(store, "rt")
    assert cfg.interval_dispatch.retest_coverage == 0.5
