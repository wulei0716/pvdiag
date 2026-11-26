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
        "SELECT date, dev_today FROM baselines WHERE string_id=? AND weather_tag='clear' "
        "AND dev_today IS NOT NULL AND date<=? ORDER BY date DESC LIMIT ?",
        (string_id, through.isoformat(), clear_days))
    out: Dict[str, Any] = {"string_id": string_id, "n": int(len(rows)), "slope_pct_per_day": None,
                           "r2": None, "eta_days": None, "risk": "—", "confidence": "—",
                           "current_dev": None, "note": ""}
    if rows.empty:
        out["note"] = "没有晴好天基线样本"
        return out
    rows = rows.iloc[::-1]                                   # 时间正序
    y = rows["dev_today"].to_numpy(dtype=float) * 100.0      # 转成 % 更好读
    out["current_dev"] = round(float(y[-1]) / 100.0, 4)
    if len(y) < 4:
        out["note"] = f"晴好天样本只有 {len(y)} 天，先看图不下结论"
        return out
    # 不要用 astype("int64")：pandas 3 的 datetime64 单位可能是 us/s 而不是 ns，
    # 除以 86400e9 会把天数算成 1e-3 天，斜率放大成几千 %/天。交给 total_seconds 换算天。
    dates = pd.to_datetime(rows["date"])
    x = (dates - dates.iloc[0]).dt.total_seconds().to_numpy(dtype=float) / 86400.0
    slope, intercept = np.polyfit(x, y, 1)
    pred = slope * x + intercept
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-9 else 0.0
    out.update(slope_pct_per_day=round(float(slope), 3), r2=round(float(max(r2, 0.0)), 2),
               confidence=_confidence(len(y), max(r2, 0.0)))
    floor_pct = fault_floor * 100.0
    if y[-1] <= floor_pct:
        out.update(eta_days=0, risk="已越限", note="当前已低于故障阈值，等复核/派单即可")
        return out
    if slope >= -1e-6:
        out.update(note="近 30 个晴好天没有明显恶化趋势")
        return out
    # 趋势不稳（样本少 / R² 低）时不给"几天后失效"——那种数字会被当成承诺
    if out["confidence"] == "低":
        out.update(note=f"样本 {len(y)} 天、R² {out['r2']:.2f}，趋势不稳，只作参考不做预测")
        return out
    eta = max(1.0, (y[-1] - floor_pct) / abs(slope))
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


def case_advice(store, settings, suspect_id: str) -> Dict[str, Any]:
    """给一个案例的"预测 + 经验"建议（复核页用）。"""
    s = store.query("SELECT string_id, rule_cause, scope, grade FROM suspects WHERE suspect_id=?", (suspect_id,))
    if s.empty:
        return {}
    row = s.iloc[0]
    trend = degradation_trend(store, row["string_id"], fault_floor=settings.thresholds.fault_floor) \
        if row["string_id"] else {}
    return {"trend": trend, "actions": similar_actions(store, row["rule_cause"]),
            "causes": similar_causes(store, row["rule_cause"])}
