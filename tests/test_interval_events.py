import json

import numpy as np
import pandas as pd
import pytest

from pvdiag.interval_events import IntervalEventRules, evaluate_intervals


def _frame(currents, start="2026-11-10 10:00"):
    ts = pd.date_range(start, periods=len(currents), freq="15min")
    return pd.DataFrame([
        dict(ts=t, string_id=f"s{i}", inverter_id="inv", group_key="g",
             mppt=i, current_a=v, voltage_v=500., poa_w_m2=550., observed=True,
             peer_ok=True, soft_ok=True, hard_ok=True, daylight=True, quality="valid",
             night_leak=False, night_drift=False, device_frozen=False, interpolated=False)
        for t, values in zip(ts, currents) for i, v in enumerate(values)])


def _run(f, **kw):
    return evaluate_intervals(f, station_id="S", connected_ids=kw.pop("connected_ids", set(f.string_id)),
                              unused_ids=kw.pop("unused_ids", set()), **kw)


def _of(records, kind, target="s0"):
    return [r for r in records if r["kind"] == kind and r["target_id"] == target]


def test_soft_observation_warning_and_recovery_are_idempotent():
    low = [6., 10., 10., 10.]
    f = _frame([low] * 4 + [[10.] * 4] * 8)
    early = _of(_run(f[f.ts < f.ts.min() + pd.Timedelta(minutes=30)]), "peer_current")
    assert early[0]["state"] == "observe" and early[0]["triggered_at"] is None
    before_recovery = _of(_run(f[f.ts != f.ts.max()]), "peer_current")[0]
    assert before_recovery["state"] == "warning"
    recovered = _of(_run(f.sample(frac=1, random_state=1)), "peer_current")[0]
    assert recovered["event_id"] == early[0]["event_id"]
    assert recovered["state"] == "recovered"
    assert recovered["triggered_at"] == "2026-11-10T11:00:00"
    assert recovered["evidence"]["consecutive_good"] == 8
    assert len(recovered["evidence"]["curve"]) == 12
    json.dumps(recovered, allow_nan=False)


def test_zero_needs_positive_history_measured_light_and_consecutive_real_slots():
    f = _frame([[0, 8, 9, 10]] * 3)
    assert _of(_run(f), "zero_output")[0]["state"] == "alarm"
    assert not _of(_run(f, connected_ids={"s1", "s2", "s3"}), "zero_output")
    assert not _of(_run(f, unused_ids={"s0"}), "zero_output")
    f.loc[f.ts == f.ts.unique()[1], "interpolated"] = True
    assert _of(_run(f), "zero_output")[0]["triggered_at"] is None
    f["hard_ok"] = False
    assert not _of(_run(f), "zero_output")


def test_soft_daily_accumulation_and_slots_with_missing_evidence():
    f = _frame([[6 if k % 2 == 0 else 10, 10, 10, 10] for k in range(15)])
    event = _of(_run(f), "peer_current")[0]
    assert event["state"] == "warning" and event["evidence"]["day_bad"] == 8
    f = _frame([[6., 10., 10., 10.]] * 7)
    f.loc[f.ts.isin(f.ts.unique()[[2, 5]]), "soft_ok"] = False
    assert _of(_run(f), "peer_current")[0]["state"] == "observe"


def test_checkpoint_across_midnight_and_overlap_do_not_create_second_alarm():
    f = _frame([[0, 7, 8, 9]] * 4, start="2026-11-10 23:45")
    day1 = _run(f[f.ts.dt.day == 10])
    assert _of(day1, "zero_output")[0]["state"] == "record"
    next_day = _run(f, prior=json.loads(json.dumps(day1)))
    event = _of(next_day, "zero_output")[0]
    assert event == _of(_run(f), "zero_output")[0]
    assert event["triggered_at"] == "2026-11-11T00:15:00"
    assert _of(_run(f, prior=next_day), "zero_output")[0] == event


def test_common_deviation_suppresses_single_channel_events_and_mppt_aggregates():
    f = _frame([[6, 6, 10, 10, 10, 10]] * 4)
    events = _run(f)
    assert _of(events, "group_common", "inv")[0]["state"] == "warning"
    assert not _of(events, "peer_current")
    f = _frame([[7, 10]] * 4)
    f["mppt"] = 1
    assert _of(_run(f), "mppt_imbalance")[0]["state"] == "warning"
    f["channel_is_mppt"] = True
    assert not _of(_run(f), "mppt_imbalance")
    f["channel_is_mppt"] = False
    f["clipped"] = True
    assert not _of(_run(f), "mppt_imbalance")


def test_unknown_zeros_do_not_make_healthy_peer_group_or_future_connection_proof():
    f = _frame([[0., 6., 0., 0.], [0., 7., 0., 0.], [8., 7., 0., 0.]])
    assert not _of(_run(f, connected_ids=set()), "zero_output")
    assert not _of(_run(f, connected_ids=set()), "peer_current")
    assert not _of(_run(f, connected_ids=set()), "group_common", "inv")
    f["ts"] = f.ts + pd.Timedelta(minutes=5)
    with pytest.raises(ValueError, match="15分钟"):
        _run(f)


