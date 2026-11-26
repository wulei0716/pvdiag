from datetime import date, timedelta

def input_evidence(store, station_id: str, d: date, zero_current_a: float = 0.5):
    """Return unused input IDs and each channel's last observed production date."""
    today = d.isoformat()
    evidence = store.query(
        """
        WITH channels AS (
            SELECT string_id, connection_status, n_modules FROM strings WHERE station_id=?
        ), production AS (
            SELECT f.string_id, MAX(f.date) AS last_date
            FROM channels c JOIN daily_features f USING(string_id)
            WHERE f.date<? AND f.day_energy_kwh>0 AND f.noon_median_i>=? AND f.stuck=0
            GROUP BY f.string_id
        ), observed_zero AS (
            SELECT f.string_id, COUNT(*) AS days
            FROM channels c JOIN daily_features f USING(string_id)
            WHERE f.date BETWEEN ? AND ? AND f.zero_all_day=1 AND f.day_energy_kwh=0
              AND f.stuck=0 AND f.n_daytime_expected>0 AND f.n_missing<=f.n_daytime_expected*0.25
            GROUP BY f.string_id
        )
        SELECT c.string_id, p.last_date,
               CASE WHEN c.connection_status='unused' THEN 1
                    WHEN c.connection_status='connected' OR c.n_modules>0 OR p.last_date IS NOT NULL THEN 0
                    WHEN z.days=8 THEN 1 ELSE 0 END AS unused
        FROM channels c LEFT JOIN production p USING(string_id) LEFT JOIN observed_zero z USING(string_id)
        """,
        (station_id, today, zero_current_a, (d - timedelta(days=7)).isoformat(), today),
    )
    unused = set(evidence.loc[evidence["unused"] == 1, "string_id"])
    last_production = dict(evidence[["string_id", "last_date"]].dropna().itertuples(index=False, name=None))
    return unused, last_production


def latest_unused_inputs(store, through: date, zero_current_a: float = 0.5) -> set[str]:
    samples = store.query(
        "SELECT s.station_id, MAX(f.date) AS sampled_on FROM stations s "
        "LEFT JOIN strings t ON t.station_id=s.station_id "
        "LEFT JOIN daily_features f ON f.string_id=t.string_id AND f.date<=? GROUP BY s.station_id",
        (through.isoformat(),),
    )
    result = set()
    for row in samples.itertuples(index=False):
        day = date.fromisoformat(row.sampled_on) if isinstance(row.sampled_on, str) else through
        result.update(input_evidence(store, row.station_id, day, zero_current_a)[0])
    return result


def zero_output_context(store, station_id: str, day: str, zero_current_a: float):
    """Summarize same-inverter voltage and repeated zero channels by model."""
    frame = store.query(
        "SELECT t.string_id, t.inverter_id, t.pv_index, i.model, f.zero_all_day, f.stuck, "
        "f.noon_median_v, f.noon_median_i, f.noon_low_current_v, f.noon_low_current_v_n "
        "FROM daily_features f JOIN strings t USING(string_id) JOIN inverters i USING(inverter_id) "
        "WHERE t.station_id=? AND f.date=? AND COALESCE(t.connection_status,'unknown')!='unused'",
        (station_id, day),
    )
    if frame.empty:
        return {}
    producing = frame[(frame.noon_median_i >= zero_current_a) & (frame.stuck == 0)
                      & (frame.zero_all_day == 0) & (frame.noon_median_v > 0)]
    peers = producing.groupby("inverter_id").noon_median_v.agg(["median", "count"])
    sampled = frame[(frame.stuck == 0) & frame.model.notna() & frame.model.ne("")].copy()
    sampled["zero_inverter"] = sampled.inverter_id.where(sampled.zero_all_day == 1)
    patterns = sampled.groupby(["model", "pv_index"]).agg(
        reporting=("inverter_id", "nunique"), zero=("zero_inverter", "nunique"))
    result = {}
    for row in frame[(frame.zero_all_day == 1) & (frame.stuck == 0)].itertuples():
        evidence = {}
        if row.inverter_id in peers.index and row.noon_low_current_v_n >= 3:
            peer = peers.loc[row.inverter_id]
            if peer["count"] >= 2 and row.noon_low_current_v >= 0:
                evidence["voltage_ratio"] = round(float(row.noon_low_current_v / peer["median"]), 3)
                evidence["voltage_peer_count"] = int(peer["count"])
        key = (row.model, row.pv_index)
        if key in patterns.index and patterns.loc[key, "reporting"] >= 2:
            pattern = patterns.loc[key]
            evidence["same_model_channel_zero"] = int(pattern["zero"])
            evidence["same_model_channel_reporting"] = int(pattern["reporting"])
        if evidence:
            result[row.string_id] = evidence
    return result
