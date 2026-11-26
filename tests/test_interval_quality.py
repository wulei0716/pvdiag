from datetime import date

import numpy as np
import pandas as pd
import pytest

from pvdiag.interval_quality import clean_intervals, quality_summary


DAY = date(2026, 11, 15)


def station(currents, *, at="10:00", **fields):
    times = pd.date_range(f"{DAY} {at}", periods=len(next(iter(currents.values()))), freq="15min")
    rows = []
    for sid, current in currents.items():
        for n, value in enumerate(current):
            r = dict(ts=times[n], string_id=sid, current_a=value, voltage_v=400)
            r.update({k: v[n] if isinstance(v, list) else v for k, v in fields.items()})
            rows.append(r)
    profiles = pd.DataFrame({"string_id": list(currents), "inverter_id": "I", "group_key": "g"})
    return pd.DataFrame(rows), profiles


def test_clean_period_boundaries_duplicate_limits_and_energy():
    df, profiles = station({"a": [3, 4]}, poa_w_m2=500, cell_temp_c=30)
    additions = pd.DataFrame([
        dict(string_id="a", ts="2026-11-15 10:15", current_a=2, voltage_v=200),
        dict(string_id="a", ts="2026-11-15 10:20", current_a=-1, voltage_v=200),
        dict(string_id="a", ts="2026-11-15 10:25", current_a=3, voltage_v=400),
        dict(string_id="a", ts="2026-11-15 10:29", current_a=99, voltage_v=500),
        dict(string_id="a", ts="2026-11-15 10:50", current_a=4, voltage_v=300),
    ])
    profiles["input_isc_a"] = 10
    data = pd.concat([df, additions], ignore_index=True)
    data["ts"] = pd.to_datetime(data.ts, format="mixed")
    out = clean_intervals(data, profiles, DAY, through="2026-11-15 10:31")
    last = out.iloc[-1]
    assert last.ts == pd.Timestamp("2026-11-15 10:15")
    assert last.source_count == 2 and last.had_invalid == 2
    assert last.current_a == 2.5 and last.voltage_v == 300
    assert last.power_w == 800
    assert out.attrs["duplicates"] == out.attrs["future_rows"] == 1


def test_interior_interpolation_full_gaps_quality_and_no_zero_substitution():
    df, p = station({"a": [2, 3, None, None, 6, None, None, None, 7, None]})
    out = clean_intervals(df, p, DAY)
    q = out.set_index("ts").between_time("10:00", "12:15")
    assert q.interpolated.to_list() == [False, False, True, True, False, False, False, False, False, False]
    assert q.current_a.iloc[2:4].tolist() == [4, 5]
    assert q.current_a.iloc[5:8].isna().all()
    assert not q.hard_ok.any()
    s = quality_summary(out).iloc[0]
    assert s.expected == 96 and s.received == 4 and s.interpolated_slots == 2
    assert s.completeness == 4 / 96


def test_device_freeze_is_causal_zero_preserved_and_gaps_break_freeze():
    df, p = station({"a": [2, 2, 2, 3, None, 3], "b": [0, 0, 0, 0, 0, 0],
                     "c": [3, 4, 5, 6, 7, 8]}, poa_w_m2=500)
    p.loc[p.string_id == "c", "inverter_id"] = "J"
    o = clean_intervals(df, p, DAY)
    q = o.set_index("ts").between_time("10:00", "11:15")
    assert q[q.string_id.eq("b")].device_frozen.tolist() == [False, False, True, False, False, False]
    assert not q[q.string_id.eq("c")].device_frozen.any()
    b = q[q.string_id.eq("b")]
    assert b.iloc[1].hard_ok and b.iloc[1].current_a == 0
    assert not b.iloc[2].peer_ok and b.iloc[2].quality == "frozen"
    assert not q[q.string_id.eq("a")].iloc[-1].device_frozen


