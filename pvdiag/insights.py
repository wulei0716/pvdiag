"""预测性维护与经验处置建议（无外网、无大模型，纯统计 + 历史沉淀）。

一线会问的两个问题：
1. 「这个串还要多久掉到阈值以下？」—— 近 N 个晴好天的互比偏差做稳健线性回归，
   给出斜率（%/天）、R²、预计跌破 fault_floor 的天数，以及可信度。
   比"当前偏差 -6%"更有用的信息是"它正在以 0.3%/天的速度恶化"。
2. 「上次同样的问题，现场怎么修的？」—— 把历史工单的现场动作（field_action）
   和复核结论（true_cause）按同类规则原因聚合，给出"最常见处置 + 样本数"。

两条都只读库，不做任何外部调用；数据不足时明确返回"无法预测"，不硬凑结论。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

# 风险分级：预计多少天内会跌破阈值
RISK_BANDS = ((7, "高"), (30, "中"), (90, "低"))


def _confidence(n: int, r2: float) -> str:
    if n >= 10 and r2 >= 0.5:
        return "高"
    if n >= 6 and r2 >= 0.3:
        return "中"
    return "低"


def degradation_trend(store, string_id: str, *, through: Optional[date] = None, lookback_days: int = 45,
                      clear_days: int = 30, fault_floor: float = -0.05) -> Dict[str, Any]:
    """对一条组串的晴好天互比偏差做线性趋势拟合，给出"预计几天后跌破阈值"。"""
    through = through or date.today()
    rows = store.query(
        "SELECT b.date, b.dev_today, sd.irradiance_kwh_m2 irr FROM baselines b "
        "LEFT JOIN strings st ON st.string_id=b.string_id "
        "LEFT JOIN station_daily sd ON sd.station_id=st.station_id AND sd.date=b.date "
        "WHERE b.string_id=? AND b.weather_tag='clear' AND b.dev_today IS NOT NULL AND b.date<=? "
        "ORDER BY b.date DESC LIMIT ?",
        (string_id, through.isoformat(), clear_days))
    out: Dict[str, Any] = {"string_id": string_id, "n": int(len(rows)), "slope_pct_per_day": None,
                           "r2": None, "eta_days": None, "risk": "—", "confidence": "—",
                           "current_dev": None, "note": ""}
    if rows.empty:
        out["note"] = "没有晴好天基线样本"
        return out
    rows = rows.iloc[::-1]                                   # 时间正序
    # 季节/辐照可比性：只保留辐照落在窗口 0.6~1.4 倍中位数的晴好天。
    # 冬天一个低辐照晴天和夏天的晴天不可直接比（组件温度、入射角都不同），
    # 不筛的话跨季节样本会把斜率拉偏；没有辐照数据时退回全部样本（保持旧行为）。
    irr = pd.to_numeric(rows.get("irr"), errors="coerce") if "irr" in rows else None
    if irr is not None and irr.notna().sum() >= max(4, len(rows) // 2):
        med = float(irr.median())
        if med > 0:
            keep = irr.isna() | irr.between(med * 0.6, med * 1.4)
            if int(keep.sum()) >= 4:
                rows = rows[keep].reset_index(drop=True)
    y = rows["dev_today"].to_numpy(dtype=float) * 100.0      # 转成 % 更好读
    out["current_dev"] = round(float(y[-1]) / 100.0, 4)
    if len(y) < 4:
        out["note"] = f"晴好天样本只有 {len(y)} 天，先看图不下结论"
        return out
    # 不要用 astype("int64")：pandas 3 的 datetime64 单位可能是 us/s 而不是 ns，
    # 除以 86400e9 会把天数算成 1e-3 天，斜率放大成几千 %/天。交给 total_seconds 换算天。
    dates = pd.to_datetime(rows["date"])
    x = (dates - dates.iloc[0]).dt.total_seconds().to_numpy(dtype=float) / 86400.0
    # 稳健斜率（Theil–Sen：两两斜率取中位）而不是最小二乘——个别"那天云飘过来了"的离群点
    # 或跨季节的辐照差会把 OLS 斜率拉偏几倍，预测天数就变成了假承诺。
    xs, ys = x.tolist(), y.tolist()
    pair_slopes = [(ys[j] - ys[i]) / (xs[j] - xs[i]) for i in range(len(xs)) for j in range(i + 1, len(xs))
                   if xs[j] != xs[i]]
    slope = float(np.median(pair_slopes)) if pair_slopes else float(np.polyfit(x, y, 1)[0])
    ols_slope, intercept = np.polyfit(x, y, 1)
    pred = ols_slope * x + intercept
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-9 else 0.0
    # 当前值用最近 3 个晴好天的中位，避免最后一天抖动改变风险结论
    current = float(np.median(y[-3:])) if len(y) >= 3 else float(y[-1])
    out["current_dev"] = round(current / 100.0, 4)
    out.update(slope_pct_per_day=round(float(slope), 3), r2=round(float(max(r2, 0.0)), 2),
               confidence=_confidence(len(y), max(r2, 0.0)))
    if abs(slope - float(ols_slope)) > max(0.05, abs(float(ols_slope)) * 0.5):
        out["note"] = "趋势受个别离群天影响较大（已用稳健斜率）"
    floor_pct = fault_floor * 100.0
    if current <= floor_pct:
        out.update(eta_days=0, risk="已越限", note="当前已低于故障阈值，等复核/派单即可")
        return out
    if slope >= -1e-6:
        out.update(note="近 30 个晴好天没有明显恶化趋势")
        return out
    # 趋势不稳（样本少 / R² 低）时不给"几天后失效"——那种数字会被当成承诺
    if out["confidence"] == "低":
        out.update(note=f"样本 {len(y)} 天、R² {out['r2']:.2f}，趋势不稳，只作参考不做预测")
        return out
    eta = max(1.0, (current - floor_pct) / abs(slope))
    if eta > 365:
        out.update(note=f"按当前速度约 {eta:.0f} 天后才会跌破，暂不构成近期风险")
        return out
    out["eta_days"] = int(round(eta))
    out["risk"] = next((band for days, band in RISK_BANDS if eta <= days), "低")
    if out["eta_days"] <= 1:
        out["note"] = "按当前恶化速度已经贴近阈值，建议并入本轮派单"
    return out


def similar_actions(store, rule_cause: str, *, limit: int = 5) -> List[Dict[str, Any]]:
    """同类历史案例的现场处置动作（来自工单回填），按出现次数降序。"""
    if not rule_cause:
        return []
    rows = store.query(
        "SELECT w.field_action AS action, COUNT(*) AS n FROM workorders w, json_each(w.suspect_ids_json) j "
        "JOIN suspects s ON s.suspect_id=j.value "
        "WHERE s.rule_cause=? AND w.field_action IS NOT NULL AND TRIM(w.field_action)<>'' "
        "GROUP BY w.field_action ORDER BY n DESC LIMIT ?", (rule_cause, limit))
    return [{"action": r.action, "n": int(r.n)} for r in rows.itertuples()]


def similar_causes(store, rule_cause: str, *, limit: int = 5) -> List[Dict[str, Any]]:
    """同类案例经人工修改后的"真实原因"，用来判断规则原因准不准。"""
    if not rule_cause:
        return []
    rows = store.query(
        "SELECT r.true_cause AS cause, COUNT(*) AS n FROM reviews r JOIN suspects s ON s.suspect_id=r.suspect_id "
        "WHERE s.rule_cause=? AND r.decision='modify' AND r.true_cause IS NOT NULL AND r.true_cause<>? "
        "GROUP BY r.true_cause ORDER BY n DESC LIMIT ?", (rule_cause, rule_cause, limit))
    return [{"cause": r.cause, "n": int(r.n)} for r in rows.itertuples()]


def risk_board(store, settings, *, through: Optional[date] = None, limit: int = 10) -> List[Dict[str, Any]]:
    """在办案例里"最先会出事"的组串：按预计跌破天数排序（已越限排最前）。"""
    through = through or date.today()
    active = store.query(
        "SELECT DISTINCT s.string_id FROM suspects s WHERE s.scope='string' "
        "AND s.status IN ('open','reviewing','confirmed','dispatched') AND s.string_id IS NOT NULL")
    out = []
    for sid in active["string_id"].tolist():
        trend = degradation_trend(store, sid, through=through,
                                  fault_floor=settings.thresholds.fault_floor)
        if trend["eta_days"] is None and trend["risk"] != "已越限":
            continue
        out.append(trend)
    # 能预测的排前面（按还剩几天），已经越限的本来就该在处置队列里，放最后
    out.sort(key=lambda t: (0 if t["eta_days"] is not None and t["risk"] != "已越限" else 1,
                            t["eta_days"] if t["eta_days"] is not None else 10 ** 6))
    return out[:limit]


_GRADE_ORD = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4}


def similar_cases(store, suspect_id: str, *, k: int = 5) -> List[Dict[str, Any]]:
    """历史相似案例：按"偏差 + 持续天数 + 分级"做标准化距离，取最近 k 个已复核案例。

    用途：复核员看到"这个串和半年前那 5 个长得很像，现场查出来是接头氧化"，
    比任何模型解释都直接。数据不足时返回空，不硬凑。
    """
    cur = store.query("SELECT suspect_id, rule_cause, grade, dev_today, persist_days FROM suspects WHERE suspect_id=?",
                      (suspect_id,))
    if cur.empty:
        return []
    c = cur.iloc[0]
    base_dev = float(c["dev_today"]) if pd.notna(c["dev_today"]) else 0.0
    base_days = float(c["persist_days"] or 0)
    base_grade = _GRADE_ORD.get(str(c["grade"]), 4)
    rows = store.query(
        "SELECT s.suspect_id, s.string_id, s.rule_cause, s.grade, s.dev_today, s.persist_days, s.date, "
        "r.decision, r.true_cause FROM suspects s JOIN reviews r ON r.suspect_id=s.suspect_id "
        "WHERE s.suspect_id<>? AND r.decision IN ('confirm','modify','reject')", (suspect_id,))
    if rows.empty:
        return []
    out = []
    for r in rows.itertuples():
        dev = float(r.dev_today) if pd.notna(r.dev_today) else 0.0
        days = float(r.persist_days or 0)
        grade = _GRADE_ORD.get(str(r.grade), 4)
        dist = abs(dev - base_dev) / 0.03 + abs(days - base_days) / 3.0 + abs(grade - base_grade) * 1.5
        if r.rule_cause == c["rule_cause"]:
            dist -= 1.0                       # 同一规则原因优先
        outcome = {"confirm": "确认", "modify": "改判", "reject": "驳回"}.get(str(r.decision), str(r.decision))
        out.append({"suspect_id": r.suspect_id, "string_id": r.string_id, "date": str(r.date),
                    "dev": round(dev, 4), "grade": r.grade, "rule_cause": r.rule_cause,
                    "outcome": outcome, "true_cause": r.true_cause, "dist": round(dist, 2)})
    out.sort(key=lambda x: x["dist"])
    return out[:k]


def preventive_candidates(store, settings, *, limit: int = 10, max_eta_days: int = 30) -> List[Dict[str, Any]]:
    """还没派单、但按趋势 30 天内会跌破阈值的通道 —— 预防性维护的对象。"""
    rows = risk_board(store, settings, limit=limit * 3)
    out = []
    for r in rows:
        if r["risk"] not in ("高", "中") or r["eta_days"] is None or r["eta_days"] > max_eta_days:
            continue
        exists = store.scalar(
            "SELECT COUNT(*) FROM workorders WHERE status IN ('draft','sent','done','reopened') "
            "AND string_ids_json LIKE ?", (f"%{r['string_id']}%",))
        if exists:
            continue
        r["actions"] = similar_actions(store, "")[:0]
        out.append(r)
        if len(out) >= limit:
            break
    return out


def create_preventive_drafts(store, settings, *, limit: int = 10, max_eta_days: int = 30) -> List[str]:
    """给"预测会坏"的通道生成**草稿**工单（status=draft，不自动派发），等人工确认。

    只在还没有工单的情况下生成；`dispatch_result='preventive:pending'` 作为标记，
    便于在工单列表里区分"预测性维护"和"已经出问题"。
    """
    created = []
    for r in preventive_candidates(store, settings, limit=limit, max_eta_days=max_eta_days):
        sid = r["string_id"]
        prof = store.query("SELECT inverter_id, roof_area FROM strings WHERE string_id=?", (sid,))
        inv = prof["inverter_id"].iloc[0] if not prof.empty else ""
        roof = (prof["roof_area"].iloc[0] if not prof.empty else "") or "位置待补"
        wo_id = "WO-P-" + pd.util.hash_pandas_object(pd.Series([sid]), index=False).iloc[0].astype(str)[:12] \
            if hasattr(pd.util, "hash_pandas_object") else f"WO-P-{abs(hash(sid)) % 10**12}"
        symptom = (f"预测性维护：近 {r['n']} 个晴好天偏差以 {r['slope_pct_per_day']:.2f}%/天恶化"
                   f"（R²={r['r2']}，可信度 {r['confidence']}），预计 {r['eta_days']} 天后跌破阈值")
        checklist = ["核对组件表面清洁度与遮挡变化", "检查该串 MC4 接头/保险丝是否发热变色",
                     "对比同机其它串电压确认串长一致", "处理后连续 2 个晴好天复查偏差是否回升"]
        # 估算不修的代价：按"掉到阈值 −5%"折算到该串最近一个晴好天的发电量
        energy = store.scalar("SELECT day_energy_kwh FROM daily_features WHERE string_id=? AND day_energy_kwh>0 "
                              "ORDER BY date DESC LIMIT 1", (sid,))
        price = settings.loss.tou_price.get("flat", settings.loss.default_price_yuan_per_kwh)
        kwh_day = round(float(energy) * 0.05, 2) if energy else 0.0
        kwh_total = round(kwh_day * settings.loss.expected_fault_days_default, 1)
        yuan_total = round(kwh_total * price, 1)
        store.execute(
            "INSERT INTO workorders (wo_id,station_id,roof_area,suspect_ids_json,string_ids_json,cause,symptom,"
            "checklist_json,loss_kwh_per_day,loss_kwh_total,loss_yuan_total,priority,status,channel,dispatch_result,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (wo_id, store.scalar("SELECT station_id FROM strings WHERE string_id=?", (sid,)), roof, "[]",
             pd.Series([sid]).to_json(orient="values", force_ascii=False),
             "组件衰减/积灰", symptom, pd.Series(checklist).to_json(orient="values", force_ascii=False),
             kwh_day, kwh_total, yuan_total, float(max(30 - (r["eta_days"] or 30), 0)), "draft", "dryrun",
             "preventive:pending", datetime.now().isoformat(timespec="seconds")))
        created.append(wo_id)
    return created


def confidence_calibration(store, *, buckets: int = 5) -> Dict[str, Any]:
    """模型置信度校准：按置信分桶看实际确认率。

    如果"80–90% 置信"的那一桶实际只有 55% 被确认，说明模型过度自信——
    这时不该让它自动派单。没有复核样本时返回空，不硬造数字。
    """
    rows = store.query(
        "SELECT v.confidence c, r.decision d FROM verdicts v JOIN reviews r ON r.suspect_id=v.suspect_id "
        "WHERE r.decision IN ('confirm','modify','reject') AND v.confidence IS NOT NULL")
    out: Dict[str, Any] = {"n": int(len(rows)), "buckets": [], "overconfidence": None, "mean_conf": None, "actual": None}
    if rows.empty:
        return out
    conf = rows["c"].astype(float)
    correct = rows["d"].isin(["confirm", "modify"]).astype(int)
    edges = [0.5 + i * (1 - 0.5) / buckets for i in range(buckets + 1)]
    for i in range(buckets):
        lo, hi = edges[i], edges[i + 1]
        mask = (conf >= lo) & (conf < hi if i < buckets - 1 else conf <= hi)
        n = int(mask.sum())
        if not n:
            continue
        out["buckets"].append({"label": f"{lo:.0%}–{hi:.0%}", "n": n,
                               "actual": round(float(correct[mask].mean()), 3),
                               "mean_conf": round(float(conf[mask].mean()), 3)})
    out["mean_conf"] = round(float(conf.mean()), 3)
    out["actual"] = round(float(correct.mean()), 3)
    out["overconfidence"] = round(out["mean_conf"] - out["actual"], 3)
    return out


def cold_start_summary(store, settings) -> Dict[str, Any]:
    """冷启动盘点：有多少串的晴好天基线样本还不够（此时分级只到 D，结论偏保守）。

    交付初期最常见的疑问是"为什么系统什么都不报"——多半是全站还在冷启动。
    这里按站给出：串数、冷启动串数、样本中位数、还差几天。
    """
    need = int(settings.baseline.min_clear_days)
    rows = store.query(
        "SELECT s.station_id, COUNT(*) n, SUM(CASE WHEN b.cold_start=1 THEN 1 ELSE 0 END) cold, "
        "MAX(b.baseline_n) best, AVG(b.baseline_n) avg_n "
        "FROM strings s LEFT JOIN baselines b ON b.string_id=s.string_id "
        "WHERE b.date = (SELECT MAX(date) FROM baselines) GROUP BY s.station_id")
    stations = []
    for r in rows.itertuples():
        n = int(r.n or 0)
        cold = int(r.cold or 0)
        stations.append({"station_id": r.station_id, "n_strings": n, "n_cold": cold,
                         "cold_ratio": round(cold / n, 3) if n else 0.0,
                         "best_days": int(r.best or 0),
                         "avg_days": round(float(r.avg_n or 0), 1),
                         "need_days": max(need - int(r.best or 0), 0)})
    total = sum(s["n_cold"] for s in stations)
    return {"stations": stations, "n_cold": total, "min_clear_days": need,
            "ready": bool(stations) and all(s["n_cold"] == 0 for s in stations)}


def cross_station_cases(store, suspect_id: str, *, k: int = 5) -> List[Dict[str, Any]]:
    """跨站参照：同一逆变器型号 + 同一通道号（pv_index）在其他电站的历史结局。

    整批同型设备的同一位置反复出问题（比如某个型号的 3 号 MPPT、或同一施工队的接线习惯），
    同站历史看不出规律，跨站才看得出来。只返回有复核结论的案例。
    """
    cur = store.query(
        "SELECT s.station_id, s.string_id, s.rule_cause, s.grade, s.dev_today, st.inverter_id "
        "FROM suspects s JOIN strings st ON st.string_id = s.string_id WHERE s.suspect_id=?", (suspect_id,))
    if cur.empty or not cur["inverter_id"].iloc[0]:
        return []
    me = cur.iloc[0]
    meta = store.query("SELECT pv_index FROM strings WHERE string_id=?", (me["string_id"],))
    if meta.empty or pd.isna(meta["pv_index"].iloc[0]):
        return []
    pv = int(meta["pv_index"].iloc[0])
    model = store.scalar("SELECT model FROM inverters WHERE inverter_id=?", (me["inverter_id"],))
    if not model:
        return []
    rows = store.query(
        "SELECT s.suspect_id, s.station_id, s.string_id, s.rule_cause, s.grade, s.dev_today, s.date, "
        "r.decision, r.true_cause FROM suspects s "
        "JOIN reviews r ON r.suspect_id = s.suspect_id "
        "JOIN strings st ON st.string_id = s.string_id "
        "JOIN inverters i ON i.inverter_id = st.inverter_id "
        "WHERE i.model=? AND st.pv_index=? AND s.station_id<>? "
        "AND r.decision IN ('confirm','modify','reject') ORDER BY s.date DESC LIMIT ?",
        (model, pv, me["station_id"], k * 4))
    out, seen = [], set()
    for r in rows.itertuples():
        if r.station_id in seen:
            continue                      # 每站只取最近一条，避免同一站刷屏
        seen.add(r.station_id)
        out.append({"station_id": r.station_id, "string_id": r.string_id, "date": str(r.date),
                    "grade": r.grade, "rule_cause": r.rule_cause,
                    "dev": round(float(r.dev_today), 4) if pd.notna(r.dev_today) else None,
                    "outcome": {"confirm": "确认", "modify": "改判", "reject": "驳回"}.get(str(r.decision), r.decision),
                    "true_cause": r.true_cause, "model": model, "pv_index": pv})
        if len(out) >= k:
            break
    return out


def case_advice(store, settings, suspect_id: str) -> Dict[str, Any]:
    """给一个案例的"预测 + 经验"建议（复核页用）。"""
    s = store.query("SELECT string_id, rule_cause, scope, grade FROM suspects WHERE suspect_id=?", (suspect_id,))
    if s.empty:
        return {}
    row = s.iloc[0]
    trend = degradation_trend(store, row["string_id"], fault_floor=settings.thresholds.fault_floor) \
        if row["string_id"] else {}
    return {"trend": trend, "actions": similar_actions(store, row["rule_cause"]),
            "causes": similar_causes(store, row["rule_cause"]),
            "similar": similar_cases(store, suspect_id),
            "cross": cross_station_cases(store, suspect_id)}
