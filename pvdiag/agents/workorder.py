"""阶段7 · 工单派发与现场闭环

① 确认异常自动生成工单：串位置（屋面/pv 编号）、症状、原因假设、按原因模板化的检查项、损失量级、优先级
② 派发渠道：dryrun（写 outbox markdown）/ 企业微信群机器人 webhook；初期 draft 模式 = 生成草稿 + 人工一键确认发送
③ 现场结果回填：实际原因、处理动作（维修/清洗/更换）、照片 → 自动登记事件（驱动基线分段重置）
④ 自动复查：处理后 N 个晴好天偏差是否归零，未归零自动重开工单
优先级公式：损失电量/天 × 电价 × 预计持续天数 ÷ 修复成本；同屋面多串异常合并为区域工单。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timedelta

from ..clock import today as _today
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..connections import latest_unused_inputs
from ..models import Action, Cause, EventType, SuspectStatus, WorkOrderStatus
from .base import Agent, AgentContext, AgentResult
from .loss import LossAgent
from .profile import ProfileAgent

def _clock_now():
    """审计时间戳统一按站点时区（展示一致；业务日期见 clock.today）"""
    from ..clock import now as _now
    return _now()



CHECKLIST: Dict[str, List[str]] = {
    Cause.OPEN_CIRCUIT.value: ["核对逆变器直流侧该路 MC4 接头/保险丝/直流开关", "测开路电压 Voc 与串长理论值比对", "沿线缆查断点、烧蚀、鼠咬", "恢复后在平台确认电流回升"],
    Cause.BYPASS_DIODE.value: ["按凹陷时段到现场观察阴影落点（时间点见工单）", "红外测温查热斑组件/接线盒", "测故障组件 Voc 判旁路二极管短路", "更换组件或接线盒，拍照回填"],
    Cause.SHADING.value: ["按凹陷时段现场比对阴影源（新增设备/广告牌/植被/积尘带）", "拍照并与档案排布图比对", "可清除遮挡则清除；不可清除则登记备案（备案预期偏差）"],
    Cause.DEGRADATION_DUST.value: ["现场查该串积灰/鸟粪/局部污渍情况并拍照", "必要时单串清洗，清洗后登记清洗事件", "若清洗后仍低发，查组件衰减（EL/IV 曲线）与接触电阻"],
    Cause.MPPT.value: ["查逆变器告警日志、MPPT 电压/电流", "对比各 MPPT 路输入功率，判 MPPT 失效或限功率设置", "联系厂家/检查固件与限发参数"],
    Cause.DATA_ISSUE.value: ["检查采集器/通讯链路，核对平台时钟", "重启采集模块后观察电流是否恢复变化", "若现场发电正常则关闭为数据问题"],
    Cause.PROFILE_ERROR.value: ["核对排布图：该串实际串长/MPPT 接线", "更正档案（n_modules/mppt），重算基线"],
    Cause.CURTAILMENT.value: ["核对电网调度/逆变器限功率设置", "确认是否为 EMC 协议允许的限发，不计组件故障"],
    Cause.OUTAGE.value: ["查逆变器/采集器告警与离线日志，核对停机时段是否与工单一致", "查直流开关/保险丝是否跳脱、通讯链路是否中断",
                         "若为电网/调度停机或计划检修 → 登记事件并驳回；否则排查设备并回填实际原因"],
    Cause.TRACKER.value: ["到现场看该排支架清晨/傍晚是否跟随太阳（与相邻排比较角度）", "查跟踪控制器告警、电机/减速机/限位、角度传感器",
                          "手动复位或维修后观察次日清晨比值是否回到 ≥0.95"],
    Cause.ORIENTATION.value: ["核对排布图：该串朝向/倾角是否与档案一致", "更正档案后系统自动重分组，不派现场"],
    Cause.UNKNOWN.value: ["现场巡检该串组件、接线、阴影", "拍照回填，记录实际原因"],
}


class DispatchChannel:
    name = "dryrun"

    def send(self, wo: Dict, text: str) -> str:
        return "dryrun"


class OutboxChannel(DispatchChannel):
    name = "dryrun"

    def __init__(self, outbox: Path):
        self.outbox = outbox
        outbox.mkdir(parents=True, exist_ok=True)

    def send(self, wo: Dict, text: str) -> str:
        p = self.outbox / f"{wo['wo_id']}.md"
        p.write_text(text, encoding="utf-8")
        return f"written:{p}"


class WeComChannel(DispatchChannel):
    name = "wecom"

    def __init__(self, webhook: str):
        self.webhook = webhook

    def send(self, wo: Dict, text: str) -> str:
        import requests
        r = requests.post(self.webhook, json={"msgtype": "markdown", "markdown": {"content": text[:4000]}}, timeout=20)
        r.raise_for_status()
        body = r.json()
        if body.get("errcode") not in (0, None):
            raise RuntimeError(f"企业微信发送失败: {body}")
        return "wecom:ok"


class WorkOrderAgent(Agent):
    name = "workorder"
    stage = "阶段7 工单闭环"

    def run(self, ctx: AgentContext) -> AgentResult:
        res = AgentResult(agent=self.name)
        created = self.generate(ctx)
        sent = 0
        effective, gate = self.effective_mode(ctx)
        for t in gate.get("transitions", []):
            res.alerts.append(t)
        legacy = [wo_id for wo_id in created if not wo_id.startswith("WO-K-")]
        if effective == "auto":
            failed = []
            for wo_id in legacy:
                try:
                    self.send(ctx, wo_id)
                    sent += 1
                except Exception as exc:          # noqa: BLE001 - 单张工单投递失败不该拖垮整批
                    failed.append(wo_id)
                    ctx.store.execute("UPDATE workorders SET dispatch_result=? WHERE wo_id=?",
                                      (f"delivery_failed: {exc}"[:300], wo_id))
                    ctx.store.alert(ctx.run_date, "warn", self.name,
                                    f"工单 {wo_id} 发送失败（保持草稿，下次重试）：{exc}")
            if failed:
                res.alerts.append(f"{len(failed)} 张工单发送失败，已保持草稿待重试")
        elif ctx.settings.dispatch.mode in ("auto", "gated") and legacy:
            res.alerts.append(f"派单门控未放开（{gate.get('reason')}），{len(legacy)} 张新工单保持草稿待人工确认")
        try:
            escalated = self.escalate_sla(ctx.store, ctx.settings)
            if escalated:
                worst = "、".join(f"{r['wo_id']}（{r['stage']} {r['age_days']} 天）" for r in escalated[:3])
                res.alerts.append(f"{len(escalated)} 张工单超 SLA 已自动升级优先级：{worst}"
                                  + ("…" if len(escalated) > 3 else ""))
        except Exception as exc:                     # 升级失败不阻断派单主流程
            ctx.logger.warning("SLA 自动升级失败：%s", exc)

        days = ctx.settings.dispatch.stale_alert_days
        stale = self.stale_workorders(ctx.store, days) if days > 0 else []
        if stale:
            worst = "、".join(f"{r['wo_id']}（{r['status']} {r['age_days']} 天）" for r in stale[:3])
            res.alerts.append(f"{len(stale)} 张工单超过 {days} 天没推进：{worst}"
                              + ("…" if len(stale) > 3 else ""))
        known_sent, route_pending = self._send_known(ctx, res)
        sent += known_sent
        rechecked = self.recheck(ctx)
        res.metrics = {"created": len(created), "sent": sent, "rechecked": rechecked, "effective_mode": effective, "known_route_pending": route_pending,
                       "drafts_pending": int(ctx.store.scalar("SELECT COUNT(*) FROM workorders WHERE status='draft'") or 0)}
        res.artifacts = {"created": created, "gate": gate}
        ctx.shared["dispatch_gate"] = gate
        res.summary = f"新建工单 {len(created)}（已发送 {sent}，模式 {effective}），草稿 {res.metrics['drafts_pending']}（等待负责人群 {route_pending}），复查 {rechecked}"
        return res

    @staticmethod
    def overdue_workorders(store, settings, limit: int = 50):
        """超 SLA 的在办工单：草稿超派发 SLA、已派超修复 SLA、完工待复查超复查 SLA。"""
        d = settings.dispatch
        stages = [("草稿未派发", "draft", "created_at", d.sla_dispatch_days),
                  ("已派未完工", "sent", "sent_at", d.sla_repair_days),
                  ("完工待复查", "done", "closed_at", d.sla_recheck_days)]
        out = []
        for label, status, col, limit_days in stages:
            rows = store.query(
                f"SELECT wo_id, station_id, priority, {col} AS since, COALESCE(escalation_count,0) esc_count "
                f"FROM workorders WHERE status=? AND {col} IS NOT NULL AND {col}<>''", (status,))
            for r in rows.itertuples():
                try:
                    age = (_today() - date.fromisoformat(str(r.since)[:10])).days
                except ValueError:
                    continue
                if age >= limit_days:
                    out.append({"wo_id": r.wo_id, "station_id": r.station_id, "status": status, "stage": label,
                                "age_days": age, "priority": float(r.priority or 0), "sla_days": limit_days,
                                "escalations": int(r.esc_count or 0)})
        return out[:limit]

    @staticmethod
    def escalate_sla(store, settings) -> List[Dict]:
        """超 SLA 自动升级：优先级上浮 30%（至少 +1），每张单 3 天内最多升一次，并写审计。"""
        if not getattr(settings.dispatch, "sla_escalate", True):
            return []
        escalated = []
        for row in WorkOrderAgent.overdue_workorders(store, settings):
            last = store.scalar("SELECT escalated_at FROM workorders WHERE wo_id=?", (row["wo_id"],))
            if last:
                try:
                    if (_today() - date.fromisoformat(str(last)[:10])).days < 3:
                        continue
                except ValueError:
                    pass
            new_priority = round(max(row["priority"] * 1.3, row["priority"] + 1.0), 2)
            store.execute("UPDATE workorders SET priority=?, escalated_at=?, "
                          "escalation_count=COALESCE(escalation_count,0)+1 WHERE wo_id=?",
                          (new_priority, _today().isoformat(), row["wo_id"]))
            store.audit(actor="system", action="workorder.escalate", target=row["wo_id"],
                        detail=f"{row['stage']} 超 {row['age_days']} 天，优先级 {row['priority']}→{new_priority}")
            escalated.append({**row, "new_priority": new_priority})
        return escalated

    @staticmethod
    def stale_workorders(store, days: int = 7, limit: int = 20):
        """卡住的工单：草稿没确认、派了没完工、完工后一直没复查——按"最该催的"排序。"""
        rows = store.query(
            "SELECT wo_id, station_id, status, cause, "
            "       CAST(julianday(?) - julianday(COALESCE(CASE status WHEN 'draft' THEN created_at "
            "            WHEN 'sent' THEN sent_at WHEN 'done' THEN closed_at ELSE created_at END, created_at)) AS INTEGER) age_days "
            "FROM workorders WHERE status IN ('draft','sent','done','reopened') "
            "ORDER BY age_days DESC LIMIT ?", (__import__("datetime").date.today().isoformat(), limit))
        return [r for r in rows.to_dict("records") if (r.get("age_days") or 0) >= days]

    def _send_known(self, ctx: AgentContext, res: AgentResult) -> Tuple[int, int]:
        cfg = ctx.settings.dispatch
        if ctx.settings.interval_monitoring or not cfg.direct_known_events:
            return 0, 0
        from ..clock import today as _today
        if not _today() - timedelta(days=1) <= ctx.run_date <= _today():
            return 0, 0
        candidates = ctx.store.query(
            "SELECT w.wo_id, w.station_id FROM workorders w WHERE w.status='draft' "
            "AND w.dispatch_result='known:pending' AND NOT EXISTS ("
            "SELECT 1 FROM json_each(w.suspect_ids_json) j LEFT JOIN suspects s ON s.suspect_id=j.value "
            "LEFT JOIN verdicts v ON v.suspect_id=s.suspect_id WHERE s.date IS NOT ? "
            "OR v.action IS NOT ? OR s.status IS NOT 'dispatched')",
            (ctx.run_date.isoformat(), Action.AUTO_WORKORDER.value),
        )
        sent = pending = 0
        for wo in candidates.itertuples(index=False):
            if ctx.station_ids and wo.station_id not in ctx.station_ids:
                continue
            env_name = cfg.station_wecom_webhook_env.get(wo.station_id)
            webhook = os.environ.get(env_name) if env_name else None
            if not webhook:
                pending += 1
                continue
            claimed = ctx.store.execute(
                "UPDATE workorders SET dispatch_result='known:sending' "
                "WHERE wo_id=? AND status='draft' AND dispatch_result='known:pending'", (wo.wo_id,)
            )
            if not claimed.rowcount:
                continue
            try:
                self.send(ctx, wo.wo_id, channel=WeComChannel(webhook))
                sent += 1
            except Exception:
                # A request timeout may mean WeCom accepted the message. Do not send it again automatically.
                ctx.store.execute("UPDATE workorders SET dispatch_result='known:delivery_unknown' WHERE wo_id=?", (wo.wo_id,))
                res.alerts.append(f"{wo.station_id} 工单 {wo.wo_id} 的企业微信送达状态未知")
        if pending:
            res.alerts.append(f"{pending} 张已自动建单的工单等待配置对应电站的企业微信负责人群")
        return sent, pending

    # ------------------------------------------------------------------ 门控自动开合（带滞回）
    def effective_mode(self, ctx: AgentContext) -> Tuple[str, Dict]:
        """draft → 永远草稿；auto → 门控当天通过就自动；gated → 连续 N 个运行日通过才放开，任一恶化条件立即收回。
        状态存 platform_state['dispatch:gate']，每次开合都留痕告警。"""
        d = ctx.settings.dispatch
        gate_ok, why = self.auto_gate(ctx)
        healthy, hwhy = self.gate_health(ctx)
        state = ctx.store.get_state("dispatch:gate") or {"effective": "draft", "streak": 0, "since": None, "history": []}
        transitions: List[str] = []
        if d.mode == "draft":
            effective = "draft"
            state.update({"effective": "draft", "streak": 0, "reason": "配置 mode=draft"})
        elif d.mode == "auto":
            effective = "auto" if (gate_ok and healthy) else "draft"
            state.update({"effective": effective, "reason": why if not gate_ok else (hwhy if not healthy else "ok")})
        else:  # gated
            prev = state.get("effective", "draft")
            if gate_ok and healthy:
                if state.get("date") != ctx.run_date.isoformat():          # 同一天重跑不重复累计
                    state["streak"] = int(state.get("streak", 0)) + 1
                if prev != "auto" and state["streak"] >= d.gate_open_streak_days:
                    state.update({"effective": "auto", "since": ctx.run_date.isoformat()})
                    transitions.append(f"派单门控放开：连续 {state['streak']} 个运行日误报率达标（{why}），自动派单开启")
                state["reason"] = "ok" if state["effective"] == "auto" else f"门控通过，连续 {state['streak']}/{d.gate_open_streak_days} 天后放开"
            else:
                reason = why if not gate_ok else hwhy
                if prev == "auto":
                    transitions.append(f"派单门控收回：{reason}，回到草稿模式（需人工确认发送）")
                state.update({"effective": "draft", "streak": 0, "reason": reason})
            effective = state["effective"]
        state["date"] = ctx.run_date.isoformat()
        state["gate_ok"], state["healthy"] = bool(gate_ok), bool(healthy)
        hist = state.get("history", [])
        for t in transitions:
            hist.append({"date": ctx.run_date.isoformat(), "event": t})
        state["history"] = hist[-20:]
        state["transitions"] = transitions
        ctx.store.set_state("dispatch:gate", {k: v for k, v in state.items() if k != "transitions"})
        return effective, state

    def gate_health(self, ctx: AgentContext) -> Tuple[bool, str]:
        """数据管道不健康时不自动派人：当天智能体失败 / 数据时延 / 现场漏报多"""
        d = ctx.settings.dispatch
        today = ctx.run_date.isoformat()
        if d.gate_close_on_pipeline_fail:
            since = ctx.shared.get("pipeline_started_at") or "0000"
            failed = ctx.store.query("SELECT DISTINCT agent FROM pipeline_runs WHERE run_date=? AND status='fail' AND started_at>=?", (today, since))
            if not failed.empty:
                return False, f"今日智能体失败：{failed['agent'].tolist()}"
            for st in ctx.stations():
                dates = ctx.store.available_dates("string", st)
                lag = (ctx.run_date - date.fromisoformat(dates[-1])).days if dates else None
                if lag is None or lag > ctx.settings.ingest.stale_data_alert_days:
                    return False, f"{st} 数据时延 {lag} 天"
        from .review import ReviewAgent
        st = ReviewAgent.stats(ctx.store, days=d.auto_gate_window_days)
        if int(st.get("field_missed", 0) or 0) >= d.gate_close_field_missed:
            return False, f"近 {d.auto_gate_window_days} 天现场漏报 {st['field_missed']} 起"
        return True, "ok"

    # ------------------------------------------------------------------ 生成
    def generate(self, ctx: AgentContext) -> List[str]:
        today = ctx.run_date.isoformat()
        cand = ctx.store.query(
            "SELECT s.*, v.cause ai_cause, v.confidence, v.action, v.explanation FROM suspects s "
            "LEFT JOIN verdicts v ON v.suspect_id=s.suspect_id "
            "WHERE s.grade != '已备案' AND (s.status=? OR (s.status='open' AND v.action=? AND s.date=?) OR (s.status IN ('open','reviewing') AND v.action=? AND s.date=?))",
            (SuspectStatus.CONFIRMED.value, Action.DISPATCH.value, today, Action.AUTO_WORKORDER.value, today))
        if cand.empty:
            return []
        if ctx.settings.interval_monitoring:
            # The interval engine owns automatic event creation. Keep explicit field requests.
            cand = cand[cand["status"].eq(SuspectStatus.CONFIRMED.value)]
        if ctx.station_ids:
            cand = cand[cand["station_id"].isin(ctx.station_ids)]
        unused = latest_unused_inputs(ctx.store, ctx.run_date, ctx.settings.thresholds.zero_current_a)
        cand = cand[~cand["string_id"].isin(unused)]
        if cand.empty:
            return []
        # 已在工单中的嫌疑不重复
        in_wo = set()
        for js in ctx.store.query("SELECT suspect_ids_json FROM workorders WHERE status IN ('draft','sent','done','reopened')")["suspect_ids_json"]:
            in_wo.update(json.loads(js))
        cand = cand[~cand["suspect_id"].isin(in_wo)]
        if cand.empty:
            return []
        # 档案问题不派现场（朝向/档案差异）→ 只在复核界面处理
        cand = cand[~cand["rule_cause"].isin([Cause.ORIENTATION.value, Cause.PROFILE_ERROR.value, Cause.CURTAILMENT.value, Cause.DATA_ISSUE.value])]
        if cand.empty:
            return []
        prof = ctx.store.strings().set_index("string_id")
        cand["roof_area"] = cand["string_id"].map(prof["roof_area"]).fillna("")
        cand.loc[cand["scope"] == "inverter", "roof_area"] = "逆变器:" + cand.loc[cand["scope"] == "inverter", "inverter_id"]
        cand["auto_known"] = ctx.settings.dispatch.direct_known_events & cand["action"].eq(Action.AUTO_WORKORDER.value)
        if not ctx.settings.dispatch.direct_known_events:
            cand = cand[cand["action"].ne(Action.AUTO_WORKORDER.value) | cand["status"].eq(SuspectStatus.CONFIRMED.value)]
        group_field = "roof_area" if ctx.settings.dispatch.merge_same_roof else "suspect_id"
        groups = cand.groupby(["station_id", group_field, "auto_known"])
        created = []
        for (station_id, roof, auto_known), g in groups:
            wo = self._build(ctx, station_id, roof, g, prof)
            if auto_known:
                identity = json.dumps(sorted(g["suspect_id"]))
                suffix = uuid.uuid5(uuid.NAMESPACE_OID, identity).hex[:20].upper()
                wo.update(wo_id=f"WO-K-{suffix}", channel="wecom", dispatch_result="known:pending")
                columns = [name for name in wo if not name.startswith("_")]
                with ctx.store.tx() as conn:
                    inserted = conn.execute(
                        f"INSERT OR IGNORE INTO workorders ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                        tuple(wo[name] for name in columns),
                    )
                    if not inserted.rowcount:
                        continue
                    conn.executemany("UPDATE suspects SET status='dispatched' WHERE suspect_id=?",
                                     [(sid,) for sid in g["suspect_id"]])
            else:
                ctx.store.upsert_df("workorders", pd.DataFrame([wo]))
                ctx.store.executemany("UPDATE suspects SET status=? WHERE suspect_id=?",
                                      [(SuspectStatus.DISPATCHED.value, sid) for sid in g["suspect_id"]])
            created.append(wo["wo_id"])
        return created

    def _build(self, ctx: AgentContext, station_id: str, roof: str, g: pd.DataFrame, prof: pd.DataFrame) -> Dict:
        cfg = ctx.settings
        causes = [c for c in (g["rule_cause"].tolist()) if c]
        uniq = list(dict.fromkeys(causes))
        main_cause = " / ".join(uniq) if uniq else Cause.UNKNOWN.value      # 区域工单列出全部原因
        checklist: List[str] = []
        for c in dict.fromkeys(causes):
            checklist.extend([f"[{c}] {x}" for x in CHECKLIST.get(c, CHECKLIST[Cause.UNKNOWN.value])])
        kwh_day = kwh_total = yuan_total = 0.0
        for sid in g["suspect_id"]:
            cl = LossAgent.case_loss(ctx.store, sid)
            kwh_day += cl["per_day_kwh"]; kwh_total += cl["lost_kwh"]; yuan_total += cl["lost_yuan"]
        price = cfg.loss.tou_price.get("flat", cfg.loss.default_price_yuan_per_kwh)
        repair_cost = max(cfg.loss.repair_cost_by_cause.get(c, 300.0) for c in dict.fromkeys(causes)) if causes else 300.0
        priority = kwh_day * price * cfg.loss.expected_fault_days_default / max(repair_cost, 1.0)
        strings = [s for s in g["string_id"].dropna().tolist()]
        locs = []
        for s in strings:
            if s in prof.index:
                p = prof.loc[s]
                locs.append(f"{s}（{p['inverter_id']} pv{int(p['pv_index']) if pd.notna(p['pv_index']) else '?'}，{p['roof_area'] or '位置待补'}）")
        for inv in g.loc[g["scope"] == "inverter", "inverter_id"].tolist():
            locs.append(f"逆变器 {inv}（整机）")
        symptom = "；".join(f"{r.string_id or r.inverter_id}: {r.grade}级 {r.rule_cause} 偏差 {(r.dev_today if r.dev_today is not None else float('nan')):+.1%} 持续 {r.persist_days} 天"
                            for r in g.itertuples())
        wo_id = f"WO-{ctx.run_date:%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
        return {
            "wo_id": wo_id, "station_id": station_id, "roof_area": roof,
            "suspect_ids_json": json.dumps(g["suspect_id"].tolist(), ensure_ascii=False),
            "string_ids_json": json.dumps(strings, ensure_ascii=False),
            "cause": main_cause, "symptom": symptom, "checklist_json": json.dumps(checklist, ensure_ascii=False),
            "loss_kwh_per_day": round(kwh_day, 2), "loss_kwh_total": round(kwh_total, 1), "loss_yuan_total": round(yuan_total, 1),
            "priority": round(priority, 2), "status": WorkOrderStatus.DRAFT.value, "channel": cfg.dispatch.channel,
            "dispatch_result": None, "created_at": _clock_now().isoformat(), "sent_at": None, "closed_at": None,
            "field_cause": None, "field_action": None, "field_note": None, "field_photos_json": "[]",
            "recheck_due": None, "recheck_result": None,
            "_locations": locs, "_explanations": [e for e in g["explanation"].fillna("").tolist()],
        }

    # ------------------------------------------------------------------ 渲染 / 发送
    @staticmethod
    def render(store, wo: Dict) -> str:
        prof = store.strings().set_index("string_id")
        strings = json.loads(wo["string_ids_json"])
        locs = []
        for s in strings:
            if s in prof.index:
                p = prof.loc[s]
                locs.append(f"- {s}（{p['inverter_id']} pv{int(p['pv_index']) if pd.notna(p['pv_index']) else '?'}，{p['roof_area'] or '位置待补'}）")
        expl = store.query(f"SELECT v.explanation FROM verdicts v WHERE v.suspect_id IN ({','.join('?' * len(json.loads(wo['suspect_ids_json'])))})",
                           json.loads(wo["suspect_ids_json"]))
        status_cn = {"draft": "草稿", "sent": "已派发", "done": "待复查",
                     "verified": "复查归零", "reopened": "已重开"}.get(wo["status"], wo["status"])
        lines = [
            f"## 运维工单 {wo['wo_id']}",
            f"**电站**：{wo['station_id']}　**区域**：{wo['roof_area'] or '-'}　**优先级**：{wo['priority']:.1f}　**状态**：{status_cn}",
            f"**原因假设**：{wo['cause']}",
            f"**损失**：约 {wo['loss_kwh_per_day']:.1f} kWh/天，累计 {wo['loss_kwh_total']:.0f} kWh ≈ {wo['loss_yuan_total']:.0f} 元",
            "", "**涉及组串**：", *locs, "", "**症状**：", wo["symptom"], "", "**判定依据**：",
            *[f"- {e}" for e in expl["explanation"].tolist()], "", "**检查项**：",
            *[f"{i + 1}. {c}" for i, c in enumerate(json.loads(wo["checklist_json"]))],
            "", "处理后请回填：实际原因 / 处理动作 / 照片（系统将在 3 个晴好天后自动复查偏差是否归零）",
        ]
        # 经验库：同类案例现场最后是怎么修的（来自工单回填），现场打开工单就能看到
        try:
            from ..insights import similar_actions, similar_causes
            actions = similar_actions(store, wo["cause"])
            causes = similar_causes(store, wo["cause"])
            if actions or causes:
                lines += ["", "**同类案例的现场处置（历史沉淀，供参考）**："]
                lines += [f"{i + 1}. {a['action']}（{a['n']} 次）" for i, a in enumerate(actions)]
                if causes:
                    lines.append("被人工纠正后的真实原因：" + "；".join(f"{c['cause']}（{c['n']} 次）" for c in causes))
        except Exception:
            pass
        return "\n".join(lines)

    def _channel(self, ctx: AgentContext) -> DispatchChannel:
        d = ctx.settings.dispatch
        if d.channel == "wecom" and d.wecom_webhook:
            return WeComChannel(d.wecom_webhook)
        return OutboxChannel(ctx.settings.outbox_dir)

    def send(self, ctx: AgentContext, wo_id: str, *, channel: Optional[DispatchChannel] = None) -> str:
        wo = ctx.store.query("SELECT * FROM workorders WHERE wo_id=?", (wo_id,))
        if wo.empty:
            raise KeyError(wo_id)
        wo = wo.iloc[0].to_dict()
        if wo["status"] not in (WorkOrderStatus.DRAFT.value, WorkOrderStatus.REOPENED.value):
            raise ValueError("工单当前状态不能发送")
        if channel is None and (wo.get("dispatch_result") or "").startswith("known:"):
            raise ValueError("自动工单按电站负责人群发送")
        text = self.render(ctx.store, wo)
        channel = channel or self._channel(ctx)
        result = channel.send(wo, text)
        ctx.store.execute("UPDATE workorders SET status=?, sent_at=?, dispatch_result=?, channel=? WHERE wo_id=?",
                          (WorkOrderStatus.SENT.value, _clock_now().isoformat(), result, channel.name, wo_id))
        return result

    # ------------------------------------------------------------------ 门控：误报率连续 1 个月 <10% 才放开自动派单
    def auto_gate(self, ctx: AgentContext):
        from .review import ReviewAgent
        d = ctx.settings.dispatch
        st = ReviewAgent.stats(ctx.store, days=d.auto_gate_window_days)
        if not st.get("n_reviewed") or st["n_reviewed"] < d.auto_gate_min_reviews:
            return False, f"近 {d.auto_gate_window_days} 天复核样本 {st.get('n_reviewed', 0)} < {d.auto_gate_min_reviews}"
        if (st.get("false_alarm_rate") or 1.0) > d.auto_gate_fa_rate_max:
            return False, f"误报率 {st['false_alarm_rate']:.0%} > {d.auto_gate_fa_rate_max:.0%}"
        return True, "ok"

    # ------------------------------------------------------------------ 现场回填 / 复查
    @staticmethod
    @staticmethod
    def sync_interval_cases(store, strings: List[str], done_date: date, note: str, now: Optional[datetime] = None) -> int:
        """反向桥：主链路工单回填完成后，把同一批通道的间隔 case 推进到 retest。

        两套体系以前各走各的：主链路修完、间隔侧还停在"待处理"，三天后又被 interval 通知一遍。
        这里只推进"已经在办"的 case（open/received），不新建事件。
        """
        now = now or _clock_now()
        stamp = now.isoformat(timespec="seconds")
        n = 0
        for sid in strings:
            rows = store.query(
                "SELECT e.event_id FROM interval_events e JOIN interval_cases c USING(event_id) "
                "WHERE e.target_id=? AND e.withdrawn=0 AND c.workflow IN ('open','received')", (sid,))
            for event_id in rows["event_id"].tolist():
                store.execute(
                    "UPDATE interval_cases SET workflow='retest', live=0, repaired_at=? WHERE event_id=? AND workflow IN ('open','received')",
                    (done_date.isoformat(), event_id))
                store.execute("INSERT INTO interval_actions(event_id,action,actor,note,at) VALUES (?,?,?,?,?)",
                              (event_id, "repair", "主链路工单", note, stamp))
                n += 1
        return n

    def close(store, wo_id: str, field_cause: str, field_action: str, note: str = "", photos: Optional[List[str]] = None,
              done_date: Optional[date] = None, recheck_clear_days: int = 3) -> None:
        wo = store.query("SELECT * FROM workorders WHERE wo_id=?", (wo_id,))
        if wo.empty:
            raise KeyError(wo_id)
        wo = wo.iloc[0]
        from ..clock import today as _today
        done_date = done_date or _today()
        ev = {"维修": EventType.REPAIR, "清洗": EventType.CLEANING, "更换": EventType.MODULE_REPLACE,
              "重接线": EventType.REWIRE, "换逆变器": EventType.INVERTER_REPLACE}.get(field_action, EventType.MAINTENANCE)
        strings = json.loads(wo["string_ids_json"])
        for s in strings:
            ProfileAgent.add_event(store, "string", s, ev.value, done_date, f"{wo_id} {field_cause}")
        # 反向桥：间隔侧同通道的在办 case 推进到复测，避免三天后又被 interval 通知一遍
        try:
            WorkOrderAgent.sync_interval_cases(store, strings, done_date, f"{wo_id} 现场完成：{field_cause}/{field_action} {note}".strip())
        except Exception:                      # 间隔表不存在/未启用时不影响主链路闭环
            pass
        for sid in json.loads(wo["suspect_ids_json"]):
            r = store.query("SELECT scope, inverter_id FROM suspects WHERE suspect_id=?", (sid,))
            if not r.empty and r["scope"].iloc[0] == "inverter":
                ProfileAgent.add_event(store, "inverter", r["inverter_id"].iloc[0], ev.value, done_date, f"{wo_id} {field_cause}")
        # 现场回填是最可靠的标注：按实际原因给工单里每个嫌疑写一条复核记录（原因一致→confirm，不一致→modify，"正常/误报/无异常"→reject）
        # 区域工单可能合并多个不同原因的嫌疑，一句"实际原因"不能套到每一条上：
        #   单嫌疑工单 → 按原因写 confirm/modify；多嫌疑工单 → 只给"原因与现场一致"的嫌疑写 confirm；
        #   "正常/误报/无异常" → 全部 reject；现场原因不在枚举里（自由文本）→ 不编造标注，只留在工单
        normal_words = ("正常", "误报", "无异常", "未发现")
        sids = json.loads(wo["suspect_ids_json"])
        known_causes = [c.value for c in Cause]
        is_normal = any(w in (field_cause or "") for w in normal_words)
        for sid in sids:
            r = store.query("SELECT rule_cause FROM suspects WHERE suspect_id=?", (sid,))
            if r.empty or (store.scalar("SELECT COUNT(*) FROM reviews WHERE suspect_id=? AND reviewer='field'", (sid,)) or 0):
                continue
            rule_cause = r["rule_cause"].iloc[0]
            if is_normal:
                store.execute("INSERT INTO reviews (suspect_id, reviewer, decision, true_cause, reject_reason, note, reviewed_at) VALUES (?,?,?,?,?,?,?)",
                              (sid, "field", "reject", Cause.NORMAL.value, "其他", f"{wo_id} 现场：{field_cause}", _clock_now().isoformat()))
                continue
            if field_cause not in known_causes:
                continue
            if field_cause == rule_cause:
                decision = "confirm"
            elif len(sids) == 1:
                decision = "modify"
            else:
                continue
            store.execute("INSERT INTO reviews (suspect_id, reviewer, decision, true_cause, reject_reason, note, reviewed_at) VALUES (?,?,?,?,?,?,?)",
                          (sid, "field", decision, field_cause, None, f"{wo_id} 现场：{field_cause} / {field_action}", _clock_now().isoformat()))
            if decision == "modify":
                store.execute("UPDATE suspects SET rule_cause=? WHERE suspect_id=?", (field_cause, sid))
        # closed_at 记录"现场处理日"（而非录入时刻），复查以此为起点
        closed_at = datetime.combine(done_date, _clock_now().time()).isoformat()
        store.execute(
            "UPDATE workorders SET status=?, closed_at=?, field_cause=?, field_action=?, field_note=?, field_photos_json=?, recheck_due=? WHERE wo_id=?",
            (WorkOrderStatus.DONE.value, closed_at, field_cause, field_action, note,
             json.dumps(photos or [], ensure_ascii=False), (done_date + timedelta(days=recheck_clear_days)).isoformat(), wo_id))

    def recheck(self, ctx: AgentContext) -> int:
        """done 且到复查期：处理后 ≥N 个晴好天偏差回到正常带 → verified（嫌疑 closed）；否则 reopened"""
        th, dcfg = ctx.settings.thresholds, ctx.settings.dispatch
        today = ctx.run_date.isoformat()
        wos = ctx.store.query("SELECT * FROM workorders WHERE status=? AND recheck_due<=?", (WorkOrderStatus.DONE.value, today))
        n = 0
        for wo in wos.to_dict("records"):
            closed = (wo["closed_at"] or today)[:10]
            strings = json.loads(wo["string_ids_json"])
            suspect_ids = json.loads(wo["suspect_ids_json"] or "[]")
            inv_ids = []
            if not strings and suspect_ids:
                # 整机（MPPT/逆变器级）工单没有组串列表：从嫌疑反查逆变器，用机间互比复查
                marks = ",".join("?" * len(suspect_ids))
                inv_ids = [r[0] for r in ctx.store.query(
                    f"SELECT DISTINCT inverter_id FROM suspects WHERE scope='inverter' "
                    f"AND inverter_id IS NOT NULL AND suspect_id IN ({marks})", suspect_ids).itertuples(index=False)]
            if not strings and not inv_ids:
                # 没有任何可复查的证据对象：绝不能当"已归零"把嫌疑全部关掉
                ctx.store.execute("UPDATE workorders SET recheck_due=NULL, recheck_result=? WHERE wo_id=?",
                                  (f"{today} 复查缺少证据对象，转人工", wo["wo_id"]))
                ctx.store.alert(ctx.run_date, "warn", self.name,
                                f"工单 {wo['wo_id']} 既无组串也无逆变器证据，复查转人工")
                continue
            ok_all, pending = True, False
            for s in strings:
                b = ctx.store.query("SELECT dev_today, weather_tag, zero_all_day FROM baselines bl JOIN daily_features f "
                                    "ON f.string_id=bl.string_id AND f.date=bl.date WHERE bl.string_id=? AND bl.date>? ORDER BY bl.date", (s, closed))
                clear = b[b["weather_tag"] == "clear"]
                if len(clear) < dcfg.recheck_clear_days:
                    pending = True
                    break
                recent = clear.tail(dcfg.recheck_clear_days)
                if (recent["dev_today"] <= th.normal_floor).any() or (recent["zero_all_day"] == 1).any():
                    ok_all = False
            for iid in inv_ids:
                ib = ctx.store.query(
                    "SELECT date, inv_dev, weather_tag FROM inverter_baselines WHERE inverter_id=? AND date>? ORDER BY date",
                    (iid, closed))
                clear = ib[ib["weather_tag"] == "clear"]
                if len(clear) < dcfg.recheck_clear_days:
                    pending = True
                    break
                if (clear.tail(dcfg.recheck_clear_days)["inv_dev"] <= th.normal_floor).any():
                    ok_all = False
            if pending:
                continue
            n += 1
            if ok_all:
                ctx.store.execute("UPDATE workorders SET status=?, recheck_result=? WHERE wo_id=?",
                                  (WorkOrderStatus.VERIFIED.value, f"{today} 复查：偏差归零", wo["wo_id"]))
                ctx.store.executemany("UPDATE suspects SET status=? WHERE suspect_id=?",
                                      [(SuspectStatus.CLOSED.value, sid) for sid in json.loads(wo["suspect_ids_json"])])
            else:
                ctx.store.execute("UPDATE workorders SET status=?, recheck_result=?, recheck_due=NULL WHERE wo_id=?",
                                  (WorkOrderStatus.REOPENED.value, f"{today} 复查：偏差未归零，重开", wo["wo_id"]))
                ctx.store.alert(ctx.run_date, "warn", self.name, f"工单 {wo['wo_id']} 处理后偏差未归零，已重开")
        return n
