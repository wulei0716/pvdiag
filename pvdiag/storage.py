"""存储层：
- SQLite：档案、日特征、基线、嫌疑、判定、标注、工单、损失台账、流水线日志、告警
- Parquet：组串/逆变器 5 分钟明细，按 station_id/date 分区（每站每天约 5.5MB，10站×365天≈20GB/年）
"""
from __future__ import annotations

import json
import sqlite3
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

import pandas as pd

from .interval_schema import INTERVAL_SCHEMA
from .interval_daily import INTERVAL_DAILY_SCHEMA
from .interval_dispatch import DISPATCH_SCHEMA

def _clock_now():
    """审计时间戳统一按站点时区（展示一致；业务日期见 clock.today）"""
    from .clock import now as _now
    return _now()



SCHEMA = """
CREATE TABLE IF NOT EXISTS stations (
    station_id TEXT PRIMARY KEY, name TEXT, platform TEXT, capacity_kwp REAL,
    region TEXT, lat REAL, lon REAL, tariff_json TEXT, extra_json TEXT
);
CREATE TABLE IF NOT EXISTS inverters (
    inverter_id TEXT PRIMARY KEY, station_id TEXT, name TEXT, model TEXT,
    rated_ac_kw REAL, dc_kwp REAL, extra_json TEXT
);
CREATE TABLE IF NOT EXISTS strings (
    string_id TEXT PRIMARY KEY, station_id TEXT, inverter_id TEXT, mppt INTEGER, pv_index INTEGER,
    n_modules INTEGER, module_model TEXT, module_wp REAL, module_vmp REAL, module_imp REAL,
    azimuth REAL, tilt REAL, roof_area TEXT, known_shading INTEGER DEFAULT 0, device_type TEXT, module_type TEXT, n_parallel INTEGER,
    shading_expected_dev REAL, shading_note TEXT, group_key TEXT, notes TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_strings_inv ON strings(inverter_id);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, target_id TEXT, event_type TEXT,
    event_date TEXT, notes TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS daily_features (
    string_id TEXT, date TEXT, n_samples INTEGER, n_daytime_expected INTEGER, n_missing INTEGER,
    noon_median_i REAL, noon_median_v REAL, noon_n INTEGER, noon_zero_frac REAL, day_max_i REAL, day_energy_kwh REAL,
    daytime_i_std REAL, zero_all_day INTEGER, stuck INTEGER, stale_run_min INTEGER, i_profile_json TEXT, v_profile_json TEXT,
    PRIMARY KEY (string_id, date)
);
CREATE INDEX IF NOT EXISTS idx_df_date ON daily_features(date);
CREATE TABLE IF NOT EXISTS inverter_daily (
    inverter_id TEXT, date TEXT, pac_noon_median REAL, pac_peak REAL, pac_noon_cv REAL,
    limited_flag INTEGER, limited_slots_json TEXT, offline_flag INTEGER, pac_profile_json TEXT,
    PRIMARY KEY (inverter_id, date)
);
CREATE TABLE IF NOT EXISTS station_daily (
    station_id TEXT, date TEXT, noon_power REAL, peak_ref REAL, noon_cv REAL, weather_tag TEXT,
    irradiance_kwh_m2 REAL, rain INTEGER, irradiance_source TEXT, PRIMARY KEY (station_id, date)
);
CREATE TABLE IF NOT EXISTS baselines (
    string_id TEXT, date TEXT, segment_start TEXT, group_key TEXT, group_n INTEGER, group_level TEXT,
    group_median_i REAL, ratio_today REAL, baseline_ratio REAL, baseline_n INTEGER,
    dev_today REAL, dev_vs_own REAL, dev_roll7 REAL, persist_days_5 INTEGER, persist_days_3 INTEGER,
    first_breach_date TEXT, v_dev REAL, overcast_dev REAL, n_clear_recent INTEGER, cold_start INTEGER,
    weather_tag TEXT, limited INTEGER, group_noise REAL, orient_exp_ratio REAL, PRIMARY KEY (string_id, date)
);
CREATE INDEX IF NOT EXISTS idx_bl_date ON baselines(date);
CREATE TABLE IF NOT EXISTS inverter_baselines (
    inverter_id TEXT, date TEXT, norm_noon REAL, station_median_norm REAL, station_n INTEGER, inv_dev REAL,
    persist_days INTEGER, weather_tag TEXT, PRIMARY KEY (inverter_id, date)
);
CREATE TABLE IF NOT EXISTS signatures (
    string_id TEXT, date TEXT, weather_tag TEXT, ratio_mean REAL, ratio_std REAL, am_pm_skew REAL,
    dip_depth REAL, dip_start TEXT, dip_end TEXT, outside_dip_ratio REAL, voltage_offset REAL, outage_slots INTEGER, tracker_flag INTEGER,
    PRIMARY KEY (string_id, date)
);
CREATE TABLE IF NOT EXISTS suspects (
    suspect_id TEXT PRIMARY KEY, string_id TEXT, inverter_id TEXT, station_id TEXT, date TEXT, first_date TEXT,
    scope TEXT, grade TEXT, rule_cause TEXT, dev_today REAL, persist_days INTEGER,
    signature_json TEXT, low_confidence INTEGER, archived_shading INTEGER, status TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_susp_date ON suspects(date);
CREATE INDEX IF NOT EXISTS idx_susp_string ON suspects(string_id);
CREATE TABLE IF NOT EXISTS suspect_daily (
    suspect_id TEXT, date TEXT, grade TEXT, rule_cause TEXT, dev_today REAL, persist_days INTEGER, low_confidence INTEGER,
    PRIMARY KEY (suspect_id, date)
);
CREATE TABLE IF NOT EXISTS verdicts (
    suspect_id TEXT PRIMARY KEY, model_version TEXT, cause TEXT, confidence REAL, action TEXT,
    explanation TEXT, proba_json TEXT, novelty_score REAL, created_at TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT, suspect_id TEXT, reviewer TEXT, decision TEXT,
    true_cause TEXT, reject_reason TEXT, note TEXT, reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS workorders (
    escalated_at TEXT, escalation_count INTEGER DEFAULT 0,
    wo_id TEXT PRIMARY KEY, station_id TEXT, roof_area TEXT, suspect_ids_json TEXT, string_ids_json TEXT,
    cause TEXT, symptom TEXT, checklist_json TEXT, loss_kwh_per_day REAL, loss_kwh_total REAL,
    loss_yuan_total REAL, priority REAL, status TEXT, channel TEXT, dispatch_result TEXT,
    created_at TEXT, sent_at TEXT, closed_at TEXT, field_cause TEXT, field_action TEXT, field_note TEXT,
    field_photos_json TEXT, recheck_due TEXT, recheck_result TEXT
);
CREATE TABLE IF NOT EXISTS loss_ledger (
    string_id TEXT, date TEXT, suspect_id TEXT, lost_kwh REAL, lost_yuan REAL, quantified INTEGER,
    PRIMARY KEY (string_id, date)
);
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT, run_date TEXT, agent TEXT, status TEXT,
    started_at TEXT, finished_at TEXT, metrics_json TEXT, message TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    payload TEXT,
    run_after TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, run_after);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT,
    ip TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log(actor, at DESC);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT, run_date TEXT, level TEXT, source TEXT,
    message TEXT, created_at TEXT, resolved INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS model_registry (
    model_version TEXT PRIMARY KEY, trained_at TEXT, n_labels INTEGER, classes_json TEXT,
    metrics_json TEXT, path TEXT, active INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS platform_state (
    key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS param_changes (
    change_id INTEGER PRIMARY KEY AUTOINCREMENT, run_date TEXT, param TEXT, old_value TEXT, new_value TEXT,
    reason TEXT, metrics_json TEXT, status TEXT, created_at TEXT, rolled_back_at TEXT
);
CREATE TABLE IF NOT EXISTS param_overrides (
    param TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS health_checks (
    check_id INTEGER PRIMARY KEY AUTOINCREMENT, run_date TEXT, name TEXT, status TEXT, detail TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reviews_suspect ON reviews(suspect_id);
CREATE INDEX IF NOT EXISTS idx_reviews_at ON reviews(reviewed_at);
CREATE INDEX IF NOT EXISTS idx_runs_date_agent ON pipeline_runs(run_date, agent);
CREATE INDEX IF NOT EXISTS idx_alerts_open ON alerts(resolved, run_date);
CREATE INDEX IF NOT EXISTS idx_health_date ON health_checks(run_date);
CREATE INDEX IF NOT EXISTS idx_wo_status ON workorders(status);
CREATE INDEX IF NOT EXISTS idx_events_target ON events(target_id);
CREATE INDEX IF NOT EXISTS idx_ledger_date ON loss_ledger(date);
"""

