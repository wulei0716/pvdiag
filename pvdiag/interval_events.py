"""Deterministic decisions on closed 15-minute historical telemetry intervals."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, model_validator


class IntervalEventRules(BaseModel):
    zero_current_a: float = Field(0.5, gt=0)
    hard_irradiance_w_m2: float = Field(200, gt=0)
    peer_warn: float = Field(0.15, gt=0, lt=1)
    peer_alarm: float = Field(0.20, gt=0, lt=1)
    mppt_warn: float = Field(0.08, gt=0, lt=1)
    mppt_alarm: float = Field(0.10, gt=0, lt=1)
    voltage_warn: float = Field(0.08, gt=0, lt=1)
    voltage_alarm: float = Field(0.10, gt=0, lt=1)
    min_group: int = Field(3, ge=3)
    common_fraction: float = Field(0.30, gt=0, le=1)
    observe_slots: int = Field(2, ge=1)
    warning_slots: int = Field(4, ge=1)
    daily_warning_slots: int = Field(8, ge=1)
    clear_slots: int = Field(8, ge=1)
    zero_slots: int = Field(2, ge=1)
    # 15 分钟均值会掩盖槽内掉零（5 分钟采样 0,0,8A → 均值 2.67A）。min_i/均值 低于此比例视为"槽内掉零"
    partial_zero_ratio: float = Field(0.15, ge=0, lt=1)
    disconnect_slots: int = Field(5, ge=1)

    @model_validator(mode="after")
    def ordered_thresholds(self):
        if self.observe_slots > self.warning_slots or self.daily_warning_slots < self.observe_slots:
            raise ValueError("预警周期数须大于或等于观察周期数")
        for rule in ("peer", "mppt", "voltage"):
            if getattr(self, rule + "_alarm") < getattr(self, rule + "_warn"):
                raise ValueError("告警阈值须大于或等于预警阈值")
        return self


@dataclass(frozen=True)
class Rule:
    kind: str
    label: str
    scope: str
    unit: str
    severity: int
    # Immediate rules already received qualified consecutive evidence from cleaning.
    hard_slots: int = 0
    delivery: str = "immediate"


def _signal(rows, target, eligible, bad, current, reference, value, threshold, alarm=None):
    """Keep one observation per asset and slot, including holes that interrupt streaks."""
    out = rows[["ts", "inverter_id"]].copy()
    out["target_id"] = target
    out["eligible"] = eligible
    out["bad"] = bad
    out["current"] = current
    out["reference"] = reference
    out["value"] = value
    out["threshold"] = threshold
    out["alarm_line"] = alarm
    out["interpolated"] = rows["interpolated"] if "interpolated" in rows else False
    out["measurement_level"] = rows["measurement_level"] if "measurement_level" in rows else ""
    return out


def _signals(f, station_id, cfg):
    # Connected IDs describe evidence *before* the supplied window. Prove newly
    # producing channels only from samples at or before the current slot.
    trustworthy = f.peer_ok & f.observed & ~f.interpolated
    producing = trustworthy & (f.current_a >= cfg.zero_current_a)
    f["connected"] |= producing.groupby(f.string_id).cummax()
    f["measurement_level"] = np.where(f.channel_is_mppt, "mppt", "string")
    f["production_peer"] = (producing & f.connected).groupby([f.ts, f.inverter_id]).transform("any")
    f["usable"] = f.connected & ~f.offline & ~f.device_frozen
    f["raw_good"] = f.observed & ~f.interpolated
    hard = f.usable & f.hard_ok & f.raw_good & (f.poa_w_m2 > cfg.hard_irradiance_w_m2) & ~f.known_shading
    hard &= f.current_a.notna() & (f.production_peer | (f.current_a >= cfg.zero_current_a))
    zero = f.current_a < cfg.zero_current_a
    peer_amp = f.current_a.where(producing & f.connected).groupby([f.ts, f.inverter_id]).transform("median")
    hard_signal = _signal(f, f.string_id, hard, zero, f.current_a, peer_amp, f.current_a, cfg.zero_current_a)
    hard_signal["poa_w_m2"] = f.poa_w_m2
    yield Rule("zero_output", "有实测辐照的已接入通道零电流", "string", "A", 1, cfg.zero_slots), hard_signal

    # 槽内掉零：均值看起来正常，但槽里出现过零电流采样（间歇掉串/拉弧/采集丢点）。
    # 单独一条规则，不改动 zero_output 的语义——避免把"整槽为零"和"槽内闪断"混为一谈。
    if "min_i" in f:
        partial = (f.usable & f.hard_ok & f.raw_good & (f.poa_w_m2 > cfg.hard_irradiance_w_m2)
                   & f.current_a.notna() & (f.current_a >= cfg.zero_current_a))
        ratio = f.min_i / f.current_a.where(f.current_a > 0)
        partial &= ratio.lt(cfg.partial_zero_ratio).fillna(False)
        yield Rule("partial_zero", "槽内出现零电流采样（间歇掉串/拉弧）", "string", "ratio", 2), _signal(
            f, f.string_id, partial, partial, ratio, 1., ratio, cfg.partial_zero_ratio)

    # Only compare like channel topology and normalized current on the same unit.
    # A group cannot mix STC current from some channels with raw current from others.
    keys = [f.ts, f.inverter_id, f.group_key, f.measurement_level, f.device_type]
    soft = f.usable & f.soft_ok & f.group_key.notna() & f.group_key.ne("") & ~f.known_shading
    # Prefer STC only when every eligible group member has the measured inputs.
    normalized = f.current_a / f.n_parallel
    missing_stc = (soft & f.istc_a.isna()).groupby(keys).transform("any")
    amps = normalized.where(missing_stc, f.istc_a / f.n_parallel).where(soft)
    peers = amps.groupby(keys)
    count = peers.transform("count")
    imed = peers.transform("median")
    current_ok = soft & (count >= cfg.min_group) & (imed >= cfg.zero_current_a) & amps.notna()
    idev = (1 - amps / imed.where(imed > 0)).clip(lower=0)
    current_bad = current_ok & (idev > cfg.peer_warn)

    volts = f.voltage_v.where(soft & (f.voltage_v >= 0))
    vpeers = volts.groupby(keys)
    vref = vpeers.transform("mean")
    voltage_ok = soft & (vpeers.transform("count") >= cfg.min_group) & (vref > 0) & volts.notna()
    vdev = (volts / vref.where(vref > 0) - 1).abs()
    # A single extreme channel shifts the arithmetic mean itself. Require agreement
    # with the group median before treating another channel as synchronously abnormal.
    vmedian = vpeers.transform("median")
    median_dev = (volts / vmedian.where(vmedian > 0) - 1).abs()
    voltage_bad = voltage_ok & (vdev > cfg.voltage_warn) & (median_dev > cfg.voltage_warn)

    def common_rate(bad, eligible):
        # "同群多个通道同步偏离"必须真的≥2 路：小群组里 1/3=33% 会越过 30% 门槛，
        # 把单个通道的故障误判成逆变器级共模问题（派生出的整机告警还会压制串级规则）。
        n = eligible.groupby(keys).transform("sum")
        k = bad.groupby(keys).transform("sum")
        return k.where(k >= 2, 0) / n.where(n > 0)

    irate = common_rate(current_bad, current_ok)
    high_rate = common_rate(voltage_bad & (volts > vref), voltage_ok)
    low_rate = common_rate(voltage_bad & (volts < vref), voltage_ok)
    vrate = pd.concat([high_rate, low_rate], axis=1).max(axis=1)
    icommon = irate > cfg.common_fraction
    vcommon = vrate > cfg.common_fraction
    # A confirmed hard-zero already describes the symptom. Do not create a second
    # low-current / MPPT event for the exact same zero evidence.
    yield Rule("peer_current", "通道电流低于同群中位数", "string", "ratio", 2), _signal(
        f, f.string_id, current_ok & ~icommon & ~(hard & zero), current_bad,
        amps, imed, idev, cfg.peer_warn, cfg.peer_alarm)
    yield Rule("voltage_deviation", "通道电压偏离同群均值", "string", "ratio", 2), _signal(
        f, f.string_id, voltage_ok & ~vcommon, voltage_bad, volts, vref, vdev,
        cfg.voltage_warn, cfg.voltage_alarm)

    mpkeys = [f.ts, f.inverter_id, f.mppt, f.group_key, f.device_type]
    # MPPT aggregates have no independent branch observations. More than two
    # installed inputs also cannot be treated as a pair when one stops reporting.
    branches = f.connected & f.mppt.notna() & ~f.channel_is_mppt
    branch_count = branches.groupby(mpkeys).transform("sum")
    pair = amps.where(branches & ~f.clipped)
    pairs = pair.groupby(mpkeys)
    high = pairs.transform("max")
    imbalance = 1 - pair / high.where(high > 0)
    pair_ok = (branch_count == 2) & (pairs.transform("count") == 2) & (high >= cfg.zero_current_a)
    yield Rule("mppt_imbalance", "同 MPPT 双路电流离散", "string", "ratio", 2), _signal(
        f, f.string_id, pair_ok & pair.notna() & ~icommon & ~(hard & zero),
        imbalance > cfg.mppt_warn, pair, high, imbalance, cfg.mppt_warn, cfg.mppt_alarm)

    # When several channels move together, expose an inverter-level observation
    # of their *shared deviation* without claiming weather or a sensor failure.
    common = f[["ts", "inverter_id"]].copy()
    common["rate"] = pd.concat([irate, vrate], axis=1).max(axis=1)
    grouped = common.groupby(["ts", "inverter_id"], as_index=False).rate.max()
    yield Rule("group_common", "同群多个通道同步偏离", "inverter", "ratio", 2), _signal(
        grouped, grouped.inverter_id, grouped.rate.notna(), grouped.rate > cfg.common_fraction,
        grouped.rate, 1., grouped.rate, cfg.common_fraction)

    # The cleaner checks 3 night slots and independent same-combiner evidence.
    leak_ok = f.connected & f.raw_good & ~f.daylight & ~f.night_drift & ~f.device_frozen
    leak_ok &= ~f.offline & ~f.channel_is_mppt & f.quality.isin(["valid", "suspect", "low-irr"]) & f.current_a.notna()
    if "combiner_id" in f:
        leak_ok &= f.combiner_id.notna() & f.combiner_id.ne("")
    else:
        leak_ok &= False
    leak_threshold = f["night_leak_threshold_a"] if "night_leak_threshold_a" in f else 0.030
    # An unconfirmed high point is neither a confirmed leak nor evidence of recovery.
    leak_ok &= f.night_leak | (f.current_a <= leak_threshold)
    leak_signal = _signal(f, f.string_id, leak_ok, f.night_leak, f.current_a, 0., f.current_a, leak_threshold)
    leak_signal["onset_slots"] = f.get("night_leak_periods", 1)
    yield Rule("night_leak", "夜间单支路电流持续非零", "string", "A", 1, 1, "daily"), leak_signal

    # Missing communication is an aggregate condition, never one alert per string.
    # Nighttime silence cannot establish an outage without an explicit 24h reporting contract.
    d = f[f.connected].copy()
    if d.empty:
        return
    d["available"] = d.observed & ~d.interpolated
    d["expected"] = d.get("reporting_expected", d.daylight)
    d["desired"] = d.quality.ne("maintenance") & d.expected
    d["valid_observed"] = d.available & d.desired
    d["healthy_device"] = d.peer_ok & d.valid_observed
    d["frozen_periods"] = d.get("device_frozen_periods", 1)
    inv = d.groupby(["ts", "inverter_id"], as_index=False).agg(
        reporting=("valid_observed", "sum"), expected=("desired", "sum"),
        frozen=("device_frozen", "any"), healthy=("healthy_device", "any"), onset_slots=("frozen_periods", "max"))
    totals = inv.groupby("ts", as_index=False)[["reporting", "expected"]].sum()
    totals["inverter_id"] = ""
    st_eligible = totals.expected > 0
    yield Rule("station_gap", "电站预期采集通道全部缺数", "station", "channels", 1,
               cfg.disconnect_slots), _signal(totals, station_id, st_eligible, totals.reporting == 0,
                                             totals.reporting, totals.expected, totals.reporting, 0)
    others_report = inv.reporting.groupby(inv.ts).transform("sum") > 0
    yield Rule("inverter_gap", "逆变器预期采集通道全部缺数", "inverter", "channels", 2,
               cfg.disconnect_slots), _signal(inv, inv.inverter_id, (inv.expected > 0) & others_report,
                                             inv.reporting == 0, inv.reporting, inv.expected, inv.reporting, 0)
    frozen_signal = _signal(inv, inv.inverter_id, (inv.expected > 0) & (inv.frozen | inv.healthy), inv.frozen,
                            inv.frozen.astype(int), 0., inv.frozen.astype(int), 1)
    frozen_signal["onset_slots"] = inv.onset_slots
    yield Rule("device_frozen", "逆变器采集冻结", "inverter", "flag", 2, 1), frozen_signal


def _number(value):
    return round(float(value), 6) if pd.notna(value) and np.isfinite(value) else None


def _episode(station_id, rule, row, at):
    key = "|".join((station_id, rule.kind, str(row.target_id), at))
    return dict(event_id="IV-" + uuid5(NAMESPACE_URL, key).hex[:24], station_id=station_id,
                scope=rule.scope, target_id=str(row.target_id), inverter_id=str(row.inverter_id),
                kind=rule.kind, state="record", opened_at=at, last_at=at, triggered_at=None,
                severity=rule.severity, evidence=dict(label=rule.label, unit=rule.unit, delivery=rule.delivery))


def _advance(station_id, rule, observations, previous, cfg):
    event = deepcopy(previous) if previous else None
    sequence = event.get("_sequence", {}) if event else {}
    cursor = pd.Timestamp(sequence["cursor"]) if sequence.get("cursor") else None
    bad = sequence.get("bad", 0)
    good = sequence.get("good", 0)
    day_bad = sequence.get("day_bad", 0)
    curve = deque(event["evidence"].get("curve", []) if event else [], maxlen=96)
    daily_triggered = sequence.get("daily_triggered", False)
    checkpoint = previous
    if sequence.get("daily_only"):
        event = None
    events = []
    for row in observations.itertuples(index=False):
        ts = row.ts
        if cursor is not None:
            if ts <= cursor:  # sequential replay of overlapping input
                continue
            if ts.date() != cursor.date():
                day_bad = 0
                daily_triggered = False
                if event and event["state"] == "record" and not bad:
                    event = None
            if ts - cursor != pd.Timedelta(minutes=15):
                bad = good = 0
        cursor = ts
        at = ts.isoformat()
        if not row.eligible:
            bad = good = 0
            continue
        cur, ref = _number(row.current), _number(row.reference)
        curve.append([at, cur, ref])
        if row.bad:
            good = 0
            if event is None:
                onset = max(1, int(getattr(row, "onset_slots", 1)))
                event = _episode(station_id, rule, row, (ts - pd.Timedelta(minutes=15*(onset-1))).isoformat())
            checkpoint = event
            bad += 1
            day_bad += 1
            if rule.hard_slots and bad >= rule.hard_slots:
                stage = "alarm" if rule.severity == 1 else "warning"
            elif not rule.hard_slots and bad >= cfg.warning_slots:
                stage = "warning"
            elif not rule.hard_slots and day_bad >= cfg.daily_warning_slots and not daily_triggered:
                stage = "warning"
                daily_triggered = True
            elif bad >= cfg.observe_slots:
                stage = "observe"
            else:
                stage = "record"
            if event["state"] in ("record", "observe") and stage in ("warning", "alarm"):
                # Timestamps on input identify the interval's start. A qualified
                # decision is possible only when that interval has finished.
                event["triggered_at"] = (ts + pd.Timedelta(minutes=15)).isoformat()
                event["state"] = stage
            elif event["state"] == "record" and stage == "observe":
                event["state"] = stage
            event["evidence"].update(current=cur, reference=ref, value=_number(row.value),
                                     threshold=_number(row.threshold), alarm_line=_number(row.alarm_line),
                                     consecutive_bad=bad, day_bad=day_bad,
                                     measurement_level=row.measurement_level,
                                     interpolated_used=(event["evidence"].get("interpolated_used", False)
                                                        or bool(row.interpolated)),
                                     over_alarm_line=(pd.notna(row.alarm_line)
                                                      and bool(row.value > row.alarm_line)))
            if rule.kind == "zero_output":
                event["evidence"].update(poa_w_m2=_number(row.poa_w_m2), min_poa_w_m2=cfg.hard_irradiance_w_m2)
        elif event:
            bad = 0
            good += 1
        else:
            bad = 0
        if event:
            event["last_at"] = at
            event["evidence"]["consecutive_good"] = good
            if good >= cfg.clear_slots:
                if event["state"] != "record":
                    event["state"] = "recovered"
                    event["evidence"]["curve"] = _recent_curve(curve, ts)
                    events.append(event)
                event = None
                good = bad = 0
    # Eight healthy slots finish an episode, but the station-local daily counter
    # must survive until midnight, even when the next run starts mid-day.
    daily_only = event is None and not rule.hard_slots and day_bad > 0 and checkpoint is not None
    if daily_only:
        event = dict(checkpoint, state="record", triggered_at=None, evidence=dict(label=rule.label))
    if event is not None:
        if cursor is not None:
            event["_sequence"] = dict(cursor=cursor.isoformat(), bad=bad, good=good, day_bad=day_bad,
                                      daily_triggered=daily_triggered, daily_only=daily_only)
            event["evidence"]["curve"] = _recent_curve(curve, cursor)
        events.append(event)
    return events


def _recent_curve(curve, end):
    cutoff = (end - pd.Timedelta(hours=24)).isoformat()
    return [point for point in curve if point[0] > cutoff]


def _prepared(points, connected_ids, unused_ids):
    if points.empty:
        return pd.DataFrame()
    f = points.loc[~points.string_id.isin(unused_ids)].copy()
    if f.empty:
        return pd.DataFrame()
    f["ts"] = pd.to_datetime(f.ts)
    if not (f.ts == f.ts.dt.floor("15min")).all() or f.duplicated(["ts", "string_id"]).any():
        raise ValueError("判定只接收每通道每15分钟唯一的已清洗时槽")
    f = f.sort_values(["ts", "string_id"]).reset_index(drop=True)
    f["connected"] = f.string_id.isin(connected_ids)
    for col in ("interpolated", "channel_is_mppt", "known_shading", "offline", "clipped"):
        f[col] = f[col].fillna(False).astype(bool) if col in f else False
    f["device_type"] = f.device_type.fillna("string") if "device_type" in f else "string"
    f["istc_a"] = f["istc_a"] if "istc_a" in f else np.nan
    f["n_parallel"] = (pd.to_numeric(f.n_parallel, errors="coerce").fillna(1).clip(lower=1)
                       if "n_parallel" in f else 1)
    return f


def assess_retests(points, *, station_id, connected_ids, unused_ids, settings=None, targets):
    """Count independent admissible recovery evidence for pending work orders."""
    if not targets:
        return {}
    f = _prepared(points, connected_ids, unused_ids)
    if f.empty:
        return {}
    cfg = settings or IntervalEventRules()
    result = {}
    for rule, rows in _signals(f, station_id, cfg):
        wanted = {target for kind, target in targets if kind == rule.kind}
        if not wanted:
            continue
        for target, g in rows[rows.target_id.isin(wanted)].groupby("target_id", sort=False):
            if rule.scope == "station":
                subject = f
            else:
                key = "string_id" if rule.scope == "string" else "inverter_id"
                subject = f[f[key].eq(target)]
            day = subject.daylight if rule.kind != "night_leak" else ~subject.daylight
            result[rule.kind, target] = dict(eligible=int(g.eligible.sum()),
                                            bad=int((g.bad & g.eligible).sum()),
                                            measured=int((~g.interpolated & g.eligible).sum()),
                                            daylight_expected=int(subject.loc[day, "ts"].nunique()))
    return result


def evaluate_intervals(points: pd.DataFrame, *, station_id: str, connected_ids: set[str],
                       unused_ids: set[str], settings: IntervalEventRules | None = None,
                       prior: list[dict] | None = None) -> list[dict]:
    """Replay ordered, cleaned, *closed* historical slots. Never deliver or write here.

    Pass the previous day's returned records as prior to carry open state over
    midnight. State 'record' is an internal checkpoint below the observation gate.
    A replay from a preceding daily checkpoint can incorporate late data.
    """
    cfg = settings or IntervalEventRules()
    previous = {(p["kind"], p["target_id"]): p for p in (prior or ())
                if p["station_id"] == station_id and p["state"] != "recovered"
                and not (p["scope"] == "string" and p["target_id"] in unused_ids)}
    f = _prepared(points, connected_ids, unused_ids)
    if f.empty:
        return list(previous.values())
    result = []
    for rule, observations in _signals(f, station_id, cfg):
        targets = set(observations.loc[observations.eligible & observations.bad, "target_id"])
        targets.update(target for kind, target in previous if kind == rule.kind)
        active = observations.loc[observations.target_id.isin(targets)]
        for target, rows in active.groupby("target_id", sort=False):
            result.extend(_advance(station_id, rule, rows, previous.pop((rule.kind, target), None), cfg))
    result.extend(previous.values())
    return result
