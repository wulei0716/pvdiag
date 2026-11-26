"""数据库快照：一致性备份 + 保留份数。

为什么不能用 `cp data/pvdiag.sqlite`：库开在 WAL 模式，热拷贝会漏掉 `-wal` 里已提交
但未 checkpoint 的事务，恢复出来是"少几小时数据"的库，而且没有任何报错。
`VACUUM INTO` 让 SQLite 自己写一份一致快照（同时也把碎片压实），是官方推荐的在线备份方式。

用法：`pvdiag backup`（默认保留最近 7 份），定时任务里每天跑一次即可。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from .config import Settings


def snapshot(settings: Settings, out_dir: Optional[Path] = None, keep: int = 7, prefix: str = "db") -> Dict:
    """生成一致性快照并清理旧份。返回 {path, size_mb, kept, pruned}。"""
    folder = Path(out_dir) if out_dir else (settings.data_dir / "backups")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}.sqlite"
    db_path = Path(settings.db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"数据库不存在：{db_path}")

    # VACUUM INTO 要求目标文件不存在；先写临时名再原子改名，避免半成品被当成备份
    tmp = target.with_suffix(".sqlite.tmp")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        conn.execute("VACUUM INTO ?", (str(tmp),))
    finally:
        conn.close()

    check = sqlite3.connect(str(tmp))
    try:
        integrity = str(check.execute("PRAGMA quick_check").fetchone()[0])
    finally:
        check.close()
    if integrity != "ok":                     # 快照本身坏了就绝不留下
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"备份校验失败：{integrity}")
    tmp.replace(target)

    pattern = f"{prefix}-*.sqlite"
    existing: List[Path] = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    pruned = []
    for old in existing[max(keep, 1):]:
        old.unlink(missing_ok=True)
        pruned.append(old.name)
    return {"path": str(target), "size_mb": round(target.stat().st_size / 1e6, 1),
            "integrity": integrity, "kept": min(len(existing), max(keep, 1)), "pruned": pruned}


def latest_backup(settings: Settings, prefix: str = "db") -> Optional[Path]:
    folder = Path(settings.data_dir) / "backups"
    if not folder.exists():
        return None
    files = sorted(folder.glob(f"{prefix}-*.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None
