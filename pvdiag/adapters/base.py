"""平台适配器接口：三家云平台 + 本地 CSV，全部输出统一列。

统一输出：
- 组串 5 分钟明细：string_id, ts, current_a, voltage_v
  优化器 / 微型逆变器只有功率时给 power_w：有电压则 I = P/U，否则按 100V 虚拟电压折算（互比只看比值，绝对量纲不影响）
- 逆变器 5 分钟明细：inverter_id, ts, pac_kw, status
- 设备清单：inverter_id, name, model, rated_ac_kw, n_strings
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

STRING_COLS = ["string_id", "ts", "current_a", "voltage_v"]
POWER_ONLY_VIRTUAL_V = 100.0          # 只有功率的设备（优化器/微逆）折算电流用的虚拟电压：I = P / 100V
INVERTER_COLS = ["inverter_id", "ts", "pac_kw", "status"]


@dataclass
class FetchResult:
    strings: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=STRING_COLS))
    inverters: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=INVERTER_COLS))
    irradiance: Optional[pd.DataFrame] = None     # 可选：ts, ghi_w_m2（有辐照仪/卫星数据时）
    calls_used: int = 0
    notes: List[str] = field(default_factory=list)


class PlatformAuthorizationError(RuntimeError):
    """The platform requires credentials, renewed consent, or access permissions."""


class PlatformAdapter(ABC):
    platform: str = "base"

    def __init__(self, station_id: str, config: Dict[str, Any], state_get=None, state_set=None):
        self.station_id = station_id
        self.config = config or {}
        self._state_get = state_get or (lambda k, d=None: d)
        self._state_set = state_set or (lambda k, v: None)

    @abstractmethod
    def list_devices(self) -> pd.DataFrame: ...

    @abstractmethod
    def fetch(self, start: date, end: date) -> FetchResult:
        """拉取 [start, end] 闭区间的 5 分钟数据。实现方负责分批、限流与 token 续期。"""

    # ---- 通用工具 ----
    @staticmethod
    def date_batches(start: date, end: date, batch_days: int) -> List[tuple[date, date]]:
        out, cur = [], start
        while cur <= end:
            nxt = min(cur + timedelta(days=batch_days - 1), end)
            out.append((cur, nxt))
            cur = nxt + timedelta(days=1)
        return out

    @staticmethod
    def normalize_strings(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return pd.DataFrame(columns=STRING_COLS)
        df = df.copy()
        if "source" in df:
            df = df[~df["source"].astype(str).str.lower().isin(["realtime", "real_time", "live"])]
        if "is_realtime" in df:
            df = df[~df["is_realtime"].astype(str).str.lower().isin(["true", "1", "1.0", "yes"])]
        if "power_w" in df.columns:                      # 优化器/微逆：功率 → 等效电流
            p = pd.to_numeric(df["power_w"], errors="coerce")
            v = pd.to_numeric(df["voltage_v"], errors="coerce") if "voltage_v" in df.columns else pd.Series(np.nan, index=df.index)
            if "current_a" not in df.columns:
                df["current_a"] = np.nan
            cur = pd.to_numeric(df["current_a"], errors="coerce")
            v_eff = v.where(v > 0, POWER_ONLY_VIRTUAL_V)
            df["current_a"] = cur.where(cur.notna(), p / v_eff)
            df["voltage_v"] = v.where(v > 0, POWER_ONLY_VIRTUAL_V)
        for c in ("current_a", "voltage_v"):
            if c not in df.columns:
                df[c] = np.nan
        extra = ["poa_w_m2", "cell_temp_c", "maintenance", "clipped", "estimated", "offline", "power_w",
                 "source_type", "clock_offset_s", "source", "is_realtime"]
        df = df[STRING_COLS + [c for c in extra if c in df]].copy()
        df["ts"] = pd.to_datetime(df["ts"], errors="coerce")   # 保留历史源时间，按判定周期对齐
        df["current_a"] = pd.to_numeric(df["current_a"], errors="coerce")
        df["voltage_v"] = pd.to_numeric(df["voltage_v"], errors="coerce")
        keys = ["string_id", "ts"] + (["source_type"] if "source_type" in df else [])
        df = df.dropna(subset=["ts"]).drop_duplicates(subset=keys, keep="last")
        return df.sort_values(["string_id", "ts"]).reset_index(drop=True)

    @staticmethod
    def normalize_inverters(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return pd.DataFrame(columns=INVERTER_COLS)
        extra = [c for c in ("pdc_kw", "daily_ac_kwh", "clipped", "offline", "maintenance") if c in df]
        df = df.reindex(columns=INVERTER_COLS + extra).copy()
        df["ts"] = pd.to_datetime(df["ts"]).dt.floor("5min")
        df["pac_kw"] = pd.to_numeric(df["pac_kw"], errors="coerce")
        df = df.dropna(subset=["ts"]).drop_duplicates(subset=["inverter_id", "ts"], keep="last")
        return df.sort_values(["inverter_id", "ts"]).reset_index(drop=True)


def build_adapter(platform: str, station_id: str, config: Dict[str, Any], store=None) -> PlatformAdapter:
    from .csv_adapter import CsvAdapter
    from .huawei import HuaweiAdapter
    from .ginlong import GinlongAdapter
    from .sungrow import SungrowAdapter

    cls = {"csv": CsvAdapter, "huawei": HuaweiAdapter, "ginlong": GinlongAdapter, "sungrow": SungrowAdapter}.get(platform)
    if cls is None:
        raise ValueError(f"未知平台: {platform}")
    sg = store.get_state if store else None
    ss = store.set_state if store else None
    return cls(station_id, config, sg, ss)