# 当前 schema 版本：只在"需要改结构"时 +1，并同步在 _MIGRATION_STEPS 里写一步说明。
# 老库靠 _MIGRATIONS 逐列补齐（幂等），新库直接建到最新；版本号落在 schema_migrations 表里，
# doctor 会显示它，便于判断某个库到底升到哪一版。
SCHEMA_VERSION = 3
_MIGRATION_NOTES = {
    1: "初始版本化：把历史 _MIGRATIONS 的列补齐记成基线",
    2: "interval_* 表纳入列补齐（事件评价日/撤回标记/质量指标列）",
    3: "工单 SLA 升级留痕（escalated_at / escalation_count）",
}

# 老库升级：按表逐列补齐（SQLite 的 CREATE TABLE IF NOT EXISTS 不会加新列）
_MIGRATIONS = {
    "daily_features": {"stale_run_min": "INTEGER", "noon_zero_frac": "REAL", "noon_low_current_v": "REAL",
                       "noon_low_current_v_n": "INTEGER", "noon_current_valid_n": "INTEGER"},
    "baselines": {"group_noise": "REAL", "orient_exp_ratio": "REAL"},
    "station_daily": {"irradiance_source": "TEXT"},
    "strings": {"device_type": "TEXT", "module_type": "TEXT", "n_parallel": "INTEGER", "connection_status": "TEXT", "connection_source": "TEXT",
                "string_voc_v": "REAL", "input_isc_a": "REAL", "module_area_m2": "REAL", "module_efficiency": "REAL",
                "performance_ratio": "REAL", "warranty_degradation_rate": "REAL", "alpha_per_c": "REAL", "combiner_id": "TEXT"},
    "signatures": {"outage_slots": "INTEGER", "tracker_flag": "INTEGER"},
    "model_registry": {"status": "TEXT", "holdout_json": "TEXT"},
    "pipeline_runs": {"attempt": "INTEGER"},
    "workorders": {"escalated_at": "TEXT", "escalation_count": "INTEGER DEFAULT 0"},
    # interval 子系统：这些表是后加的，老库可能整张表不存在（PRAGMA 返回空 → 跳过），
    # 存在但缺列时补齐，否则创建索引/查询会在启动阶段直接报 no such column。
    "interval_events": {"evaluated_day": "TEXT NOT NULL DEFAULT ''"},
    "interval_quality_daily": {"frozen_slots": "INTEGER", "invalid_slots": "INTEGER", "drift_slots": "INTEGER",
                               "interpolated_slots": "INTEGER", "gap_slots": "INTEGER", "health_valid": "INTEGER",
                               "health_expected": "INTEGER", "conflict_slots": "INTEGER", "clock_checked_slots": "INTEGER",
                               "clock_skew_slots": "INTEGER", "source_fallback_slots": "INTEGER", "dc_kwh": "REAL",
                               "energy_pairs": "INTEGER", "theory_kwh": "REAL", "measured_poa_kwh_m2": "REAL"},
    "interval_days": {"through": "TEXT", "revision": "INTEGER", "content_hash": "TEXT"},
    "interval_switches": {"expires_at": "TEXT"},
    "interval_assessments": {"through": "TEXT", "finished_at": "TEXT"},
}


