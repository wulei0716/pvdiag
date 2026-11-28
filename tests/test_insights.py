"""预测性维护与经验建议：趋势拟合、可信度门槛、同类处置聚合。"""
from datetime import date, timedelta

import pandas as pd

from pvdiag.config import Settings
from pvdiag.insights import case_advice, degradation_trend, risk_board, similar_actions, similar_causes
from pvdiag.storage import Store

DAY = date(2026, 11, 26)


def _env(tmp_path, devs):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    store = Store(s.db_path, s.samples_dir)
    store.execute("INSERT INTO stations (station_id,name,platform) VALUES ('S1','站','csv')")
    store.execute("INSERT INTO inverters (inverter_id,station_id) VALUES ('I','S1')")
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('s1','S1','I',1)")
    for k, dev in enumerate(devs):
        d = (DAY - timedelta(days=len(devs) - 1 - k)).isoformat()
        store.execute("INSERT INTO baselines (string_id,date,weather_tag,dev_today) VALUES ('s1',?,'clear',?)", (d, dev))
    return s, store


def test_trend_predicts_eta_with_confidence_gate(tmp_path):
    # 连续 12 天线性恶化：-1.0% → -4.3%，每天 -0.3%（尚未越限，所以能给出 ETA）
    devs = [-(0.010 + 0.003 * k) for k in range(12)]
    s, store = _env(tmp_path, devs)
    t = degradation_trend(store, "s1", through=DAY, fault_floor=-0.05)
    assert t["confidence"] in ("高", "中") and t["r2"] >= 0.9
    assert t["slope_pct_per_day"] < 0 and t["eta_days"] is not None and 0 <= t["eta_days"] <= 15
    assert t["risk"] in ("高", "中")


def test_no_prediction_when_trend_is_noise(tmp_path):
    # 三天数据来回跳：样本不足 + 拟合无意义 → 只给斜率不许给"几天后失效"
    s, store = _env(tmp_path, [-0.020, -0.031, -0.018, -0.027])
    t = degradation_trend(store, "s1", through=DAY, fault_floor=-0.05)
    assert t["confidence"] == "低" and t["eta_days"] is None and t["risk"] == "—"
    assert "不稳" in t["note"]


def test_risk_board_orders_by_urgency(tmp_path):
    devs = [-(0.040 + 0.002 * k) for k in range(10)]     # 已越限
    s, store = _env(tmp_path, devs)
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('x','s1','I','S1','2026-11-26','2026-11-20','string',"
                  "'B','未知',5,'reviewing')")
    board = risk_board(store, s, through=DAY)
    assert board and board[0]["string_id"] == "s1"
    # 越限的排在能预测的之后（它已经在处置队列里，不需要"预测"）
    assert all(r["risk"] != "已越限" for r in board[:-1])


def test_similar_actions_and_causes_from_history(tmp_path):
    s, store = _env(tmp_path, [-0.06] * 8)
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('p1','s1','I','S1','2026-11-20','2026-11-20','string',"
                  "'B','断线/未接',3,'done')")
    for k, action in enumerate(["更换MC4接头", "更换MC4接头", "紧固接线"]):
        store.execute("INSERT INTO workorders (wo_id,station_id,suspect_ids_json,string_ids_json,cause,status,"
                      "field_action) VALUES (?,?,?,?,?,?,?)",
                      (f"W{k}", "S1", '["p1"]', '["s1"]', "断线/未接", "verified", action))
    store.execute("INSERT INTO reviews (suspect_id,reviewer,decision,true_cause,reviewed_at) "
                  "VALUES ('p1','tech','modify','遮挡','2026-11-21T10:00:00')")
    assert similar_actions(store, "断线/未接")[0] == {"action": "更换MC4接头", "n": 2}
    assert similar_causes(store, "断线/未接")[0] == {"cause": "遮挡", "n": 1}
    advice = case_advice(store, s, "p1")
    assert advice["trend"]["string_id"] == "s1" and advice["actions"]


def test_similar_cases_rank_by_shape_and_rule(tmp_path):
    """相似案例按"偏差+持续天数+分级"距离排序，同规则原因优先。"""
    from pvdiag.insights import similar_cases
    s, store = _env(tmp_path, [-0.06] * 8)
    rows = [("cur", "-0.060", 5, "B", "遮挡"), ("near", "-0.062", 6, "B", "遮挡"),
            ("far", "-0.300", 30, "A", "断线/未接")]
    for sid, dev, days, grade, cause in rows:
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,dev_today,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (sid, "s1", "I", "S1", "2026-11-20", "2026-11-20", "string", grade, cause, float(dev), days, "confirmed"))
    store.execute("INSERT INTO reviews (suspect_id,reviewer,decision,true_cause,reviewed_at) "
                  "VALUES ('near','t','modify','旁路二极管','2026-11-21T10:00:00')")
    out = similar_cases(store, "cur", k=3)
    assert out and out[0]["suspect_id"] in ("near", "far")
    assert out[0]["suspect_id"] == "near", out
    assert out[0]["outcome"] == "改判" and out[0]["true_cause"] == "旁路二极管"


