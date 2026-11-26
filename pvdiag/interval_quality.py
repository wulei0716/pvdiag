"""Quality gates for closed 15-minute periods of a single station's historical telemetry.

Input timestamps are local wall time unless an offset is supplied. Profiles define the expected
channels (including channels with no samples) and optional instrument ratings / topology.
Raw measurements remain in the sample store. The result contains decision masks and quality
counters rather than fabricated sensor readings where POA, temperature or topology are absent.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, model_validator

from .solar import lon_offset_minutes, sun_position


class IntervalQualityCfg(BaseModel):
    frozen_periods: int = Field(3, ge=2)
    max_interpolation_periods: int = Field(2, ge=0)
    gap_alarm_after_periods: int = Field(4, ge=0)
    voltage_voc_factor: float = Field(1.15, gt=0)
    current_isc_factor: float = Field(1.20, gt=0)
    max_irradiance_w_m2: float = Field(1300, gt=0)
    min_cell_temp_c: float = -40
    max_cell_temp_c: float = 85
    night_irradiance_w_m2: float = Field(50, ge=0)
    night_current_a: float = Field(0.030, gt=0)
    night_periods: int = Field(3, ge=1)
    jump_fraction: float = Field(0.50, gt=0)
    low_irradiance_w_m2: float = Field(30, ge=0)
    soft_irradiance_w_m2: float = Field(100, ge=0)
    generation_current_a: float = Field(0.5, gt=0)
    current_temp_coefficient: float = 0.0005
    source_disagreement_fraction: float = Field(0.05, ge=0)
    clock_skew_seconds: float = Field(5, ge=0)

    @model_validator(mode="after")
    def ordered_thresholds(self):
        if self.soft_irradiance_w_m2 < self.low_irradiance_w_m2:
            raise ValueError("软异常辐照门槛应不低于有效辐照门槛")
        if self.max_cell_temp_c <= self.min_cell_temp_c:
            raise ValueError("最高温度应高于最低温度")
        return self


VALUES = ("current_a", "voltage_v", "poa_w_m2", "cell_temp_c", "power_w")
FLAGS = ("estimated", "maintenance", "clipped", "offline")
KEYS = ["string_id", "ts"]
TZ = "Asia/Shanghai"


def _local_timestamp(value):
    ts = pd.Timestamp(value)
    return ts.tz_convert(TZ).tz_localize(None) if ts.tzinfo else ts


def _run_length(mask, sid):
    """Consecutive true slots so far. The grid is sorted and contains every slot."""
    breaks = (~mask).groupby(sid, sort=False).cumsum()
    return mask.groupby([sid, breaks], sort=False).cumsum()


def _numeric(frame, name):
    if name in frame:
        return pd.to_numeric(frame[name], errors="coerce")
    return pd.Series(np.nan, index=frame.index, dtype=float)


def _flag(values):
    # Adapters may use integer, JSON boolean or CSV text flags.
    if pd.api.types.is_bool_dtype(values):
        return values.fillna(False)
    return values.astype("string").str.lower().isin(["true", "1", "1.0", "yes"])


def _aggregate(samples, profiles, start, end, cutoff, cfg):
    raw = samples.copy()
    if raw.empty:
        return pd.DataFrame(columns=KEYS), {"future_rows": 0, "timestamp_invalid_rows": 0,
                                             "duplicates": 0, "out_of_order_rows": 0}
    original = raw["ts"]
    try:
        ts = pd.to_datetime(original, format="mixed", errors="coerce")
        if ts.dt.tz is not None:
            ts = ts.dt.tz_convert(TZ).dt.tz_localize(None)
    except (ValueError, AttributeError):  # mixed local and offset-aware wall times
        def parse(value):
            try:
                return _local_timestamp(value)
            except (TypeError, ValueError):
                return pd.NaT
        ts = original.map(parse)
    raw["ts"] = ts
    future = (ts > cutoff) & ts.ge(start) & ts.lt(start + pd.Timedelta(days=1))
    stats = {"future_rows": int(future.sum()), "timestamp_invalid_rows": int(ts.isna().sum())}
    raw = raw.loc[ts.ge(start) & ts.lt(end) & ~future & raw.string_id.isin(profiles.string_id)].copy()
    multi = "source_type" in raw
    if multi:
        raw["source_type"] = raw.source_type.astype("string").fillna("cloud")
    source_keys = ["string_id", "source_type"] if multi else ["string_id"]
    timestamp_keys = [*source_keys, "ts"]
    stats["out_of_order_rows"] = int(raw.groupby(source_keys, sort=False).ts.diff().lt(pd.Timedelta(0)).sum())
    stats["duplicates"] = int(raw.duplicated(timestamp_keys, keep="last").sum())
    raw = raw.drop_duplicates(timestamp_keys, keep="last").sort_values(timestamp_keys)
    # True Voc and Isc ratings only. Vmp/Imp are maximum-power ratings.
    available = ["string_id"] + [c for c in ("string_voc_v", "input_isc_a") if c in profiles]
    raw = raw.merge(profiles[available], on="string_id", how="left", suffixes=("", "_profile"))
    for col in VALUES:
        raw[col] = _numeric(raw, col)
    v, i, poa, temp = (raw[c] for c in ("voltage_v", "current_a", "poa_w_m2", "cell_temp_c"))
    voc, isc = _numeric(raw, "string_voc_v"), _numeric(raw, "input_isc_a")
    invalid = (
        (raw[list(VALUES)].isin([np.inf, -np.inf])).any(axis=1)
        | i.lt(0) | v.lt(0) | raw.power_w.lt(0) | poa.lt(0) | poa.gt(cfg.max_irradiance_w_m2)
        | temp.lt(cfg.min_cell_temp_c) | temp.gt(cfg.max_cell_temp_c)
        | (voc.gt(0) & v.gt(cfg.voltage_voc_factor * voc))
        | (isc.gt(0) & i.gt(cfg.current_isc_factor * isc))
    )
    raw["power_w"] = raw.power_w.fillna(i * v)
    raw["had_invalid"] = invalid
    raw["source_reported"] = raw.current_a.notna()
    raw.loc[invalid, list(VALUES)] = np.nan
    for c in FLAGS:
        raw[c] = _flag(raw[c]) if c in raw else False
    raw["ts"] = raw.ts.dt.floor("15min")
    # Aggregate *after* point validation. A negative value cannot cancel a valid current.
    offset = _numeric(raw, "clock_offset_s")
    raw["clock_checked"] = np.isfinite(offset)
    raw["clock_skew"] = raw.clock_checked & offset.abs().gt(cfg.clock_skew_seconds)
    grouped = raw.groupby(timestamp_keys, sort=False)
    agg = {**{c: "mean" for c in VALUES}, **{c: "max" for c in FLAGS}, "had_invalid": "sum",
           "source_reported": "max", "clock_skew": "max", "clock_checked": "max"}
    out = grouped.agg(agg)
    out["source_count"] = grouped["current_a"].count()
    out["min_i"] = grouped["current_a"].min()
    out["max_i"] = grouped["current_a"].max()
    out = out.reset_index()
    if multi:
        # Simultaneous sources must refer to the SAME physical input in the archive.
        # Keep each source separate through validation and resampling before failover.
        ranks = {"combiner": 0, "mppt": 1, "cloud": 2}
        out["rank"] = out.source_type.map(ranks).fillna(3)
        out["unavailable"] = out.current_a.isna()
        out = out.sort_values(["unavailable", "rank"], kind="stable")
        slots = out.groupby(KEYS, sort=False)
        reference = slots[["current_a", "voltage_v"]].transform("first").abs()
        delta = (out[reference.columns] - reference).abs()
        conflict = (delta > cfg.source_disagreement_fraction * reference).any(axis=1)
        out["multi_source_conflict"] = conflict.groupby([out[c] for c in KEYS]).transform("any")
        out["source_fallback"] = out["rank"].gt(slots["rank"].transform("min")) & ~out.unavailable
        out["clock_skew"] = slots.clock_skew.transform("any")
        out["clock_checked"] = slots.clock_checked.transform("any")
        out["had_invalid"] = slots.had_invalid.transform("sum")
        out = out.drop_duplicates(KEYS, keep="first").drop(columns=["rank", "unavailable"])
    return out, stats


def _daylight(frame):
    minutes = frame.ts.dt.hour * 60 + frame.ts.dt.minute + 7.5
    # Where a site lacks coordinates use a conservative window for diagnostics. Do not
    # diagnose insulation leakage during twilight on the basis of a guessed sunrise.
    day = minutes.between(7 * 60, 18 * 60, inclusive="left")
    night = (minutes < 4 * 60) | (minutes >= 21 * 60)
    if "lat" in frame:
        coords = frame[["lat"]].copy()
        coords["lon"] = _numeric(frame, "lon").fillna(120.0)
        coords["lat"] = _numeric(coords, "lat")
        for (lat, lon), idx in coords.groupby(["lat", "lon"]).groups.items():
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            height, _ = sun_position(lat, frame.ts.iloc[0].dayofyear, minutes.loc[idx].to_numpy(),
                                     lon_offset_minutes(lon))
            day.loc[idx] = height > 0
            night.loc[idx] = np.degrees(height) < -6
    return day, night


def clean_intervals(samples: pd.DataFrame, profiles: pd.DataFrame, day: date, *,
                    through=None, config=None) -> pd.DataFrame:
    """Return the full completed-period grid, retaining profile metadata.

    Optional sample columns: poa_w_m2 (plane of array), cell_temp_c, power_w and boolean
    estimated, maintenance, clipped, offline. Optional profile columns: string_voc_v,
    input_isc_a, alpha_per_c, combiner_id, lat, lon. Optional source_type identifies
    combiner/mppt/cloud representations of the same physical quantity; clock_offset_s
    is the independently measured clock error. through is the exclusive processing
    horizon; an offset-aware value is converted to station time. No actual future rows
    enter a default run. Attributes count duplicate, malformed and future timestamps.
    """
    cfg = config if isinstance(config, IntervalQualityCfg) else IntervalQualityCfg.model_validate(config or {})
    start = pd.Timestamp(day).normalize()
    cutoff = _local_timestamp(through if through is not None else pd.Timestamp.now(tz=TZ))
    end = min(start + pd.Timedelta(days=1), cutoff.floor("15min"))
    columns = ["string_id", "inverter_id", "group_key", "mppt", "ts", *VALUES, *FLAGS,
               "observed", "quality", "interpolated", "daylight", "gap_alarm", "night_leak", "night_drift",
               "irradiance_suspect", "device_frozen", "peer_ok", "soft_ok", "hard_ok", "theory_ok",
               "istc_a", "temperature_measured", "had_invalid", "multi_source_conflict",
               "clock_skew", "source_fallback", "health_expected", "night_leak_periods",
               "device_frozen_periods", "night_leak_threshold_a"]
    if profiles.empty or end <= start:
        return pd.DataFrame(columns=columns)
    meta = profiles.dropna(subset=["string_id"]).drop_duplicates("string_id", keep="last").copy()
    if meta.empty:
        return pd.DataFrame(columns=columns)
    if "inverter_id" not in meta:
        meta["inverter_id"] = meta.string_id
    meta["inverter_id"] = meta.inverter_id.replace("", np.nan).fillna(meta.string_id)
    if "group_key" not in meta:
        meta["group_key"] = meta.inverter_id
    meta["group_key"] = meta.group_key.replace("", np.nan).fillna(meta.inverter_id)
    if "mppt" not in meta:
        meta["mppt"] = None
    grid = pd.DataFrame({"ts": pd.date_range(start, end, freq="15min", inclusive="left")})
    frame = meta.merge(grid, how="cross")
    periods, stats = _aggregate(samples, meta, start, end, cutoff, cfg)
    if not periods.empty:
        frame = frame.merge(periods, on=KEYS, how="left", suffixes=("_profile", ""))
    for c in VALUES:
        frame[c] = _numeric(frame, c).astype(float)
    for c in FLAGS:
        frame[c] = _flag(frame[c]) if c in frame else False
        if c + "_profile" in frame:
            frame[c] |= _flag(frame[c + "_profile"])
    frame["had_invalid"] = _numeric(frame, "had_invalid").fillna(0).astype(int)
    frame["observed"] = _flag(frame["source_reported"]) if "source_reported" in frame else False
    frame["source_count"] = _numeric(frame, "source_count").fillna(0).astype(int)
    for c in ("clock_skew", "clock_checked", "multi_source_conflict", "source_fallback"):
        frame[c] = _flag(frame[c]) if c in frame else False
    sid, inv, ts = frame.string_id, frame.inverter_id, frame.ts
    i = frame.current_a
    day_mask, night = _daylight(frame)
    frame["daylight"] = day_mask
    dark_sensor = night & ~frame.estimated & frame.poa_w_m2.gt(cfg.night_irradiance_w_m2)
    frame["irradiance_suspect"] = dark_sensor
    invalid = frame.had_invalid.gt(0) & i.isna()
    exempt = frame.maintenance | frame.offline
    gap = ~frame.observed & ~invalid
    frame["gap_alarm"] = _run_length(gap & ~exempt & day_mask, sid) > cfg.gap_alarm_after_periods
    # CL-01. A genuine zero is evidence. Frozen positive current is a data fault;
    # propagate it only while the repeated values qualify, and only within the inverter.
    # Equal means of changing subperiod readings do not establish a frozen sensor.
    flat_raw = _numeric(frame, "min_i").eq(_numeric(frame, "max_i"))
    # 限发/平顶是"真的有电、只是被限"，不是传感器冻结：先排除 clipped，否则中午限发会
    # 让整台逆变器的通道都被标 frozen，互比证据全部失效。
    positive = day_mask & ~exempt & ~frame.clipped & flat_raw & i.ge(cfg.generation_current_a)
    prior = i.groupby(sid, sort=False).shift()
    unchanged = positive & positive.groupby(sid, sort=False).shift(fill_value=False) & i.eq(prior)
    flat_periods = (_run_length(unchanged, sid) + 1).where(positive, 0)
    frame["device_frozen_periods"] = flat_periods.groupby([inv, ts], sort=False).transform("max")
    frame["device_frozen"] = frame.device_frozen_periods.ge(cfg.frozen_periods)
    excluded = exempt | frame.device_frozen | invalid
    # CL-04 needs actual combiner topology and concurrent sibling measurements to
    # distinguish leakage from common drift. Unknown wiring remains a suspect reading.
    night_high = night & i.gt(cfg.night_current_a) & ~excluded
    persistent_night = _run_length(night_high, sid) >= cfg.night_periods
    frame["night_leak"] = False
    frame["night_leak_periods"] = 0
    frame["night_leak_threshold_a"] = cfg.night_current_a
    frame["night_drift"] = False
    if "combiner_id" in frame:
        box = frame.combiner_id.replace("", np.nan)
        keys = [inv, box, ts]
        high_count = night_high.groupby(keys).transform("sum")
        available = (i.notna() & ~excluded).groupby(keys).transform("sum")
        expected = sid.groupby(keys).transform("size")
        frame["night_drift"] = persistent_night & high_count.gt(1)
        isolated = night_high & high_count.eq(1) & available.eq(expected) & expected.ge(2)
        frame["night_leak_periods"] = _run_length(isolated, sid)
        frame["night_leak"] = frame.night_leak_periods.ge(cfg.night_periods)

    peer_group = [inv, frame.group_key, ts]
    peer_i = i.where(~excluded)
    peer_level = peer_i.groupby(peer_group, sort=False).transform("median")
    # The first generating slot has arrived; the last can only be known once generation ends.
    generating = day_mask & ~excluded & i.ge(cfg.generation_current_a)
    station_active = generating.groupby(ts, sort=False).any()
    active_slots = station_active.index[station_active]
    transition = pd.Series(False, index=frame.index)
    if len(active_slots):
        transition = ts.eq(active_slots[0])
        if end == start + pd.Timedelta(days=1) or (end - active_slots[-1] >= pd.Timedelta(hours=1)
                and day_mask.loc[ts.eq(ts.max())].eq(False).all()):
            transition |= ts.eq(active_slots[-1])
    low = frame.poa_w_m2.lt(cfg.low_irradiance_w_m2)
    # A jump relative to a nonzero prior requires contemporaneous valid peers showing
    # that the step is not shared. An exact zero with measured light is handled by CL-06.
    relative = (i - prior) / prior.where(prior.ge(cfg.generation_current_a))
    relative = relative.where(~excluded & ~excluded.groupby(sid, sort=False).shift(fill_value=True))
    peer_change = relative.groupby(peer_group, sort=False)
    jump = (day_mask & relative.abs().gt(cfg.jump_fraction) & i.ge(cfg.generation_current_a) &
            peer_change.transform("count").ge(3) &
            ((relative - peer_change.transform("median")).abs() > cfg.jump_fraction))
    # CL-10. Only bridge an entire short internal gap with admissible endpoints in
    # the same operating regime. No extrapolation or partial fill of long gaps.
    barrier = excluded | low | transition | frame.clipped | dark_sensor | jump | ~day_mask
    eligible_gap = gap & ~barrier
    gap_groups = (~eligible_gap).groupby(sid, sort=False).cumsum()
    gap_sizes = eligible_gap.groupby([sid, gap_groups], sort=False).transform("sum")
    segments = (barrier | (~gap & i.isna())).groupby(sid, sort=False).cumsum()
    to_fill = eligible_gap & gap_sizes.le(cfg.max_interpolation_periods)
    if to_fill.any():
        for col in ("current_a", "voltage_v"):
            # A missing voltage on an otherwise observed row must not turn into an endpoint.
            original = frame[col]
            good = ~barrier & original.notna()
            pos = pd.Series(np.arange(len(frame)), index=frame.index).where(good)
            groups = [sid, segments]
            left = pos.groupby(groups, sort=False).ffill()
            right = pos.groupby(groups, sort=False).bfill()
            bounded = (to_fill & original.isna() & left.notna() & right.notna()
                       & (right - left <= cfg.max_interpolation_periods + 1))
            if bounded.any():
                indices = np.flatnonzero(bounded)
                a, b = left.iloc[indices].astype(int), right.iloc[indices].astype(int)
                frame.loc[bounded, col] = (
                    original.iloc[a].to_numpy() + (original.iloc[b].to_numpy() - original.iloc[a].to_numpy())
                    * (indices - a.to_numpy()) / (b.to_numpy() - a.to_numpy()))
    frame["interpolated"] = gap & frame.current_a.notna()
    has_irr = frame.poa_w_m2.notna()
    generation_evidence = day_mask & (has_irr | peer_level.ge(cfg.generation_current_a))
    quality = np.select(
        [frame.maintenance, invalid, frame.offline | (gap & ~frame.interpolated), frame.clipped,
         frame.device_frozen, dark_sensor | night_high | jump, low | ~day_mask, transition, frame.estimated,
         frame.interpolated],
        ["maintenance", "invalid", "gap", "clipped", "frozen", "suspect", "low-irr", "transition",
         "estimated", "interpolated"], default="valid")
    frame["quality"] = quality
    frame["health_expected"] = day_mask & ~frame.maintenance & ~low & ~transition & ~frame.clipped

    frame["peer_ok"] = (frame.quality.isin(["valid", "clipped", "estimated", "interpolated"])
                        & generation_evidence & frame.current_a.notna())
    frame["soft_ok"] = frame.peer_ok & (~has_irr | frame.poa_w_m2.ge(cfg.soft_irradiance_w_m2))
    frame["hard_ok"] = frame.peer_ok & has_irr & ~frame.estimated & ~frame.clipped & ~frame.interpolated
    frame["theory_ok"] = frame.soft_ok & has_irr & ~frame.estimated & ~frame.clipped
    frame["temperature_measured"] = frame.cell_temp_c.notna()
    alpha = _numeric(frame, "alpha_per_c").fillna(cfg.current_temp_coefficient)
    frame["istc_a"] = (frame.current_a * 1000 / frame.poa_w_m2.where(frame.poa_w_m2.gt(0))
                       * (1 + alpha * (frame.cell_temp_c - 25))).where(frame.theory_ok)
    frame.attrs.update(stats)
    return frame


def quality_summary(frame: pd.DataFrame) -> pd.DataFrame:
    """Per-channel ratios use all completed quarters, including missing channel-days."""
    columns = ["string_id", "inverter_id", "expected", "received", "valid", "completeness", "valid_rate",
               "invalid_slots", "frozen_slots", "drift_slots", "gap_slots", "interpolated_slots",
               "health_expected", "health_valid", "health_valid_rate", "conflict_slots", "clock_skew_slots", "clock_checked_slots", "source_fallback_slots"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    summary = frame.assign(valid=frame.quality.eq("valid"), invalid_slots=frame.had_invalid.gt(0),
                           healthy=frame.quality.eq("valid") & frame.health_expected,
                           gap_slots=~frame.observed & frame.had_invalid.eq(0)).groupby(
                               ["string_id", "inverter_id"], sort=False).agg(
        expected=("ts", "size"), received=("observed", "sum"), valid=("valid", "sum"),
        invalid_slots=("invalid_slots", "sum"), frozen_slots=("device_frozen", "sum"),
        drift_slots=("night_drift", "sum"), gap_slots=("gap_slots", "sum"),
        interpolated_slots=("interpolated", "sum"),
        health_expected=("health_expected", "sum"), health_valid=("healthy", "sum"),
        clock_checked_slots=("clock_checked", "sum"),
        conflict_slots=("multi_source_conflict", "sum"), clock_skew_slots=("clock_skew", "sum"),
        source_fallback_slots=("source_fallback", "sum")).reset_index()
    summary["health_valid_rate"] = summary.health_valid / summary.health_expected.where(summary.health_expected.gt(0))
    summary["completeness"] = summary.received / summary.expected
    summary["valid_rate"] = summary.valid / summary.expected
    return summary[columns]
