"""launchd 每 5 分钟唤醒。每个完成的 15min 时段至多采集一次。"""
import logging
import subprocess
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .config import Settings
from .filelock import file_lock
from .storage import Store


def main():
    settings = Settings.load()
    if not settings.interval_monitoring:
        return
    settings.ensure_dirs()
    now = datetime.now(ZoneInfo(settings.timezone))
    slot = now.replace(minute=15*(now.minute//15), second=0, microsecond=0)
    store = Store(settings.db_path, settings.samples_dir)
    try:
        with file_lock(settings.data_dir / ".interval-tick.lock"):
            scheduled_day = str(now.date())
            store.execute("INSERT OR IGNORE INTO interval_settlements(station_id,day) SELECT station_id,? FROM stations", (scheduled_day,))
            last = store.get_state("interval:watchdog", {})
            if last.get("heartbeat") and now - datetime.fromisoformat(last["heartbeat"]) > timedelta(minutes=15):
                store.alert(now.date(), "warn", "interval_watchdog", "周期心跳中断超过 15 分钟，调度已恢复")
            current = {**last, "heartbeat": now.isoformat(timespec="seconds")}
            store.set_state("interval:watchdog", current)
            if last.get("slot") == slot.isoformat():
                return
            try:
                subprocess.run([sys.executable, "-m", "pvdiag.cli", "intervals", "--collect"], check=True, timeout=850)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                store.alert(now.date(), "error", "interval_watchdog", f"周期任务失败，本时段下一次心跳重试（{type(exc).__name__}）")
                logging.error("周期任务失败 %s", type(exc).__name__)
                raise SystemExit(1) from None
            store.set_state("interval:watchdog", {**current, "slot": slot.isoformat()})
    finally:
        store.close()


if __name__ == "__main__":
    main()
