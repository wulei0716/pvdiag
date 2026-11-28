"""每日收尾：数据库快照 + 日志轮转 + 告警保留/去重。

CLI（`pvdiag maintain`）与作业队列共用同一份实现，避免两套逻辑漂移。
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List

from .backup import snapshot
from .config import Settings
from .storage import Store


def rotate_logs(logs_dir, limit_mb: int = 20) -> List[str]:
    """超过阈值的日志重命名轮转（launchd 的 >> 重定向自己不会轮转）。"""
    import pathlib
    logs = pathlib.Path(logs_dir)
    if not logs.exists():
        return []
    limit = max(1, int(limit_mb)) * 1024 * 1024
    rotated = []
    for f in sorted(logs.glob("*.log")):
        try:
            if f.stat().st_size <= limit:
                continue
            dest = f.with_suffix(f".{datetime.now():%Y%m%d}.log")
            f.replace(dest)
            if dest.stat().st_size == 0:
                dest.unlink()
            rotated.append(f.name)
        except OSError:
            continue
    return rotated


def run_maintain(settings: Settings, keep: int = 7, log_mb: int = 20) -> Dict:
    result: Dict = {"keep": keep, "log_mb": log_mb}
    result["snapshot"] = snapshot(settings, keep=keep)
    result["rotated"] = rotate_logs(settings.data_dir / "logs", log_mb)
    store = Store(settings.db_path, settings.samples_dir)
    try:
        pruned = store.prune_alerts(stale_days=7)
        pruned["deduped"] = store.dedupe_open_alerts()
        pruned["ingest_folded"] = store.resolve_stale_source_alerts("ingest", days=1)
        pruned["audit_deleted"] = store.prune_audit(keep_days=180)
    finally:
        store.close()
    result["alerts"] = pruned
    return result
