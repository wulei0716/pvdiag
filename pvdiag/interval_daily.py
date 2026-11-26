"""Daily settlement of historical 15-minute telemetry; results retain missing prerequisites."""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import date, timedelta

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, model_validator


INTERVAL_DAILY_SCHEMA = """
CREATE TABLE IF NOT EXISTS interval_daily_metrics (
 station_id TEXT NOT NULL, day TEXT NOT NULL, scope TEXT NOT NULL, target_id TEXT NOT NULL,
 metric TEXT NOT NULL, value REAL, reference REAL, status TEXT NOT NULL, evidence_json TEXT NOT NULL,
 PRIMARY KEY(station_id,day,scope,target_id,metric)
);
CREATE INDEX IF NOT EXISTS idx_interval_metrics_hist ON interval_daily_metrics(station_id,metric,day);
"""


class IntervalDailyCfg(BaseModel):
    performance_ratio: float = Field(0.80, gt=0, le=1)
    theory_min_irradiation_kwh_m2: float = Field(2.5, ge=0)
    achievement_warn: float = Field(0.85, gt=0)
    achievement_alarm: float = Field(0.80, gt=0)
    mismatch_warn: float = Field(0.04, ge=0)
    mismatch_alarm: float = Field(0.05, ge=0)
    efficiency_warn: float = Field(0.02, ge=0)
    efficiency_alarm: float = Field(0.03, ge=0)
    efficiency_min_load: float = Field(0.30, gt=0, lt=1)
    reconciliation_limit: float = Field(0.005, gt=0)
    trend_min_days_per_month: int = Field(10, ge=1, le=28)
    trend_months: int = Field(3, ge=3)
    warranty_degradation_rate: float | None = Field(None, gt=0, lt=1)

    @model_validator(mode="after")
    def ordered(self):
        if (self.achievement_warn < self.achievement_alarm or self.mismatch_alarm < self.mismatch_warn
                or self.efficiency_alarm < self.efficiency_warn):
            raise ValueError("日结阈值顺序不正确")
        return self


def _num(frame, key):
    if key in frame:
        return pd.to_numeric(frame[key], errors="coerce")
    return pd.Series(np.nan, index=frame.index, dtype=float)


def _finite(value):
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _pairs(series, *, ids=None, adjacent):
    prior = series.shift() if ids is None else series.groupby(ids, sort=False).shift()
    return ((prior + series) * 0.125).where(adjacent)


def daily_energy_summary(points, profiles, config=None):
    """Integrate adjacent endpoints (no cross-gap extrapolation). A partial integral remains labeled by pair count."""
    cfg = config or IntervalDailyCfg()
    cols = ["string_id", "dc_kwh", "energy_pairs", "measured_poa_kwh_m2", "theory_kwh",
            "matched_dc_kwh", "complete_power", "complete_poa", "dc_rating_w", "stc_mean_a", "stc_slots"]
    if points.empty:
        return pd.DataFrame(columns=cols)
    d = points.sort_values(["string_id", "ts"]).copy()
    archive = profiles.set_index("string_id", drop=False)
    parallels = _num(archive, "n_parallel").fillna(1)
    # Nameplate watts already include module conversion efficiency. When power is unavailable,
    # area requires a separate module efficiency; 0.8 here is the array performance ratio.
    module = _num(archive, "module_wp").where(lambda x: x.gt(0))
    area_wp = _num(archive, "module_area_m2") * _num(archive, "module_efficiency").where(lambda x: x.between(0, 1)) * 1000
    rating = module.fillna(area_wp) * _num(archive, "n_modules") * parallels.where(parallels.gt(0))
    d["dc_rating_w"] = d.string_id.map(rating.where(rating.gt(0)))
    ids = d.string_id
    adjacent = d.groupby("string_id", sort=False).ts.diff().eq(pd.Timedelta(minutes=15))
    valid = d.quality.isin(["valid", "interpolated", "low-irr", "transition", "clipped", "estimated"])
    p = _num(d, "power_w").where(valid & ~d.offline)
    d["kwh"] = _pairs(p / 1000, ids=ids, adjacent=adjacent)
    # Require the entire daylight record for formal daily ratios. The nightly integral is
    # still displayed with its observed pair count to support partial historical coverage.
    required = d.daylight
    poa = _num(d, "poa_w_m2").where(~d.estimated & valid & ~d.offline)
    d["missing_power"] = required & p.isna()
    d["missing_poa"] = required & (poa.isna() | p.isna() | d.clipped | d.maintenance | d.estimated)
    paired = valid & ~d.estimated & ~d.clipped & ~d.maintenance & ~d.offline & poa.notna() & p.notna()
    d["insolation"] = _pairs(poa.where(paired) / 1000, ids=ids, adjacent=adjacent)
    d["matched"] = _pairs(p.where(paired) / 1000, ids=ids, adjacent=adjacent)
    d["stc"] = _num(d, "istc_a").where(d.theory_ok & ~d.interpolated)
    grouped = d.groupby("string_id", sort=False)
    out = grouped[["kwh", "insolation", "matched"]].sum(min_count=1).rename(
        columns={"kwh": "dc_kwh", "insolation": "measured_poa_kwh_m2", "matched": "matched_dc_kwh"})
    out["dc_rating_w"] = grouped.dc_rating_w.first()
    pr = _num(archive, "performance_ratio").where(lambda x: x.gt(0) & x.le(1)).fillna(cfg.performance_ratio)
    out["theory_kwh"] = out.measured_poa_kwh_m2 * out.dc_rating_w / 1000 * pr.reindex(out.index)
    out["energy_pairs"] = grouped.kwh.count()
    out["complete_power"] = ~grouped.missing_power.any() & grouped.daylight.any() & grouped.ts.size().eq(96)
    out["complete_poa"] = ~grouped.missing_poa.any() & out.complete_power
    out["stc_mean_a"] = grouped.stc.mean()
    out["stc_slots"] = grouped.stc.count()
    return out.reset_index()[cols]