def test_preventive_drafts_are_created_once_and_stay_draft(tmp_path):
    from pvdiag.insights import create_preventive_drafts, preventive_candidates
    devs = [-(0.010 + 0.003 * k) for k in range(12)]     # 线性恶化、尚未越限
    s, store = _env(tmp_path, devs)
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('p','s1','I','S1','2026-11-26','2026-11-20','string',"
                  "'D','未知',3,'reviewing')")
    cand = preventive_candidates(store, s, limit=5)
    assert cand and cand[0]["string_id"] == "s1"
    ids = create_preventive_drafts(store, s, limit=5)
    assert len(ids) == 1
    row = store.query("SELECT status, dispatch_result, symptom, cause FROM workorders").iloc[0]
    assert row["status"] == "draft" and row["dispatch_result"] == "preventive:pending"
    assert "预测性维护" in row["symptom"] and row["cause"] == "组件衰减/积灰"
    assert create_preventive_drafts(store, s, limit=5) == []      # 幂等：已有工单就不再生成


def test_workorder_body_includes_field_experience_and_loss_estimate(tmp_path):
    from pvdiag.agents.workorder import WorkOrderAgent
    from pvdiag.insights import create_preventive_drafts
    devs = [-(0.010 + 0.003 * k) for k in range(12)]
    s, store = _env(tmp_path, devs)
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('p','s1','I','S1','2026-11-26','2026-11-20','string',"
                  "'B','组件衰减/积灰',3,'reviewing')")
    store.execute("INSERT INTO daily_features (string_id,date,day_energy_kwh) VALUES ('s1','2026-11-26',100.0)")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,persist_days,status) VALUES ('p0','s9','I','S1','2026-11-01','2026-11-01','string',"
                  "'B','组件衰减/积灰',3,'done')")
    store.execute("INSERT INTO workorders (wo_id,station_id,suspect_ids_json,string_ids_json,cause,status,field_action) "
                  "VALUES ('W1','S1','[\"p0\"]','[\"s9\"]','组件衰减/积灰','verified','全站清洗')")
    create_preventive_drafts(store, s, limit=5)
    wo = store.query("SELECT * FROM workorders WHERE dispatch_result='preventive:pending'").iloc[0].to_dict()
    assert wo["loss_kwh_per_day"] > 0 and wo["loss_yuan_total"] > 0        # 5% × 100 kWh
    body = WorkOrderAgent.render(store, wo)
    assert "同类案例的现场处置" in body and "全站清洗" in body


def test_confidence_calibration_detects_overconfidence(tmp_path):
    from pvdiag.insights import confidence_calibration
    s, store = _env(tmp_path, [-0.06] * 8)
    # 模型说 85%，但实际只确认了一半 → 过度自信
    plan = [(0.85, "confirm"), (0.86, "reject"), (0.88, "confirm"), (0.89, "reject"),
            (0.62, "confirm"), (0.64, "reject")]
    for i, (conf, decision) in enumerate(plan):
        store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                      "rule_cause,persist_days,status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (f"c{i}", "s1", "I", "S1", "2026-11-20", "2026-11-20", "string", "B", "遮挡", 3, "confirmed"))
        store.execute("INSERT INTO verdicts (suspect_id,cause,confidence,action,explanation,proba_json,created_at) "
                      "VALUES (?,?,?,?,?,?,?)", (f"c{i}", "遮挡", conf, "review", "x", "{}", "2026-11-20T10:00:00"))
        store.execute("INSERT INTO reviews (suspect_id,reviewer,decision,true_cause,reviewed_at) VALUES (?,?,?,?,?)",
                      (f"c{i}", "t", decision, "遮挡" if decision != "reject" else "正常·误报", "2026-11-21T10:00:00"))
    calib = confidence_calibration(store)
    assert calib["n"] == 6 and calib["buckets"]
    hi = [b for b in calib["buckets"] if b["label"].startswith("80%")][0]
    assert hi["n"] == 4 and hi["actual"] == 0.5           # 80–90% 置信，实际只对一半
    assert calib["overconfidence"] > 0.15                  # 明显过度自信


def test_cold_start_summary_counts_strings_and_gap(tmp_path):
    from pvdiag.insights import cold_start_summary
    s, store = _env(tmp_path, [-0.02] * 6)
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('s2','S1','I',2)")
    store.execute("UPDATE baselines SET baseline_n=6, cold_start=0 WHERE string_id='s1'")
    store.execute("INSERT INTO baselines (string_id,date,cold_start,baseline_n) VALUES ('s2','2026-11-26',1,2)")
    out = cold_start_summary(store, s)
    row = out["stations"][0]
    assert row["n_strings"] == 2 and row["n_cold"] == 1
    assert row["best_days"] == 6 and row["need_days"] == 0
    assert out["ready"] is False


