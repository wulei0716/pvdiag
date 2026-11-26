from datetime import date, timedelta
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from pvdiag.interval_daily import INTERVAL_DAILY_SCHEMA, IntervalDailyCfg, daily_energy_summary, persist_daily_metrics
from pvdiag.interval_quality import clean_intervals
from pvdiag.storage import Store


def site(day):
    grid = pd.date_range(day, periods=96, freq="15min")
    dayfrac = np.maximum(0, np.sin(np.pi * (grid.hour + grid.minute / 60 - 6) / 12))
    profiles = pd.DataFrame(dict(string_id=["a", "b"], inverter_id="inv", n_modules=20, module_wp=200,
                                 known_shading=False, mppt=1, group_key="equal", n_parallel=1))
    # No frozen rows inside daylight. Actual/reference is 0.5 for a, 0.7 for b.
    samples = []
    for sid, factor in [("a", 0.5), ("b", 0.7)]:
        samples.append(pd.DataFrame(dict(string_id=sid, ts=grid, current_a=8 * factor * dayfrac,
                                         voltage_v=400.0, poa_w_m2=1000 * dayfrac, cell_temp_c=25.0)))
    p = clean_intervals(pd.concat(samples), profiles, day)
    ac = 8.0 * dayfrac
    inv = pd.DataFrame(dict(inverter_id="inv", ts=grid, pac_kw=ac, pdc_kw=ac / .90))
    inv["daily_ac_kwh"] = (inv.pac_kw.shift(fill_value=0) + inv.pac_kw).cumsum() * .125
    return profiles, p, inv


def infrastructure(tmp_path):
    s = Store(tmp_path / "metrics.db", tmp_path / "raw")
    with s.tx() as db:
        db.executescript(INTERVAL_DAILY_SCHEMA)
    s.upsert_df("inverters", pd.DataFrame([{"station_id": "S", "inverter_id": "inv", "rated_ac_kw": 9,
                                            "extra_json": json.dumps({"efficiency_curve": [[0, .95],[1, .95]]})}]))
    settings = SimpleNamespace(interval_daily=IntervalDailyCfg())
    return s, settings


def results(store, day):
    return store.query("SELECT * FROM interval_daily_metrics WHERE day=?", (str(day),)).set_index(["metric", "target_id"])


def test_daily_uses_matched_endpoints_persistence_and_idempotence(tmp_path):
    store, settings = infrastructure(tmp_path)
    start = date(2026, 11, 10)
    for day in (start, start + timedelta(days=1)):
        profiles, points, inv = site(day)
        energy = daily_energy_summary(points, profiles)
        assert energy.energy_pairs.eq(95).all()
        persist_daily_metrics(store, settings, "S", day, points, profiles, inv, energy=energy)
        r = results(store, day)
        assert r.loc[("theory_ratio", "a")].value == pytest.approx(.5)
        assert r.loc[("theory_ratio", "a")].status == ("observe" if day == start else "alarm")
        assert r.loc[("mppt_mismatch", "inv/MPPT-1")].value == pytest.approx(1 - .5 / .7)
        assert r.loc[("energy_reconciliation", "inv")].status == "ok"
        assert r.loc[("ac_dc_efficiency", "inv")].value == pytest.approx(.90)
        assert r.loc[("ac_dc_efficiency", "inv")].status == "alarm"
    points.loc[points.ts.eq(pd.Timestamp(day) + pd.Timedelta(hours=12)), "quality"] = "invalid"
    persist_daily_metrics(store, settings, "S", day, points, profiles, inv.drop(columns="daily_ac_kwh"))
    r2 = results(store, day)
    assert len(r2) == len(r)
    assert r2.loc[("mppt_mismatch", "inv/MPPT-1")].status == "unavailable"
    assert r2.loc[("theory_ratio", "a")].status == "unavailable"
    assert r2.loc[("energy_reconciliation", "inv")].status == "unavailable"
    assert json.loads(r2.loc[("dc_energy_kwh", "a")].evidence_json)["pairs"] == 93


def test_stc_trend_requires_complete_months_and_resets_after_repair(tmp_path):
    store, settings = infrastructure(tmp_path)
    settings.interval_daily.warranty_degradation_rate = .03
    for n, month in enumerate([8, 9, 10]):
        with store.tx() as db:
            db.executemany("INSERT INTO interval_daily_metrics VALUES(?,?,?,?,?,?,?,?,?)",
                           [("S", date(2026,month,k).isoformat(), "string", "a", "stc_current_a",
                             8 - n * .1, None, "measured", "{}") for k in range(1, 15)])
    day = date(2026, 11, 1)
    profiles, p, inv = site(day)
    persist_daily_metrics(store, settings, "S", day, p, profiles, inv)
    r = results(store, day)
    assert r.loc[("annual_degradation", "a")].value == pytest.approx(.15)
    assert r.loc[("annual_degradation", "a")].status == "alarm"
    assert r.loc[("annual_degradation", "b")].status == "unavailable"
    store.execute("INSERT INTO events(scope,target_id,event_type,event_date) VALUES('string','a','repair','2026-09-01')")
    persist_daily_metrics(store, settings, "S", day, p, profiles, inv)
    assert results(store, day).loc[("annual_degradation", "a")].status == "unavailable"


def test_mppt_aggregate_and_estimated_irradiance_never_prove_string_mismatch_or_theory(tmp_path):
    store, settings = infrastructure(tmp_path)
    day = date(2026, 11, 3)
    profiles, p, inv = site(day)
    p["channel_is_mppt"] = True
    p["estimated"] = True
    persist_daily_metrics(store, settings, "S", day, p, profiles, inv)
    r = results(store, day)
    for metric, key in [("mppt_mismatch", "inv"), ("theory_ratio", "a"), ("theory_ratio", "b")]:
        assert r.loc[(metric, key)].status == "unavailable"
        assert pd.isna(r.loc[(metric, key)].value)


def test_mppt_daily_requires_connected_channels_and_equal_ratings(tmp_path):
    store, settings = infrastructure(tmp_path)
    day = date(2026, 11, 2)
    profiles, points, inv = site(day)
    points.loc[points.string_id.eq("a"), "power_w"] = 0
    persist_daily_metrics(store, settings, "S", day, points, profiles, inv)
    metric = ("mppt_mismatch", "inv/MPPT-1")
    assert results(store, day).loc[metric].status == "unavailable"
    points["known_connected"] = True
    persist_daily_metrics(store, settings, "S", day, points, profiles, inv)
    assert results(store, day).loc[metric].status == "alarm"
    points["n_modules"] = np.nan
    persist_daily_metrics(store, settings, "S", day, points, profiles, inv)
    assert results(store, day).loc[metric].status == "measured"