def _above(value, warn, alarm):
    return "alarm" if value > alarm else "warning" if value > warn else "ok"


def _mismatch(points, cfg, emit):
    # 一次 groupby 拿到每台逆变器的时槽，避免"每对 MPPT 都全表扫一遍"的 O(pairs×rows)
    # （实测 2500 对/48 万行 22.8s，万串级约 90 秒/站日，还会被 tick 的 850s 超时打断）
    if "inverter_id" not in points.columns or points.empty:
        return
    by_inverter = {inv: frame for inv, frame in points.groupby("inverter_id", sort=False)}
    for inv, all_inputs in points.drop_duplicates("string_id").groupby("inverter_id", sort=False):
        mapped = all_inputs[all_inputs.mppt.notna()]
        if "channel_is_mppt" in mapped:
            mapped = mapped[~mapped.channel_is_mppt.fillna(False).astype(bool)]
        pairs = [g for _, g in mapped.groupby("mppt") if len(g) == 2]
        if not pairs:
            emit("inverter", inv, "mppt_mismatch", reason="缺少同一MPPT下两条独立物理组串映射")
        for pair in pairs:
            left, right = sorted(pair.string_id)
            target = f"{inv}/MPPT-{pair.mppt.iloc[0]}"
            def result(value=None, status="unavailable", **details):
                emit("mppt", target, "mppt_mismatch", value, cfg.mismatch_warn, status,
                     strings=[left, right], **details)
            if "known_shading" in pair and pair.known_shading.fillna(0).astype(bool).any():
                result(reason="备案遮挡，缺少可可靠剔除的遮挡时段")
                continue
            if any(k in pair and pair[k].nunique(dropna=False) != 1
                   for k in ("n_modules", "module_wp", "module_model", "n_parallel", "group_key")):
                result(reason="两路组串的容量或对标档案不同")
                continue
            g = by_inverter[inv]
            g = g[g.string_id.isin([left, right])]
            good = g.quality.isin(["valid", "low-irr", "transition", "clipped", "estimated"]) & ~g.offline
            power = g.assign(p=g.power_w.where(good) / 1000).pivot(index="ts", columns="string_id", values="p")
            daylight = g.groupby("ts").daylight.any()
            if len(power) != 96 or power[daylight].isna().any().any():
                result(reason="日间配对功率有缺口")
                continue
            shared = power.notna().all(axis=1)
            adjacent = power.index.to_series().diff().eq(pd.Timedelta(minutes=15))
            energy = _pairs(power.where(shared, axis=0), adjacent=adjacent).sum(min_count=1)
            if pd.isna(energy.max()) or energy.max() <= 0:
                result(reason="未观测到有效发电")
                continue
            declared = pair.set_index("string_id")
            def proven(channel):
                record = declared.loc[channel]
                return (energy[channel] > 0 or record.get("connection_status") == "connected"
                        or str(record.get("known_connected")).lower() == "true")
            if not all(proven(channel) for channel in (left, right)):
                result(reason="零出力通道缺少接入或历史发电证据")
                continue
            value = abs(energy[left] - energy[right]) / energy.max()
            detail = {"string_kwh": {left: energy[left], right: energy[right]}}
            if not _num(pair, "n_modules").gt(0).all() or not _num(pair, "module_wp").gt(0).all():
                result(value, "measured", reason="已量得两路偏差，缺少等容量铭牌依据", **detail)
            else:
                result(value, _above(value, cfg.mismatch_warn, cfg.mismatch_alarm), **detail)