def test_cross_station_cases_match_by_model_and_channel(tmp_path):
    """整批同型设备的同一通道号反复出问题：跨站才看得出规律。"""
    from pvdiag.insights import cross_station_cases
    s, store = _env(tmp_path, [-0.06] * 6)
    store.execute("UPDATE inverters SET model='SG110CX' WHERE inverter_id='I'")
    # 另一个站：同型号逆变器 + 同 pv_index
    store.execute("INSERT INTO stations (station_id,name) VALUES ('S2','另一个站')")
    store.execute("INSERT INTO inverters (inverter_id,station_id,model) VALUES ('I2','S2','SG110CX')")
    store.execute("INSERT INTO strings (string_id,station_id,inverter_id,pv_index) VALUES ('s2','S2','I2',1)")
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('x2','s2','I2','S2','2026-11-10','2026-11-10',"
                  "'string','B','遮挡',-0.07,3,'confirmed')")
    store.execute("INSERT INTO reviews (suspect_id,reviewer,decision,true_cause,reviewed_at) "
                  "VALUES ('x2','t','modify','旁路二极管','2026-11-11T09:00:00')")
    # 本案例
    store.execute("INSERT INTO suspects (suspect_id,string_id,inverter_id,station_id,date,first_date,scope,grade,"
                  "rule_cause,dev_today,persist_days,status) VALUES ('me','s1','I','S1','2026-11-26','2026-11-20',"
                  "'string','B','遮挡',-0.06,3,'reviewing')")
    cross = cross_station_cases(store, "me", k=3)
    assert cross and cross[0]["station_id"] == "S2" and cross[0]["pv_index"] == 1
    assert cross[0]["outcome"] == "改判" and cross[0]["true_cause"] == "旁路二极管"


def test_trend_uses_robust_slope_and_median_current(tmp_path, monkeypatch):
    """一天数据飘了（云影/离群）不该把趋势斜率放大几倍，也不该让当前值跟着跳。"""
    from datetime import date as _d, timedelta as _td
    from pvdiag.insights import degradation_trend
    s, store = _env(tmp_path, [-0.06] * 6)
    base = _d(2026, 11, 1)
    # 20 天：缓慢恶化 -0.05% → -0.25%，其中第 12 天突然 -3%（离群）
    store.execute("DELETE FROM baselines")
    for k in range(20):
        dev = -0.0005 - 0.0001 * k
        if k == 12:
            dev = -0.03
        store.execute("INSERT INTO baselines (string_id, date, weather_tag, dev_today) VALUES (?,?,?,?)",
                      ("s1", (base + _td(days=k)).isoformat(), "clear", dev))
    out = degradation_trend(store, "s1", through=(base + _td(days=20)), clear_days=30)
    assert out["slope_pct_per_day"] is not None
    # OLS 会被 -3% 拉到 -0.15%/天以上；稳健斜率应明显更小（大约 -0.01%/天）
    assert -0.03 < out["slope_pct_per_day"] < -0.005
    # 当前值取最近 3 天中位，不应等于最后一天
    assert out["current_dev"] is not None and out["current_dev"] > -0.01


def test_trend_filters_low_irradiance_outliers(tmp_path):
    """跨季节样本：低辐照晴好天不参与斜率，否则冬季几天能把趋势拉成"衰减"。"""
    from pvdiag.insights import degradation_trend
    s, store = _env(tmp_path, [])
    store.execute("DELETE FROM baselines")
    base = DAY - timedelta(days=19)
    for k in range(20):
        d = (base + timedelta(days=k)).isoformat()
        dev = -0.01 - 0.002 * k                       # 每天 -0.2%
        irr = 4.0
        if k in (6, 13):                              # 两个低辐照晴天，偏差莫名偏低
            dev = -0.06
            irr = 1.6
        store.execute("INSERT INTO baselines (string_id,date,weather_tag,dev_today) VALUES ('s1',?,'clear',?)", (d, dev))
        store.execute("INSERT INTO station_daily (station_id,date,noon_power,peak_ref,noon_cv,weather_tag,"
                      "irradiance_kwh_m2,irradiance_source) VALUES ('S1',?,10,10,0.1,'clear',?, 'measured')",
                      (d, irr))
    out = degradation_trend(store, "s1", through=DAY, clear_days=30)
    assert out["slope_pct_per_day"] is not None
    assert -0.35 < out["slope_pct_per_day"] < -0.1      # 稳健斜率约 -0.2%/天，低辐照两天不应把斜率拉大