def _d(x) -> str:
    """date/datetime/str → ISO 日期字符串"""
    if isinstance(x, datetime):
        return x.date().isoformat()
    if isinstance(x, date):
        return x.isoformat()
    return str(x)[:10]


class Store:
    """SQLite + Parquet 存取的唯一入口。

    并发模型：进程内多个线程（FastAPI 同步端点跑在线程池）共用一条连接，
    因此所有触碰连接的调用都用可重入锁串行化；跨进程（launchd 定时任务、
    CLI、间隔 tick）靠 WAL + busy_timeout 让写者排队而不是立刻报 database is locked。
    """

    def __init__(self, db_path: Path | str, samples_dir: Path | str, busy_timeout_ms: int = 15000,
                 readonly: bool = False):
        self.db_path = Path(db_path)
        self.samples_dir = Path(samples_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.samples_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.readonly = readonly
        if readonly:
            # 并行 worker 只读：不跑 DDL/迁移，不抢写锁（多个 worker 同时建表正是最不该并发的时刻）
            self._conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True,
                                         check_same_thread=False, timeout=busy_timeout_ms / 1000)
            self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            return
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=busy_timeout_ms / 1000)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._apply_schema()
        try:                                  # 库里有平台凭证，限制为仅本人可读
            os.chmod(self.db_path, 0o600)
        except OSError:                        # Windows / 只读盘
            pass

    def _apply_schema(self) -> None:
        """建表 → 补列 → 建索引。

        顺序很重要：索引可能引用"新列"，而老库里的表还没有那一列。若先建索引再迁移，
        老库启动时会直接 `no such column` 把整个应用（CLI/Web/每日链路）带崩。
        """
        with self._lock:
            script = SCHEMA + INTERVAL_SCHEMA + DISPATCH_SCHEMA + INTERVAL_DAILY_SCHEMA
            statements = [x.strip() for x in script.split(";") if x.strip()]
            tables = [x for x in statements if not x.lstrip().upper().startswith("CREATE INDEX")]
            indexes = [x for x in statements if x.lstrip().upper().startswith("CREATE INDEX")]
            self._conn.executescript(";".join(tables))
        self._migrate()
        with self._lock:
            for stmt in indexes:
                try:
                    self._conn.execute(stmt)
                except sqlite3.OperationalError:
                    continue          # 老表缺列且迁移未覆盖：跳过该索引，不让启动失败
            self._conn.commit()

    def _migrate(self) -> None:
        """自愈：老数据库自动补齐新列，并把版本记进 schema_migrations。

        - 表不存在 → 跳过（新建库的 interval_* 表还未创建时不会炸）
        - ALTER TABLE 加列是幂等的，重复执行安全
        - 迁移前不再整库备份（每次启动都备份太重），改用 `pvdiag backup` 的每日快照兜底
        """
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, note TEXT)")
            applied = {int(r[0]) for r in self._conn.execute("SELECT version FROM schema_migrations")}
            for table, cols in _MIGRATIONS.items():
                have = set(self.table_columns(table))
                if not have:                    # 表还不存在（该模块没启用/旧版本没建过）
                    continue
                for col, typ in cols.items():
                    if col not in have:
                        self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            # 把 1..SCHEMA_VERSION 逐版记台账（已有的跳过）
            for version in range(1, SCHEMA_VERSION + 1):
                if version not in applied:
                    self._conn.execute("INSERT OR IGNORE INTO schema_migrations (version, applied_at, note) VALUES (?,?,?)",
                                       (version, _clock_now().isoformat(timespec="seconds"),
                                        _MIGRATION_NOTES.get(version, "")))
            self._conn.execute(f"PRAGMA user_version={int(SCHEMA_VERSION)}")
            self._conn.commit()

    def schema_version(self) -> int:
        """库的 schema 版本（老库没有台账时返回 PRAGMA user_version，可能为 0）。"""
        with self._lock:
            try:
                row = self._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
            except sqlite3.OperationalError:
                row = None
            if row and row[0] is not None:
                return int(row[0])
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0] or 0)

    def quick_check(self) -> str:
        """SQLite 完整性快速检查：返回 'ok' 或错误描述"""
        try:
            with self._lock:
                return str(self._conn.execute("PRAGMA quick_check").fetchone()[0])
        except Exception as e:  # pragma: no cover
            return f"error: {e}"

    # ------------------------------------------------------------ 基础 SQL
    @contextmanager
    def tx(self):
        """一个事务：成功提交、失败回滚。持锁期间其它线程的读写排队等待。"""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self.tx() as c:
            return c.execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        with self.tx() as c:
            c.executemany(sql, rows)

    def query(self, sql: str, params: Sequence[Any] = ()) -> pd.DataFrame:
        with self._lock:
            return pd.read_sql_query(sql, self._conn, params=list(params))

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        with self._lock:
            cur = self._conn.execute(sql, params)
            row = cur.fetchone()
            return row[0] if row else None

    def upsert_df(self, table: str, df: pd.DataFrame) -> int:
        """INSERT OR REPLACE 整个 DataFrame（列名需与表一致；多余列忽略）"""
        if df is None or df.empty:
            return 0
        cols = [c for c in df.columns if c in self.table_columns(table)]
        df = df[cols].copy()
        for c in cols:
            if pd.api.types.is_datetime64_any_dtype(df[c]):
                df[c] = df[c].dt.strftime("%Y-%m-%d")
            elif df[c].dtype == object:
                df[c] = df[c].map(lambda v: v.isoformat() if isinstance(v, (date, datetime)) else v)
            elif df[c].dtype == bool:
                df[c] = df[c].astype(int)
        placeholders = ",".join("?" * len(cols))
        # 不能再用 INSERT OR REPLACE：它等价于"删除整行再插入"，没提供的列会被清成 NULL
        # （典型事故：只更新 strings 的朝向，把 known_shading/notes/shading_* 一起抹掉）。
        # ON CONFLICT DO UPDATE 只覆盖本次给到的列。
        updates = ",".join(f"{c}=excluded.{c}" for c in cols)
        sql = (f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
               f"ON CONFLICT DO UPDATE SET {updates}")
        rows = [tuple(None if (isinstance(v, float) and pd.isna(v)) else (v.item() if hasattr(v, "item") else v)
                      for v in r) for r in df.itertuples(index=False, name=None)]
        self.executemany(sql, rows)
        return len(rows)

    def table_columns(self, table: str) -> List[str]:
        with self._lock:
            cur = self._conn.execute(f"PRAGMA table_info({table})")
            return [r[1] for r in cur.fetchall()]

    # ------------------------------------------------------------ 平台状态 (token/配额)
    def set_state(self, key: str, value: Any) -> None:
        self.execute("INSERT OR REPLACE INTO platform_state VALUES (?,?,?)",
                     (key, json.dumps(value, ensure_ascii=False, default=str), _clock_now().isoformat()))

    def get_state(self, key: str, default: Any = None) -> Any:
        v = self.scalar("SELECT value_json FROM platform_state WHERE key=?", (key,))
        return json.loads(v) if v is not None else default

    # ------------------------------------------------------------ 5 分钟明细 (Parquet)
    def _part_path(self, kind: str, station_id: str, d: date | str) -> Path:
        p = self.samples_dir / kind / station_id
        p.mkdir(parents=True, exist_ok=True)
        return p / f"{_d(d)}.parquet"

    def write_samples(self, kind: str, station_id: str, df: pd.DataFrame) -> int:
        """kind: 'string' (string_id, ts, current_a, voltage_v) | 'inverter' (inverter_id, ts, pac_kw, status)"""
        if df.empty:
            return 0
        df = df.copy()
        df["ts"] = pd.to_datetime(df["ts"])
        n = 0
        for d, part in df.groupby(df["ts"].dt.date):
            path = self._part_path(kind, station_id, d)
            # 不同进程可能同时补拉同一站日；锁内合并，原子替换让读端只见完整文件。
            from .filelock import file_lock
            with file_lock(path.with_suffix(".lock")):
                if path.exists():
                    part = pd.concat([pd.read_parquet(path), part], ignore_index=True)
                id_col = {"string": "string_id", "inverter": "inverter_id"}.get(kind)
                key = [id_col, "ts"] if id_col else ["ts"]
                if kind == "string" and "source_type" in part:
                    part["source_type"] = part.source_type.fillna("cloud")
                    key.append("source_type")
                part = part.drop_duplicates(subset=key, keep="last").sort_values("ts")
                self._replace_parquet(path, part)
            n += len(part)
        return n

    @staticmethod
    def _replace_parquet(path, frame):
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
        tmp.close()
        try:
            frame.to_parquet(tmp.name, index=False)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def write_interval_points(self, station_id, day, points):
        columns = ("string_id", "ts", "current_a", "voltage_v", "power_w", "poa_w_m2", "cell_temp_c",
                   "quality", "observed", "source_count", "source_type", "source_fallback",
                   "multi_source_conflict", "clock_skew", "interpolated", "device_frozen", "had_invalid",
                   "peer_ok", "soft_ok", "hard_ok", "theory_ok", "estimated", "clipped", "maintenance",
                   "min_i", "max_i")
        path = self._part_path("interval", station_id, day)
        self._replace_parquet(path, points[[c for c in columns if c in points]])

    def interval_evidence(self, station_id, day, string_id):
        path = self.samples_dir / "interval" / station_id / f"{day.isoformat()}.parquet"
        if not path.exists():
            return pd.DataFrame()
        return pd.read_parquet(path, filters=[("string_id", "==", string_id)]).sort_values("ts")

    def read_samples(self, kind: str, station_id: str, d: date | str) -> pd.DataFrame:
        path = self.samples_dir / kind / station_id / f"{_d(d)}.parquet"
        if not path.exists():
            return pd.DataFrame()
        return pd.read_parquet(path)

    def available_dates(self, kind: str, station_id: str) -> List[str]:
        p = self.samples_dir / kind / station_id
        if not p.exists():
            return []
        return sorted(f.stem for f in p.glob("*.parquet"))

    # ------------------------------------------------------------ 常用读取
    def stations(self) -> pd.DataFrame:
        return self.query("SELECT * FROM stations ORDER BY station_id")

    def inverters(self, station_id: Optional[str] = None) -> pd.DataFrame:
        if station_id:
            return self.query("SELECT * FROM inverters WHERE station_id=? ORDER BY inverter_id", (station_id,))
        return self.query("SELECT * FROM inverters ORDER BY inverter_id")

    def strings(self, station_id: Optional[str] = None) -> pd.DataFrame:
        if station_id:
            return self.query("SELECT * FROM strings WHERE station_id=? ORDER BY inverter_id, pv_index", (station_id,))
        return self.query("SELECT * FROM strings ORDER BY station_id, inverter_id, pv_index")

    def events(self) -> pd.DataFrame:
        return self.query("SELECT * FROM events ORDER BY event_date")

    def daily_features(self, station_id: str, start: date | str, end: date | str) -> pd.DataFrame:
        return self.query(
            """SELECT f.* FROM daily_features f JOIN strings s ON s.string_id=f.string_id
               WHERE s.station_id=? AND f.date BETWEEN ? AND ? ORDER BY f.date""",
            (station_id, _d(start), _d(end)))

    def station_daily(self, station_id: str, start: date | str, end: date | str) -> pd.DataFrame:
        return self.query("SELECT * FROM station_daily WHERE station_id=? AND date BETWEEN ? AND ? ORDER BY date",
                          (station_id, _d(start), _d(end)))

    def baselines(self, station_id: str, start: date | str, end: date | str) -> pd.DataFrame:
        return self.query(
            """SELECT b.* FROM baselines b JOIN strings s ON s.string_id=b.string_id
               WHERE s.station_id=? AND b.date BETWEEN ? AND ? ORDER BY b.date""",
            (station_id, _d(start), _d(end)))

    def log_run(self, run_date: date | str, agent: str, status: str, started: datetime,
                metrics: Optional[Dict[str, Any]] = None, message: str = "") -> None:
        self.execute(
            "INSERT INTO pipeline_runs (run_date, agent, status, started_at, finished_at, metrics_json, message) "
            "VALUES (?,?,?,?,?,?,?)",
            (_d(run_date), agent, status, started.isoformat(), _clock_now().isoformat(),
             json.dumps(metrics or {}, ensure_ascii=False, default=str), message))

    def alert(self, run_date: date | str, level: str, source: str, message: str) -> None:
        """写一条告警；同一条未处理告警不重复插入（重跑/补跑同一天不会刷出多行）。"""
        with self.tx() as conn:
            dup = conn.execute("SELECT 1 FROM alerts WHERE resolved=0 AND source=? AND message=? LIMIT 1",
                               (source, message)).fetchone()
            if dup:
                # 同一条未处理告警：把日期/级别刷成最新，看板显示"最近一次"
                conn.execute("UPDATE alerts SET run_date=?, level=?, created_at=? WHERE resolved=0 AND source=? AND message=?",
                             (_d(run_date), level, _clock_now().isoformat(), source, message))
                return
            conn.execute("INSERT INTO alerts (run_date, level, source, message, created_at) VALUES (?,?,?,?,?)",
                         (_d(run_date), level, source, message, _clock_now().isoformat()))

    def dedupe_open_alerts(self) -> int:
        """同一(来源,消息)只留最新一条未处理；历史重复的标记为已处理（不删除，保留审计）。"""
        with self.tx() as conn:
            cur = conn.execute(
                "UPDATE alerts SET resolved=1 WHERE resolved=0 AND alert_id NOT IN "
                "(SELECT MAX(alert_id) FROM alerts WHERE resolved=0 GROUP BY source, message)")
            return int(cur.rowcount or 0)

    def prune_audit(self, keep_days: int = 180) -> int:
        """审计保留：超过 keep_days 的记录删除（留档用 /audit.csv 导出）。"""
        from .clock import today as _today
        cutoff = (_today() - timedelta(days=keep_days)).isoformat()
        with self.tx() as conn:
            cur = conn.execute("DELETE FROM audit_log WHERE substr(at,1,10)<?", (cutoff,))
            return int(cur.rowcount or 0)

    def open_alert_problems(self) -> int:
        """未处理告警按"问题"计数：同一来源+同段前缀算一个问题（重试/连续第 N 次不重复算）。"""
        try:
            return int(self.scalar(
                "SELECT COUNT(DISTINCT source || '|' || substr(message,1,32)) FROM alerts WHERE resolved=0") or 0)
        except Exception:
            return 0

    def resolve_stale_source_alerts(self, source: str, days: int = 1) -> int:
        """把某个来源的陈旧未处理告警折叠掉（如 ingest：数据新鲜度已由巡检守护，历史失败不必常驻看板）。"""
        from .clock import today as _today
        cutoff = (_today() - timedelta(days=days)).isoformat()
        with self.tx() as conn:
            cur = conn.execute("UPDATE alerts SET resolved=1 WHERE resolved=0 AND source=? AND substr(run_date,1,10)<?",
                               (source, cutoff))
            return int(cur.rowcount or 0)

    def prune_alerts(self, resolved_days: int = 90, stale_days: int = 30) -> Dict[str, int]:
        """告警保留：已处理超期删除、长期未处理的自动归档（防止 alerts 表无限增长、看板被历史刷屏）。"""
        from .clock import today as _today
        today = _today()
        old_resolved = (today - timedelta(days=resolved_days)).isoformat()
        old_open = (today - timedelta(days=stale_days)).isoformat()
        with self.tx() as conn:
            deleted = conn.execute("DELETE FROM alerts WHERE resolved=1 AND run_date<?", (old_resolved,)).rowcount or 0
            archived = conn.execute("UPDATE alerts SET resolved=1 WHERE resolved=0 AND run_date<?", (old_open,)).rowcount or 0
        return {"deleted": int(deleted), "archived": int(archived)}

    # ------------------------------------------------------------------ 作业队列
    def enqueue_job(self, kind: str, payload: Optional[dict] = None, *, run_after: Optional[str] = None,
                    max_attempts: int = 3) -> int:
        """把"稍后要做的事"落库：定时任务失败/机器休眠后可以补跑，而不是等下一次触发。"""
        now = _clock_now()
        run_after = run_after or now.isoformat()
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO jobs(kind, payload, run_after, status, attempts, max_attempts, created_at, updated_at) "
                "VALUES (?,?,?,'pending',0,?,?,?)",
                (kind, json.dumps(payload or {}, ensure_ascii=False), run_after, int(max_attempts),
                 now.isoformat(), now.isoformat()))
            return int(cur.lastrowid)

    def claim_jobs(self, limit: int = 5, now: Optional[str] = None) -> List[dict]:
        """原子领取到期的 pending 作业（单消费者语义：先标记 running 再返回）。"""
        now = now or _clock_now().isoformat()
        with self.tx() as conn:
            rows = conn.execute(
                "SELECT job_id FROM jobs WHERE status='pending' AND run_after<=? ORDER BY job_id LIMIT ?",
                (now, int(limit))).fetchall()
            ids = [r[0] for r in rows]
            if ids:
                marks = ",".join("?" * len(ids))
                conn.execute(f"UPDATE jobs SET status='running', updated_at=? WHERE job_id IN ({marks})",
                             [now, *ids])
            claimed = []
            for job_id in ids:
                cur = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,))
                cols = [d[0] for d in cur.description]
                row = cur.fetchone()
                if row:
                    claimed.append(dict(zip(cols, row)))
            return claimed

    def finish_job(self, job_id: int, status: str = "done", error: str = "") -> None:
        with self.tx() as conn:
            conn.execute("UPDATE jobs SET status=?, last_error=?, updated_at=? WHERE job_id=?",
                         (status, error[:1000], _clock_now().isoformat(), int(job_id)))

    def retry_job(self, job_id: int, error: str, delay_seconds: int = 300) -> str:
        """失败重排：未到次数上限 → 退避后 pending；到上限 → failed。返回最终状态。"""
        from datetime import timedelta as _td
        with self.tx() as conn:
            row = conn.execute("SELECT attempts, max_attempts FROM jobs WHERE job_id=?", (int(job_id),)).fetchone()
            if not row:
                return "missing"
            attempts, max_attempts = int(row[0]) + 1, int(row[1])
            status = "pending" if attempts < max_attempts else "failed"
            run_after = (_clock_now() + _td(seconds=max(30, delay_seconds))).isoformat()
            conn.execute("UPDATE jobs SET attempts=?, status=?, last_error=?, run_after=?, updated_at=? WHERE job_id=?",
                         (attempts, status, error[:1000], run_after, _clock_now().isoformat(), int(job_id)))
            return status

    def recent_jobs(self, limit: int = 50, status: Optional[str] = None) -> pd.DataFrame:
        sql, args = "SELECT * FROM jobs", []
        if status:
            sql += " WHERE status=?"
            args.append(status)
        sql += " ORDER BY job_id DESC LIMIT ?"
        args.append(int(limit))
        return self.query(sql, args)

    def job_counts(self) -> Dict[str, int]:
        rows = self.query("SELECT status, COUNT(*) n FROM jobs GROUP BY status")
        return dict(zip(rows["status"], rows["n"])) if not rows.empty else {}

    def audit(self, actor: str, action: str, target: str = "", detail: str = "", ip: str = "") -> None:
        """操作审计：谁（角色/来源）、什么时候、对什么、做了什么。"""
        with self.tx() as conn:
            conn.execute("INSERT INTO audit_log(at, actor, action, target, detail, ip) VALUES (?,?,?,?,?,?)",
                         (_clock_now().isoformat(), actor, action, target, detail[:500], ip))

    def recent_audit(self, limit: int = 100, actor: Optional[str] = None, action: Optional[str] = None) -> pd.DataFrame:
        sql, args = "SELECT * FROM audit_log", []
        clauses = []
        if actor:
            clauses.append("actor=?")
            args.append(actor)
        if action:
            clauses.append("action LIKE ?")
            args.append(f"%{action}%")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY audit_id DESC LIMIT ?"
        args.append(int(limit))
        return self.query(sql, args)

    def audit_actors(self) -> List[str]:
        df = self.query("SELECT DISTINCT actor FROM audit_log WHERE actor IS NOT NULL ORDER BY actor")
        return df["actor"].tolist() if not df.empty else []

    def resolve_alerts(self, source: Optional[str] = None, contains: Optional[str] = None) -> int:
        """条件消失时把旧告警标记为已处理（自愈）：仪表盘只显示"还没解决的"。"""
        sql = "UPDATE alerts SET resolved=1 WHERE resolved=0"
        params: List[Any] = []
        if source:
            sql += " AND source=?"
            params.append(source)
        if contains:
            sql += " AND message LIKE ?"
            params.append(f"%{contains}%")
        with self.tx() as conn:
            return int(conn.execute(sql, params).rowcount or 0)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
