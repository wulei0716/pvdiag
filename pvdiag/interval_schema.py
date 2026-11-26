"""十五分钟历史诊断、可复算的日快照和验收取数。"""

INTERVAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS interval_events (
 event_id TEXT PRIMARY KEY, station_id TEXT NOT NULL, scope TEXT NOT NULL,
 target_id TEXT NOT NULL, inverter_id TEXT, kind TEXT NOT NULL, state TEXT NOT NULL,
 opened_at TEXT NOT NULL, last_at TEXT NOT NULL, triggered_at TEXT, severity INTEGER,
 evidence_json TEXT NOT NULL, evaluated_day TEXT NOT NULL, withdrawn INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_interval_station_day ON interval_events(station_id,evaluated_day);
CREATE TABLE IF NOT EXISTS interval_days (
 station_id TEXT NOT NULL, day TEXT NOT NULL, through TEXT NOT NULL,
 snapshot_json TEXT NOT NULL, revision INTEGER DEFAULT 1, content_hash TEXT,
 PRIMARY KEY(station_id,day)
);
CREATE TABLE IF NOT EXISTS interval_quality_daily (
 station_id TEXT NOT NULL, day TEXT NOT NULL, string_id TEXT NOT NULL, inverter_id TEXT,
 expected INTEGER NOT NULL, received INTEGER NOT NULL, valid INTEGER NOT NULL,
 frozen_slots INTEGER, invalid_slots INTEGER, drift_slots INTEGER, interpolated_slots INTEGER,
 gap_slots INTEGER, health_valid INTEGER, health_expected INTEGER, conflict_slots INTEGER,
 clock_checked_slots INTEGER, clock_skew_slots INTEGER, source_fallback_slots INTEGER, dc_kwh REAL, energy_pairs INTEGER, theory_kwh REAL, measured_poa_kwh_m2 REAL,
 PRIMARY KEY(station_id,day,string_id)
);
CREATE INDEX IF NOT EXISTS idx_interval_quality_day ON interval_quality_daily(day,station_id);
"""

INTERVAL_SCHEMA += """
CREATE TABLE IF NOT EXISTS interval_assessments (
 station_id TEXT NOT NULL, day TEXT NOT NULL, through TEXT NOT NULL, finished_at TEXT NOT NULL,
 channel_count INTEGER, unused_count INTEGER, received_slots INTEGER, expected_slots INTEGER,
 measured_poa_slots INTEGER, source_mode TEXT, PRIMARY KEY(station_id,day)
);
"""

INTERVAL_SCHEMA += """
CREATE TABLE IF NOT EXISTS interval_settlements (
 station_id TEXT NOT NULL, day TEXT NOT NULL, finished_at TEXT, PRIMARY KEY(station_id,day)
);
"""

INTERVAL_SCHEMA += """
CREATE TABLE IF NOT EXISTS interval_bulletins (
 period TEXT NOT NULL, start_day TEXT NOT NULL, end_day TEXT NOT NULL, generated_at TEXT NOT NULL,
 payload_json TEXT NOT NULL, PRIMARY KEY(period,end_day)
);
"""