def _ac_metrics(profiles, all_inverters, inv_samples, day, points, cfg, emit):
    grid = pd.date_range(pd.Timestamp(day), periods=96, freq="15min")
    raw = inv_samples.copy() if inv_samples is not None else pd.DataFrame()
    if not raw.empty:
        raw["ts"] = pd.to_datetime(raw.ts, errors="coerce")
        raw = raw[raw.ts.dt.date.eq(day)].drop_duplicates(["inverter_id", "ts"], keep="last").sort_values("ts")
    archive = all_inverters.set_index("inverter_id").to_dict("index") if not all_inverters.empty else {}
    ids = profiles.inverter_id.dropna().unique()
    # 同理：按逆变器预分组，别在循环里对整张 points 做 == 过滤
    channels_by_inverter = ({k: v for k, v in points.groupby("inverter_id", sort=False)}
                            if "inverter_id" in points.columns and not points.empty else {})
    adjacent = grid.to_series().diff().eq(pd.Timedelta(minutes=15))
    for inv in ids:
        g = raw[raw.inverter_id.eq(inv)].copy() if not raw.empty else pd.DataFrame()
        key = "inverter", inv
        if g.empty:
            for metric in ("energy_reconciliation", "ac_dc_efficiency"):
                emit(*key, metric, reason="缺少逆变器历史功率")
            continue
        meta = archive.get(inv, {})
        extra = json.loads(meta.get("extra_json") or "{}")
        ac_raw = _num(g, "pac_kw")
        ac = ac_raw.where(ac_raw.ge(0) & np.isfinite(ac_raw)).groupby(g.ts.dt.floor("15min")).mean().reindex(grid)
        meter = _num(g, "daily_ac_kwh").dropna()
        if (meter.empty or meter.iloc[-1] <= 0 or not meter.is_monotonic_increasing
                or g.loc[meter.index[-1], "ts"].hour < 23 or not ac.notna().all()):
            emit(*key, "energy_reconciliation", reason="需完整交流功率及同日终值的逆变器累计交流电量")
        else:
            kwh = _pairs(ac, adjacent=adjacent).sum()
            delta = abs(kwh / meter.iloc[-1] - 1)
            emit(*key, "energy_reconciliation", delta, cfg.reconciliation_limit,
                 "ok" if delta < cfg.reconciliation_limit else "warning", integral_kwh=kwh, meter_kwh=meter.iloc[-1])
        rated = meta.get("rated_ac_kw")
        curve = extra.get("efficiency_curve") or []
        try:
            ref = np.asarray(curve, dtype=float)
            curve_ok = (ref.ndim == 2 and ref.shape[1] == 2 and len(ref) >= 2 and np.isfinite(ref).all()
                        and np.all(np.diff(ref[:, 0]) > 0) and np.all((ref[:, 1] > 0) & (ref[:, 1] <= 1)))
        except (ValueError, TypeError):
            curve_ok = False
        if not _finite(rated) or rated <= 0 or not curve_ok:
            emit(*key, "ac_dc_efficiency", reason="缺少逆变器额定交流功率或负载-效率铭牌曲线")
            continue
        dc_raw = _num(g, "pdc_kw")
        dc = dc_raw.where(dc_raw.ge(0) & np.isfinite(dc_raw)).groupby(g.ts.dt.floor("15min")).mean().reindex(grid)
        channels = channels_by_inverter.get(inv, points.iloc[:0] if not points.empty else pd.DataFrame())
        if dc.isna().all() and extra.get("dc_coverage_confirmed") is True and not channels.empty:
            good = channels.quality.isin(["valid", "transition", "low-irr", "estimated"])
            dc = channels.power_w.where(good).groupby(channels.ts).sum(min_count=channels.string_id.nunique()) / 1000
            dc = dc.reindex(grid)
        # A missing period could hide a qualifying load. Check daylight coverage before
        # dropping low-load intervals, and use the same periods for the reference curve.
        daylight = channels.groupby("ts").daylight.any().reindex(grid, fill_value=False)
        if not daylight.any() or ac[daylight].isna().any() or dc[daylight].isna().any():
            emit(*key, "ac_dc_efficiency", reason="日间缺少配对的逆变器交流/直流功率")
            continue
        load = ac / rated
        eligible = daylight & load.ge(cfg.efficiency_min_load) & load.between(ref[0, 0], ref[-1, 0]) & dc.gt(0)
        eligible &= ~channels.assign(exempt=channels.clipped | channels.offline | channels.maintenance
                                    | channels.device_frozen).groupby("ts").exempt.any().reindex(grid, fill_value=True)
        edc = _pairs(dc.where(eligible), adjacent=adjacent).sum(min_count=1)
        if pd.isna(edc) or edc <= 0:
            emit(*key, "ac_dc_efficiency", reason="缺少铭牌范围内连续的非低负载时段")
            continue
        eac = _pairs(ac.where(eligible), adjacent=adjacent).sum(min_count=1)
        expected = pd.Series(np.interp(load, ref[:, 0], ref[:, 1]), index=grid) * dc
        reference = _pairs(expected.where(eligible), adjacent=adjacent).sum(min_count=1) / edc
        ratio = eac / edc
        if ratio > 1:
            emit(*key, "ac_dc_efficiency", reason="交流电量超过直流输入，需核对仪表口径")
        else:
            emit(*key, "ac_dc_efficiency", ratio, reference, _above(reference - ratio, cfg.efficiency_warn,
                                                                   cfg.efficiency_alarm), ac_kwh=eac, dc_kwh=edc)


