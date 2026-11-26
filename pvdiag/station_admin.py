"""电站运维：清点 / 下线移除 / 回滚还原。

为什么要单独一个模块：一座电站的数据散在 30 多张表和三处 Parquet 目录里
（档案 → 日特征/基线/签名 → 嫌疑/判定/复核 → 工单 → 损失台账 → 间隔诊断 →
5 分钟与间隔明细 → platform_state 里的拉数/授权状态）。手工 DELETE 一定会漏，
漏一处就留下"幽灵电站"：看板还在、间隔任务还在重试、告警天天刷。

这里提供三件事：
- ``station_summary``  一眼看清每座站有没有数据、拉数是否连续失败
- ``remove_station``   级联删除，删前默认整站导出到 data/backups/（可还原）
- ``restore_station``  用导出文件把整站写回（INSERT OR REPLACE，幂等）

安全闸门：最近 ``stale_days`` 天内还有明细/日特征的电站视为"有数据"，
必须显式 ``force=True`` 才允许删除；无数据站点（从未取到数据或长期停更）可直接删。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

import pandas as pd

# 级联删除顺序：先删依赖方（引用 suspect/event/string 的），再删被引用方。
# 每项 (表名, 关联列)。关联列在 _ids() 里对应到该站已收集的 id 集合。
_CASCADE: Sequence[tuple[str, str]] = (
    ("interval_actions", "event_id"),
    ("interval_retests", "event_id"),
    ("interval_cases", "event_id"),
    ("interval_merges", "event_id"),
    ("interval_delivery", "event_id"),
    ("interval_events", "station_id"),
    ("interval_daily_metrics", "station_id"),
    ("interval_quality_daily", "station_id"),
    ("interval_assessments", "station_id"),
    ("interval_settlements", "station_id"),
    ("interval_days", "station_id"),
    ("interval_contacts", "station_id"),
    ("interval_switches", "scope"),
    ("reviews", "suspect_id"),
    ("verdicts", "suspect_id"),
    ("suspect_daily", "suspect_id"),
    ("suspects", "station_id"),
    ("workorders", "station_id"),
    ("loss_ledger", "string_id"),
    ("signatures", "string_id"),
    ("baselines", "string_id"),
    ("daily_features", "string_id"),
    ("inverter_baselines", "inverter_id"),
    ("events", "target_id"),
    ("strings", "station_id"),
    ("inverters", "station_id"),
    ("station_daily", "station_id"),
    ("stations", "station_id"),
)

def _values(ids: Dict[str, List[str]], column: str) -> List[str]:
    """关联列 → 该站已收集的 id 集合（events 的 target_id 覆盖站/机/串三种目标）。"""
    return ids.get("any_target" if column == "target_id" else column, [])


def _ids(store, station_id: str) -> Dict[str, List[str]]:
    """收集该站的全部主键，供各表按列匹配删除。"""
    q = lambda sql: [str(v) for v in store.query(sql, (station_id,)).iloc[:, 0].tolist()]
    ids = {
        "station_id": [station_id],
        "string_id": q("SELECT string_id FROM strings WHERE station_id=?"),
        "inverter_id": q("SELECT inverter_id FROM inverters WHERE station_id=?"),
        "suspect_id": q("SELECT suspect_id FROM suspects WHERE station_id=?"),
        "event_id": q("SELECT event_id FROM interval_events WHERE station_id=?"),
    }
    ids["scope"] = ids["station_id"]
    # events 用 scope+target_id 定位：站级/整机级/组串级三种目标一次覆盖
    ids["any_target"] = list(dict.fromkeys(ids["station_id"] + ids["inverter_id"] + ids["string_id"]))
    return ids


def _chunks(values: List[str], size: int = 400) -> Iterable[List[str]]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _count(store, table: str, column: str, values: List[str]) -> int:
    if not values:
        return 0
    n = 0
    for part in _chunks(values):
        marks = ",".join("?" * len(part))
        n += int(store.scalar(f"SELECT COUNT(*) FROM {table} WHERE {column} IN ({marks})", part) or 0)
    return n


def _rows(store, table: str, column: str, values: List[str]) -> pd.DataFrame:
    if not values:
        return pd.DataFrame()
    frames = []
    for part in _chunks(values):
        marks = ",".join("?" * len(part))
        frames.append(store.query(f"SELECT * FROM {table} WHERE {column} IN ({marks})", part))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _delete(conn, table: str, column: str, values: List[str]) -> int:
    """在调用方的事务连接上执行删除（不自行提交，保证整站删除要么全成要么全滚）。"""
    if not values:
        return 0
    n = 0
    for part in _chunks(values):
        marks = ",".join("?" * len(part))
        cur = conn.execute(f"DELETE FROM {table} WHERE {column} IN ({marks})", part)
        n += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
    return n


# --------------------------------------------------------------------------- 清点
def station_summary(store, stale_days: int = 7) -> pd.DataFrame:
    """每站：档案规模 / 最新数据日 / 数据时延 / 连续失败次数 / 结论（正常·停更·未接入）。"""
    cutoff = (date.today() - timedelta(days=stale_days)).isoformat()
    rows: List[Dict[str, Any]] = []
    for st in store.query("SELECT * FROM stations ORDER BY station_id").itertuples():
        latest_feat = store.scalar(
            "SELECT MAX(f.date) FROM daily_features f JOIN strings s USING(string_id) WHERE s.station_id=?",
            (st.station_id,))
        latest_sample = store.scalar(
            "SELECT MAX(d.date) FROM station_daily d WHERE d.station_id=?", (st.station_id,))
        n_strings = int(store.scalar("SELECT COUNT(*) FROM strings WHERE station_id=?", (st.station_id,)) or 0)
        n_inv = int(store.scalar("SELECT COUNT(*) FROM inverters WHERE station_id=?", (st.station_id,)) or 0)
        n_open = int(store.scalar(
            "SELECT COUNT(*) FROM suspects WHERE station_id=? AND status IN ('open','reviewing','confirmed','dispatched')",
            (st.station_id,)) or 0)
        failures = int(store.get_state(f"ingest:{st.station_id}:failures", 0) or 0)
        last_ok = (store.get_state(f"ingest:{st.station_id}:last_ok") or {}).get("date")
        fresh = bool(latest_feat and str(latest_feat) >= cutoff)
        if freshest := str(latest_feat or last_ok or ""):
            lag = (date.today() - date.fromisoformat(freshest)).days
        else:
            lag = None
        if not n_strings and not latest_feat:
            state = "未接入（从无数据）"
        elif fresh:
            state = "正常"
        elif lag is None:
            state = "无数据"
        else:
            state = f"停更 {lag} 天" + (f"，连续失败 {failures} 次" if failures else "")
        rows.append({
            "station_id": st.station_id, "name": st.name, "platform": st.platform,
            "strings": n_strings, "inverters": n_inv, "open_cases": n_open,
            "latest_feature": latest_feat, "latest_station_day": latest_sample,
            "lag_days": lag, "ingest_failures": failures, "has_data": bool(n_strings and latest_feat),
            "fresh": fresh, "state": state,
        })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- 删除
def remove_station(store, settings, station_id: str, *, dry_run: bool = False, force: bool = False,
                   stale_days: int = 7, keep_samples: bool = False, backup: bool = True,
                   backup_dir: Optional[Path] = None, purge_reports: bool = False) -> Dict[str, Any]:
    """级联删除一座电站。返回 {counts, backup_path, removed, refused, reason}。"""
    station = store.query("SELECT station_id, name FROM stations WHERE station_id=?", (station_id,))
    if station.empty:
        return {"removed": False, "refused": True, "reason": f"电站 {station_id} 不在 stations 表里", "counts": {}}

    summary = station_summary(store, stale_days=stale_days)
    row = summary[summary.station_id == station_id].iloc[0].to_dict()
    if not force and row["fresh"]:
        return {"removed": False, "refused": True, "counts": {},
                "reason": f"电站 {station_id} 最近 {stale_days} 天内仍有数据（最新 {row['latest_feature']}），"
                          f"确认要下线请加 --force"}

    ids = _ids(store, station_id)
    counts: Dict[str, int] = {}
    for table, column in _CASCADE:
        values = _values(ids, column)
        if not values:
            continue
        n = _count(store, table, column, values)
        if n:
            counts[table] = n

    result: Dict[str, Any] = {"removed": False, "refused": False, "station_id": station_id,
                              "name": row.get("name"), "state": row.get("state"),
                              "counts": counts, "keep_samples": keep_samples}
    if dry_run:
        result["dry_run"] = True
        result["samples"] = _sample_dirs(settings, station_id)
        return result

    backup_path = None
    if backup:
        backup_path = _write_backup(store, station_id, ids, backup_dir or (settings.data_dir / "backups"))
        result["backup_path"] = str(backup_path)

    try:
        with store.tx() as conn:
            for table, column in _CASCADE:
                values = _values(ids, column)
                if values:
                    _delete(conn, table, column, values)
    except Exception as e:                       # 事务失败：整站回滚，不留半删状态
        result["reason"] = f"删除失败并已回滚：{e}"
        return result

    # 事务外：文件与平台状态（不可回滚，失败只告警不影响库一致性）
    removed_dirs = _remove_samples(settings, station_id) if not keep_samples else []
    keys = _remove_state(store, station_id)
    bulletins = _purge_bulletins(store, station_id)
    alerts = _resolve_alerts(store, station_id)
    result.update({"removed": True, "removed_sample_dirs": removed_dirs,
                   "removed_state_keys": keys, "purged_bulletins": bulletins, "resolved_alerts": alerts})
    if purge_reports:
        result["purged_reports"] = _purge_reports(settings, station_id)
    return result


def _resolve_alerts(store, station_id: str) -> int:
    """把还挂在看板上的该站旧告警标为已处理——站都下线了，别天天再报它停更。"""
    cur = store.execute("UPDATE alerts SET resolved=1 WHERE resolved=0 AND message LIKE ?", (f"%{station_id}%",))
    return int(cur.rowcount or 0)


def _purge_bulletins(store, station_id: str) -> int:
    """周期简报是派生数据：payload 里还引用已下线电站的，直接删掉等下次重算。"""
    rows = store.query("SELECT period, end_day FROM interval_bulletins WHERE payload_json LIKE ?",
                       (f"%{station_id}%",))
    for r in rows.itertuples(index=False):
        store.execute("DELETE FROM interval_bulletins WHERE period=? AND end_day=?", (r.period, r.end_day))
    return len(rows)


def _purge_reports(settings, station_id: str) -> int:
    """可选：删掉历史日报目录里提到该站的那几天（默认保留，日报是巡检留档）。"""
    n = 0
    reports = Path(settings.reports_dir)
    if not reports.exists():
        return 0
    for folder in reports.iterdir():
        for name in ("report.json", "report.md"):
            f = folder / name
            if f.is_file() and station_id in f.read_text(encoding="utf-8", errors="ignore"):
                f.unlink()
                n += 1
                break
    return n


def _sample_dirs(settings, station_id: str) -> List[str]:
    found = []
    for kind in ("string", "inverter", "interval"):
        p = Path(settings.samples_dir) / kind / station_id
        if p.exists():
            found.append(str(p))
    return found


def _remove_samples(settings, station_id: str) -> List[str]:
    import shutil
    removed = []
    for path in _sample_dirs(settings, station_id):
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path)
    return removed


def _remove_state(store, station_id: str) -> List[str]:
    """清掉该站的拉数/授权/缓存状态键，并把 interval:last_run 里的该站摘掉。"""
    keys = [k for k in store.query("SELECT key FROM platform_state").key.tolist()
            if f":{station_id}:" in k or k.endswith(f":{station_id}") or f"narrative:{station_id}-" in k]
    for k in keys:
        store.execute("DELETE FROM platform_state WHERE key=?", (k,))
    last = store.get_state("interval:last_run") or {}
    if isinstance(last, dict) and isinstance(last.get("stations"), list):
        kept = [s for s in last["stations"] if s.get("station") != station_id]
        if len(kept) != len(last["stations"]):
            last["stations"] = kept
            store.set_state("interval:last_run", last)
    return keys


# --------------------------------------------------------------------------- 备份 / 还原
def _write_backup(store, station_id: str, ids: Dict[str, List[str]], folder: Path) -> Path:
    """整站导出为 gzip JSON（一座 288 串的站 indent 后 14MB，压缩后约 0.6MB）。"""
    import gzip
    folder.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {"station_id": station_id, "created_at": datetime.now().isoformat(),
                               "schema": "pvdiag-station-backup-v1", "tables": {}}
    for table, column in _CASCADE:
        values = _values(ids, column)
        if not values:
            continue
        df = _rows(store, table, column, values)
        if not df.empty:
            payload["tables"][table] = json.loads(df.to_json(orient="records", force_ascii=False))
    path = folder / f"station-{station_id}-{datetime.now():%Y%m%d-%H%M%S}.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, default=str)
    return path


def restore_station(store, path: Path | str) -> Dict[str, int]:
    """把 remove_station 的备份写回（按备份里的表顺序 INSERT OR REPLACE）。兼容 .json 与 .json.gz。"""
    import gzip
    source = Path(path)
    if source.suffix == ".gz":
        with gzip.open(source, "rt", encoding="utf-8") as f:
            payload = json.load(f)
    else:
        payload = json.loads(source.read_text(encoding="utf-8"))
    if payload.get("schema") != "pvdiag-station-backup-v1":
        raise ValueError("不是 pvdiag 电站备份文件")
    restored: Dict[str, int] = {}
    for table, rows in payload.get("tables", {}).items():
        if not rows:
            continue
        cols = [c for c in rows[0] if c in store.table_columns(table)]
        marks = ",".join("?" * len(cols))
        with store.tx() as conn:
            conn.executemany(
                f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({marks})",
                [tuple(r.get(c) for c in cols) for r in rows])
        restored[table] = len(rows)
    return restored