def test_whole_station_loss_is_one_qualified_event_and_valid_return_is_required():
    f = _frame([[8., 9.]] * 8)
    f.loc[f.string_id == "s1", "inverter_id"] = "inv2"
    f[["observed", "peer_ok", "hard_ok", "soft_ok"]] = False
    f["current_a"] = np.nan
    f["quality"] = "gap"
    events = _run(f)
    assert [r["kind"] for r in events] == ["station_gap"]
    assert events[0]["state"] == "alarm"
    assert events[0]["triggered_at"] == "2026-11-10T11:15:00"
    f["daylight"] = False
    assert not _run(f)
    with pytest.raises(ValueError):
        IntervalEventRules(peer_warn=.3, peer_alarm=.1)


def test_daily_trigger_once_despite_recovery_between_bouts():
    low = [6., 10., 10., 10.]
    good = [10.] * 4
    f = _frame(([low] * 2 + [good] * 8) * 4 + [low] * 2, start="2026-11-10 07:00")
    records = _of(_run(f), "peer_current")
    sent = [r for r in records if r["triggered_at"]]
    assert len(sent) == 1 and sent[0]["state"] == "recovered"
    assert sent[0]["evidence"]["day_bad"] == 8
    assert records[-1]["state"] == "observe" and records[-1]["evidence"]["day_bad"] == 10
    before = _run(f[f.ts < f.ts.unique()[20]])
    rest = _of(_run(f[f.ts >= f.ts.unique()[20]], prior=before), "peer_current")
    assert [e["event_id"] for e in rest if e["triggered_at"]] == [sent[0]["event_id"]]


def test_one_voltage_outlier_does_not_shift_all_healthy_channels_into_group_event():
    f = _frame([[8.] * 5] * 4)
    f.loc[f.string_id == "s0", "voltage_v"] = 0
    rows = _run(f)
    assert _of(rows, "voltage_deviation")[0]["state"] == "warning"
    assert not _of(rows, "group_common", "inv")
    assert not _of(rows, "voltage_deviation", "s1")


def test_retest_admission_needs_real_independent_evidence():
    from pvdiag.interval_events import assess_retests

    points = _frame([[8., 10., 10., 10.]] * 8)
    points.loc[points.ts == points.ts.unique()[2], "soft_ok"] = False
    points.loc[points.ts == points.ts.unique()[3], "interpolated"] = True
    check = assess_retests(points, station_id="S", connected_ids=set(points.string_id), unused_ids=set(),
                           targets={("peer_current", "s0")})
    assert check["peer_current", "s0"] == {"eligible": 7, "bad": 7, "measured": 6, "daylight_expected": 8}


def test_single_bad_channel_in_a_three_group_is_not_a_common_deviation():
    """3 路通道里 1 路偏低（1/3=33%>30%）曾经被当成"同群同步偏离"，
    于是 group_common 报警而 peer_current 被抑制 —— 小站会把串级故障派成整机故障。"""
    f = _frame([[6., 10., 10.]] * 6)
    records = _run(f)
    assert _of(records, "peer_current"), "单通道偏低必须保留串级事件"
    assert not [r for r in records if r["kind"] == "group_common"]

    # 多路同时偏低才是真共模（中位数不被少数通道带偏的情形）
    g = _frame([[6., 6., 10., 10.]] * 6)
    assert [r for r in _run(g) if r["kind"] == "group_common"]


def test_known_shading_is_not_reported_as_zero_output():
    """已备案遮挡的通道在遮挡时段电流为 0 是预期的，不该天天报零电流告警。"""
    f = _frame([[0., 9., 10., 10.]] * 3)
    f["known_shading"] = False
    assert _of(_run(f), "zero_output")
    shadowed = f.copy()
    shadowed.loc[shadowed.string_id == "s0", "known_shading"] = True
    assert not _of(_run(shadowed), "zero_output")


def test_partial_zero_inside_slot_is_detected():
    """15 分钟均值会掩盖槽内掉零：0,0,8A → 均值 2.67A，zero_output 永远不触发。"""
    f = _frame([[2.67, 10., 10., 10.]] * 6)
    f["min_i"] = 0.0
    f["max_i"] = 8.0
    events = [r for r in _run(f) if r["kind"] == "partial_zero"]
    assert events and events[0]["state"] in ("observe", "warning")

    # 槽内没有掉零（min≈均值）就不该报
    g = _frame([[2.67, 10., 10., 10.]] * 6)
    g["min_i"] = 2.6
    g["max_i"] = 2.8
    assert not [r for r in _run(g) if r["kind"] == "partial_zero"]