def _trend(historical, current, repairs, day, cfg, emit):
    if current:
        historical = pd.concat([historical, pd.DataFrame(current)], ignore_index=True)
    if not historical.empty:
        historical["day"] = pd.to_datetime(historical.day)
    hist = {s: g for s, g in historical.groupby("target_id")} if not historical.empty else {}
    last_end = (pd.Timestamp(day) + pd.Timedelta(days=1)).replace(day=1) - pd.Timedelta(days=1)
    for record in current:
        target, inv = record["target_id"], record["inverter_id"]
        g = hist[target]
        cutoffs = [repairs.get(("station", record["station_id"])), repairs.get(("inverter", inv)),
                   repairs.get(("string", target))]
        cutoff = max((v for v in cutoffs if v), default=None)
        g = g[g.day.le(last_end) & g.value.notna()]
        if cutoff:
            # Only complete months entirely after a repair can enter the regression.
            begin = pd.Timestamp(cutoff).to_period("M") + 1
            g = g[g.day.dt.to_period("M").ge(begin)]
        if len(g) < cfg.trend_months * cfg.trend_min_days_per_month:
            emit("string", target, "annual_degradation", reason="连续完整月或维修后有效STC样本不足",
                 months_required=cfg.trend_months)
            continue
        monthly = g.groupby(g.day.dt.to_period("M")).value.agg(["mean", "count"])
        months = pd.period_range(end=last_end, periods=cfg.trend_months, freq="M")
        series = monthly.reindex(months)
        if not series["count"].ge(cfg.trend_min_days_per_month).all():
            emit("string", target, "annual_degradation", reason="连续完整月或维修后有效STC样本不足",
                 months_required=cfg.trend_months)
            continue
        vals = series["mean"].to_numpy()
        slope, intercept = np.polyfit(np.arange(len(vals)), vals, 1)
        if intercept <= 0:
            emit("string", target, "annual_degradation", reason="月均STC基准无效")
            continue
        rate = -12 * slope / intercept
        limit = record["warranty_rate"]
        if not _finite(limit) or not 0 < limit < 1:
            emit("string", target, "annual_degradation", rate, status="measured", reason="缺合同年衰减上限",
                 months=cfg.trend_months)
        else:
            emit("string", target, "annual_degradation", rate, limit, _above(rate, 0.9 * limit, limit),
                 months=cfg.trend_months, month_means=vals.tolist())


