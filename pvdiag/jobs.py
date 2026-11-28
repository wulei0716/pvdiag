"""轻量作业队列：把"稍后要做的事"落库，失败可重排。

为什么需要：daily/间隔/导出都由 launchd 触发，失败只能等下一次；机器休眠跨过的时点也没有补跑。
这里不做通用调度器，只接管**幂等的离线作业**（备份、维护、静态站导出、回补），
成功/失败/重试都留痕，`pvdiag jobs run` 由定时任务或人工调用。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, Optional

from .config import Settings
from .storage import Store

HANDLERS: Dict[str, Callable[[Settings, dict], str]] = {}


def handler(kind: str):
    def wrap(fn):
        HANDLERS[kind] = fn
        return fn
    return wrap


@handler("backup")
def _backup(settings: Settings, payload: dict) -> str:
    from .backup import snapshot
    res = snapshot(settings, keep=int(payload.get("keep", 7)))
    return f"快照 {res['path']}（{res['size_mb']} MB，保留 {res['kept']} 份）"


@handler("maintain")
def _maintain(settings: Settings, payload: dict) -> str:
    from .cli import cmd_maintain
    from types import SimpleNamespace
    cmd_maintain(SimpleNamespace(config="", data_dir=str(settings.data_dir), verbose=False, workers=None,
                                 keep=int(payload.get("keep", 7)), log_mb=int(payload.get("log_mb", 20))))
    return "维护完成"


@handler("export_site")
def _export_site(settings: Settings, payload: dict) -> str:
    from .static_site import export_site
    out = Path(payload.get("out") or (settings.data_dir / "site"))
    res = export_site(settings, out)
    return f"导出 {len(res['files'])} 页到 {out}"


@handler("backfill")
def _backfill(settings: Settings, payload: dict) -> str:
    from .orchestrator import DailyPipeline
    store = Store(settings.db_path, settings.samples_dir)
    try:
        start, end = payload.get("start"), payload.get("end")
        if not start or not end:
            raise ValueError("backfill 作业需要 payload.start / payload.end")
        pipe = DailyPipeline(settings, store=store, ingest=bool(payload.get("ingest", False)))
        pipe.run_range(start, end) if hasattr(pipe, "run_range") else pipe.backfill(start, end)
        return f"回补 {start}~{end}"
    finally:
        store.close()


def register_default_jobs(store: Store) -> None:
    """每日任务把例行作业排进来（幂等：同一 kind+run_after 已排队就不重复）。"""
    from .clock import today as _today
    today = _today().isoformat()
    existing = store.query("SELECT kind FROM jobs WHERE status IN ('pending','running')")
    queued = set(existing["kind"]) if not existing.empty else set()
    for kind, payload in (("backup", {"keep": 7}), ("maintain", {"keep": 7})):
        if kind not in queued:
            store.enqueue_job(kind, payload, run_after=f"{today}T00:00:00")


def run_jobs(settings: Settings, store: Store, limit: int = 5, now: Optional[str] = None) -> Dict[str, int]:
    """处理到期作业；每个作业独立成败，失败按退避重排。"""
    stats = {"claimed": 0, "done": 0, "retried": 0, "failed": 0, "unknown": 0}
    for job in store.claim_jobs(limit=limit, now=now):
        stats["claimed"] += 1
        kind = job["kind"]
        fn = HANDLERS.get(kind)
        if fn is None:
            store.finish_job(job["job_id"], "failed", f"未知作业类型 {kind}")
            stats["unknown"] += 1
            continue
        try:
            payload = json.loads(job.get("payload") or "{}")
            detail = fn(settings, payload)
            store.finish_job(job["job_id"], "done", detail[:500])
            stats["done"] += 1
        except Exception as exc:                       # noqa: BLE001 - 作业失败必须落库并重排
            status = store.retry_job(job["job_id"], f"{type(exc).__name__}: {exc}")
            stats["retried" if status == "pending" else "failed"] += 1
    return stats