def test_exemptions_irradiance_normalization_and_peer_only():
    df, p = station({"a": [2, 3, 3.5, 4, 4.5, 5, 5.5, 6]}, poa_w_m2=[500, 25, 60, 500, 500, 500, 500, 500],
                    cell_temp_c=35, estimated=[0, 0, 0, 1, 0, 0, 0, 0],
                    maintenance=[0, 0, 0, 0, 1, 0, 0, 0], clipped=[0, 0, 0, 0, 0, 1, 0, 0])
    q = clean_intervals(df, p, DAY).set_index("ts").between_time("10:00", "11:45")
    assert q.quality.tolist() == ["transition", "low-irr", "valid", "estimated", "maintenance",
                                  "clipped", "valid", "transition"]
    assert not q.iloc[1].peer_ok and q.iloc[2].hard_ok and not q.iloc[2].soft_ok
    assert q.iloc[3].peer_ok and not q.iloc[3].theory_ok
    assert not q.iloc[4].hard_ok and not q.iloc[4].soft_ok
    assert q.iloc[5].soft_ok and not q.iloc[5].theory_ok
    assert q.iloc[6].istc_a == pytest.approx(5.5 * 2 * 1.005)
    q = clean_intervals(df.drop(columns="poa_w_m2"), p, DAY).set_index("ts").between_time("10:00", "11:45")
    assert q.iloc[6].peer_ok and not q.iloc[6].theory_ok and np.isnan(q.iloc[6].istc_a)


def test_night_drift_and_leak_need_concurrent_observations_and_topology():
    df, p = station({"a": [0.04] * 7, "b": [0.05, 0.04, 0.04, 0, 0, 0, np.nan]}, at="00:00", poa_w_m2=80)
    p["combiner_id"] = "box"
    q = clean_intervals(df, p, DAY)
    a = q[q.string_id.eq("a")].iloc[:7]
    assert a.night_drift.tolist() == [False, False, True, False, False, False, False]
    assert a.night_leak.tolist() == [False, False, False, False, False, True, False]
    assert a.night_leak_periods.tolist() == [0, 0, 0, 1, 2, 3, 0]
    assert a.irradiance_suspect.all() and not a.soft_ok.any()
    assert not clean_intervals(df, p.drop(columns="combiner_id"), DAY).night_leak.any()


def test_no_samples_and_censored_day():
    _, p = station({"a": [1], "b": [2]})
    q = clean_intervals(pd.DataFrame(), p, DAY, through="2026-11-15T00:14:59+00:00")
    assert len(q) == 2 * 32  # UTC -> 08:14:59 in Asia/Shanghai; final complete slot starts at 07:45
    assert q.quality.eq("gap").all() and q.current_a.isna().all()
    assert not q.peer_ok.any() and not q.gap_alarm.any()
    assert quality_summary(q).received.sum() == 0


def test_multi_source_priority_fallback_and_disagreement_are_auditable():
    df, p = station({"a": [2, 3, 4]})
    df["source_type"] = "cloud"
    primary = df.assign(source_type="combiner", current_a=[2.5, -1.0, 4], clock_offset_s=[2, 2, -7])
    out = clean_intervals(pd.concat([df, primary]), p, DAY)
    q = out.set_index("ts").between_time("10:00", "10:30")
    assert q.current_a.tolist() == [2.5, 3, 4]
    assert q.source_type.tolist() == ["combiner", "cloud", "combiner"]
    assert q.source_fallback.tolist() == [False, True, False]
    assert q.multi_source_conflict.tolist() == [True, False, False]
    assert q.clock_skew.tolist() == [False, False, True]
    assert out.attrs["duplicates"] == 0
    summary = quality_summary(out).iloc[0]
    assert summary.conflict_slots == summary.clock_skew_slots == summary.source_fallback_slots == 1


def test_clipped_curtailment_is_not_reported_as_frozen_sensor():
    """中午限发/恒流被限 ≠ 传感器冻结。

    原来 `positive` 没排除 clipped，且 quality 判定里 frozen 优先于 clipped：
    限发时段电流恒定 → 被判 frozen → 同逆变器所有通道被传播成 frozen → 互比证据全部消失。
    """
    df, profiles = station({"a": [4, 4, 4, 4], "b": [5, 5, 5, 5]}, poa_w_m2=600, cell_temp_c=30)
    df["clipped"] = 0
    df.loc[df.string_id == "a", "clipped"] = 1
    result = clean_intervals(df, profiles, DAY, through="2026-11-15 11:00")
    # 只看有采样的 4 个日间槽（网格里没数据的槽会是 gap）
    out = result[result.daylight & (result.ts >= pd.Timestamp("2026-11-15 10:00"))].set_index(["string_id", "ts"])
    # 被限发的通道：不判冻结（前两槽是进入平顶/限发识别阶段，末两槽稳定为 clipped）
    assert not (out.loc["a"].quality == "frozen").any(), out.loc["a"].quality.tolist()
    assert out.loc["a"].quality.iloc[-1] == "clipped"
    # 同机真正"读数一动不动"的通道仍然判 frozen（连续 3 槽后才成立）
    assert set(out.loc["b"].quality.iloc[-2:]) == {"frozen"}, out.loc["b"].quality.tolist()