def persist_daily_metrics(store, settings, sid, day: date, points, profiles, inv_samples, *, energy=None):
    """Replace results for a closed historical day. Replays never borrow observations after day."""
    cfg = settings.interval_daily
    measurements = daily_energy_summary(points, profiles, cfg) if energy is None else energy
    rows, monthly_inputs = [], []

    def emit(scope, target, metric, value=None, reference=None, status="unavailable", **evidence):
        rows.append((sid, day.isoformat(), scope, str(target), metric,
                     float(value) if _finite(value) else None,
                     float(reference) if _finite(reference) else None, status,
                     json.dumps(evidence, ensure_ascii=False, allow_nan=False)))

    archive = profiles.set_index("string_id")
    prior = store.query("SELECT target_id,value FROM interval_daily_metrics WHERE station_id=? AND day=? "
                        "AND metric='theory_ratio' AND status<>'unavailable'", (sid, (day-timedelta(days=1)).isoformat()))
    previous = dict(prior.itertuples(index=False, name=None))
    for row in measurements.itertuples(index=False):
        target = row.string_id
        meta = archive.loc[target]
        emit("string", target, "dc_energy_kwh", row.dc_kwh, status="measured" if _finite(row.dc_kwh) else "unavailable",
             pairs=int(row.energy_pairs), complete=bool(row.complete_power))
        if not row.complete_poa or not _finite(row.theory_kwh) or row.theory_kwh <= 0:
            emit("string", target, "theory_ratio", reason="需完整实测斜面辐照、有效功率及组串额定容量，排除限电检修")
        elif row.measured_poa_kwh_m2 < cfg.theory_min_irradiation_kwh_m2:
            emit("string", target, "theory_ratio", reason="日辐照低于判定门槛", measured_kwh_m2=row.measured_poa_kwh_m2)
        else:
            ratio = row.matched_dc_kwh / row.theory_kwh
            yesterday = previous.get(target)
            status = "ok"
            if ratio < cfg.achievement_warn:
                status = "observe"
                if _finite(yesterday) and yesterday < cfg.achievement_warn:
                    status = "alarm" if max(ratio, yesterday) < cfg.achievement_alarm else "warning"
            emit("string", target, "theory_ratio", ratio, cfg.achievement_warn, status,
                 actual_kwh=row.matched_dc_kwh, theoretical_kwh=row.theory_kwh)
        usable = row.complete_poa and row.stc_slots >= 4 and _finite(row.stc_mean_a) and row.stc_mean_a > 0
        stc = row.stc_mean_a if usable else None
        emit("string", target, "stc_current_a", stc, status="measured" if usable else "unavailable", slots=int(row.stc_slots))
        limit = meta.get("warranty_degradation_rate")
        monthly_inputs.append({"target_id": target, "station_id": sid, "inverter_id": meta.inverter_id,
                               "day": day.isoformat(), "value": stc,
                               "warranty_rate": limit if _finite(limit) else cfg.warranty_degradation_rate})
    _mismatch(points, cfg, emit)
    _ac_metrics(profiles, store.inverters(sid), inv_samples, day, points, cfg, emit)
    # Fetch only completed or potentially qualifying recent months, without future observations.
    first = (pd.Timestamp(day) - pd.DateOffset(months=cfg.trend_months + 1)).date().isoformat()
    historical = store.query("SELECT day,target_id,value FROM interval_daily_metrics WHERE station_id=? AND "
                             "metric='stc_current_a' AND value IS NOT NULL AND day>=? AND day<?", (sid, first, day.isoformat()))
    repairs = store.query("SELECT scope,target_id,max(event_date) AS reset FROM events WHERE event_date<=? "
                          "AND event_type IN ('repair','rewire','module_replace','inverter_replace') "
                          "GROUP BY scope,target_id", (day.isoformat(),))
    _trend(historical, monthly_inputs, {(r.scope, r.target_id): r.reset for r in repairs.itertuples()},
           day, cfg, emit)
    with store.tx() as db:
        db.execute("DELETE FROM interval_daily_metrics WHERE station_id=? AND day=?", (sid, day.isoformat()))
        db.executemany("INSERT INTO interval_daily_metrics VALUES(?,?,?,?,?,?,?,?,?)", rows)
    return dict(Counter(row[7] for row in rows))
