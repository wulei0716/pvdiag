"""统一"现在/今天"：一律按 settings.timezone 解释，不用宿主本地时间。

容器里 Dockerfile 没设 TZ 时 `date.today()` 是 UTC——晚上 21:00 之后的上海时间会被算成前一天，
日报日期、复核统计窗口、"最近 2 天" 这类判断都会错开一天。这里把站点时区做成进程级默认，
调用方只写 `clock.today()`，不再各自 `date.today()`。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

_DEFAULT_TZ = "Asia/Shanghai"


def configure(timezone: Optional[str]) -> None:
    global _DEFAULT_TZ
    if timezone:
        _DEFAULT_TZ = timezone


def _zone() -> ZoneInfo:
    return ZoneInfo(_DEFAULT_TZ)


def now() -> datetime:
    """站点本地时间（naive，因为库里存的就是 naive ISO 字符串）。"""
    return datetime.now(_zone()).replace(tzinfo=None)


def today() -> date:
    return now().date()


def fromiso(value: str) -> datetime:
    return datetime.fromisoformat(value)
