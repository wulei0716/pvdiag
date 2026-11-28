"""健康自检（`pvdiag doctor` / MonitorAgent 每日自动跑）：
数据库完整性、磁盘、数据新鲜度、调度是否在跑、模型文件、配置自洽、覆盖层、输出目录可写。
每项 ok / warn / fail + 一句可操作的说明，写入 health_checks 表；fail 由 MonitorAgent 推送。
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List

from .config import Settings
from .storage import SCHEMA_VERSION, Store

def _clock_now():
    """审计时间戳统一按站点时区（展示一致；业务日期见 clock.today）"""
    from .clock import now as _now
    return _now()




def run_health_checks(settings: Settings, store: Store, run_date: date) -> List[Dict]:
    checks: List[Dict] = []
    add = lambda name, status, detail: checks.append({"name": name, "status": status, "detail": detail})

    # 数据库
    version = store.schema_version()
    add("数据库 schema", "ok" if version == SCHEMA_VERSION else "warn",
        f"v{version}（代码要求 v{SCHEMA_VERSION}）" + ("" if version == SCHEMA_VERSION else "：升级不完整，检查 migrations"))
    qc = store.quick_check()
    add("sqlite 完整性", "ok" if qc == "ok" else "fail", qc if qc != "ok" else "PRAGMA quick_check ok")
    try:
        wal = settings.db_path.with_name(settings.db_path.name + "-wal")
        wal_mb = wal.stat().st_size / 1e6 if wal.exists() else 0.0
        add("sqlite WAL 大小", "ok" if wal_mb < 512 else "warn", f"{wal_mb:.0f} MB" + ("，建议 `pvdiag doctor --vacuum`" if wal_mb >= 512 else ""))
    except Exception as e:  # pragma: no cover
        add("sqlite WAL 大小", "warn", str(e))

    # 磁盘
    try:
        usage = shutil.disk_usage(settings.data_dir)
        free_gb = usage.free / 1e9
        add("磁盘剩余", "ok" if free_gb > 5 else ("warn" if free_gb > 1 else "fail"), f"{free_gb:.1f} GB 可用（data_dir={settings.data_dir}）")
    except Exception as e:  # pragma: no cover
        add("磁盘剩余", "warn", str(e))

    # 输出目录可写
    for name, p in (("outbox 可写", settings.outbox_dir), ("reports 可写", settings.reports_dir), ("models 可写", settings.models_dir)):
        try:
            p.mkdir(parents=True, exist_ok=True)
            t = p / ".write_test"
            t.write_text("ok", encoding="utf-8")
            t.unlink()
            add(name, "ok", str(p))
        except Exception as e:
            add(name, "fail", f"{p}: {e}")

    # 数据新鲜度
    stations = store.stations()
    if stations.empty:
        add("电站档案", "warn", "无电站档案（先 pvdiag import-profiles 或 simulate）")
    for st in stations["station_id"]:
        ds = store.available_dates("string", st)
        if not ds:
            add(f"数据新鲜度 {st}", "warn", "尚无明细数据")
            continue
        lag = (run_date - date.fromisoformat(ds[-1])).days
        fails = int(store.get_state(f"ingest:{st}:failures", 0) or 0)
        status = "ok" if lag <= settings.ingest.stale_data_alert_days else ("warn" if lag <= 5 else "fail")
        add(f"数据新鲜度 {st}", status, f"最后数据 {ds[-1]}（时延 {lag} 天）" + (f"，连续拉取失败 {fails} 次" if fails else ""))

    # 调度是否在跑：最近一次完整流水线
    last = store.query("SELECT MAX(run_date) d FROM pipeline_runs WHERE agent='monitor'")
    last_d = last["d"].iloc[0] if not last.empty else None
    if last_d:
        gap = (run_date - date.fromisoformat(last_d)).days
        add("每日巡检调度", "ok" if gap <= 1 else ("warn" if gap <= 3 else "fail"), f"最近一次完整巡检 {last_d}" + (f"，已 {gap} 天未跑：检查 launchd/cron" if gap > 1 else ""))
    else:
        add("每日巡检调度", "warn", "尚未跑过完整巡检")
    # 只看当天最近一轮（以最后一次 profile/ingest 开跑为界），早上失败、修好重跑成功不算
    first = store.scalar("SELECT MAX(started_at) FROM pipeline_runs WHERE run_date=? AND agent IN ('ingest','profile')", (run_date.isoformat(),)) or "0000"
    failed = store.query("SELECT agent, message FROM pipeline_runs WHERE run_date=? AND status='fail' AND started_at>=?", (run_date.isoformat(), first))
    add("今日智能体", "ok" if failed.empty else "fail", "全部正常" if failed.empty else "失败：" + "；".join(f"{r.agent}: {r.message[:80]}" for r in failed.itertuples()))

    # 模型
    mr = store.query("SELECT model_version, path, trained_at FROM model_registry WHERE active=1")
    if mr.empty:
        add("分类模型", "ok", "规则代理（标注不足或未训练）")
    else:
        p = Path(str(mr["path"].iloc[0] or ""))
        trained = str(mr["trained_at"].iloc[0] or "")[:10] or "未知日期"
        add("分类模型", "ok" if p.exists() else "fail", f"{mr['model_version'].iloc[0]} 训练于 {trained}" + ("" if p.exists() else f"，模型文件缺失 {p}（将回退规则代理）"))
    live = store.get_state("model:live_agreement") or {}
    if live.get("model") is not None and live.get("rule_proxy") is not None:
        add("模型线上一致率", "ok" if live["model"] >= live["rule_proxy"] - 0.05 else "warn",
            f"模型 {live['model']:.0%} vs 规则 {live['rule_proxy']:.0%}（n={live.get('n', 0)}）")

    # 配置自洽
    th = settings.thresholds
    cfg_ok = th.fault_floor < th.normal_floor < 0 and th.fault_persist_days >= 1 and 0 < settings.baseline.clear_day_ratio < 1
    add("阈值配置自洽", "ok" if cfg_ok else "fail", f"fault_floor={th.fault_floor} normal_floor={th.normal_floor} persist={th.fault_persist_days} noise_k={th.noise_k}")
    ov = store.query("SELECT param, value_json, source, updated_at FROM param_overrides")
    add("自调参覆盖层", "ok", "无覆盖（使用 config.yaml 口径）" if ov.empty else "；".join(f"{r.param}={r.value_json}({r.source})" for r in ov.itertuples()))
    gate = store.get_state("dispatch:gate") or {}
    add("派单门控", "ok", f"配置 {settings.dispatch.mode} / 当前 {gate.get('effective', 'draft')}（{gate.get('reason', '-')}）")

    # 定时任务是否还在跑：间隔 tick 心跳 + 每日巡检最后成功时间
    add("间隔调度心跳", *_heartbeat_check(settings, store))

    # 控制台代码是否比进程新（改完代码忘了重启是最常见的"页面没变"原因）
    add("控制台代码版本", *_web_code_check(settings))

    # launchd 任务是否都还在（被卸载/重装后最容易漏的就是这个）
    add("定时任务", *_launchd_check())

    # 公网快照：定时任务如果停了，公网看到的就是旧数据（真实数据模式下尤其误导）
    add("公网快照", *_demo_sync_check(settings))

    # 作业队列：失败/超期未跑的作业要能被看见，否则"排了但永远不跑"没人知道
    add("作业队列", *_jobs_check(store))

    # 采集 SLO：最近完成日的 15 分钟点数到位率（缺数时其它检查都是"看天吃饭"）
    add("采集完整率 SLO", *_slo_check(settings, store))

    # 数据一致性：重复在办案例会干扰分级/损失，孤立工单说明对账没做干净
    add("数据一致性", *_consistency_check(store))

    # 时区：ZoneInfo 解析 + 进程 TZ 是否与配置一致（不一致会让"今天"错开一天）
    add("时区", *_timezone_check(settings))

    # 凭证是否明文落库（能用但不安全：一次备份/一次误提交就泄漏账号密钥）
    add("平台凭证", *_credential_check(store))

    # 备份与日志（跑半年才发现的往往是这两件事）
    add("数据库备份", *_backup_check(settings))
    add("日志体积", *_logs_check(settings))

    # 落库
    now = _clock_now().isoformat()
    store.execute("DELETE FROM health_checks WHERE run_date=?", (run_date.isoformat(),))
    store.executemany("INSERT INTO health_checks (run_date, name, status, detail, created_at) VALUES (?,?,?,?,?)",
                      [(run_date.isoformat(), c["name"], c["status"], c["detail"], now) for c in checks])
    return checks


def _jobs_check(store: Store) -> tuple[str, str]:
    """作业队列健康：有失败作业或到点未跑超过 1 小时 → 提醒。"""
    from datetime import datetime as _dt, timedelta as _td
    counts = store.job_counts()
    failed = int(counts.get("failed", 0))
    pending = store.query("SELECT run_after FROM jobs WHERE status='pending'")
    now = _clock_now()
    overdue = 0
    for value in pending["run_after"] if not pending.empty else []:
        try:
            when = _dt.fromisoformat(str(value))
            if when.tzinfo is None and now.tzinfo is not None:
                when = when.replace(tzinfo=now.tzinfo)
            if when < now - _td(hours=1):
                overdue += 1
        except ValueError:
            overdue += 1
    if failed:
        return "warn", f"{failed} 个作业最终失败（pvdiag jobs list --status failed 查看）"
    if overdue:
        return "warn", f"{overdue} 个作业到点超过 1 小时未处理（pvdiag jobs run）"
    done = int(counts.get("done", 0))
    last = store.query("SELECT kind, status, updated_at FROM jobs ORDER BY job_id DESC LIMIT 1")
    tail = ""
    if not last.empty:
        r = last.iloc[0]
        tail = f"（最近：{r['kind']} {r['status']} @ {str(r['updated_at'])[5:16]}）"
    return "ok", f"待处理 {counts.get('pending', 0)} / 运行中 {counts.get('running', 0)} / 已完成 {done}{tail}"


def _slo_check(settings: Settings, store: Store) -> tuple[str, str]:
    """最近一个已完成日的采集到位率：received / expected。低于 95% 提醒、低于 80% 失败。"""
    if not settings.interval_monitoring:
        return "ok", "未启用 15 分钟间隔采集"
    rows = store.query(
        "SELECT q.station_id, q.day, q.string_id, q.received, q.expected "
        "FROM interval_quality_daily q JOIN interval_assessments a "
        "  ON a.station_id=q.station_id AND a.day=q.day "
        "WHERE substr(a.through,1,10) > q.day "
        "ORDER BY q.day DESC LIMIT 5000")
    if rows.empty:
        return "warn", "还没有已完成的采集日（先跑 interval_tick）"
    latest_day = max(rows["day"])
    day_rows = rows[rows["day"] == latest_day].copy()

    # 分母怎么定：有的逆变器/记录仪夜间不上报（全天只有白天 12 小时有记录），
    # 按 96 个槽算会把它误判成"掉了一半数据"。这里用**同一个 (站,日) 里最多的通道到位数**
    # 作为该站的"记录仪在线窗口"，通道相对这个窗口算到位率；整站离线由数据时延/心跳检查负责。
    day_rows["active"] = day_rows.groupby(["station_id", "day"])["received"].transform("max")
    day_rows = day_rows[day_rows["active"] > 0]
    if day_rows.empty:
        return "warn", f"{latest_day} 所有通道都没有上报（记录仪/采集链路问题）"
    day_rows["hit"] = day_rows["received"] / day_rows["active"]
    station_ratio = day_rows.groupby("station_id")["hit"].mean()
    ratio = float(day_rows["hit"].mean())
    worst = station_ratio.idxmin()
    worst_ratio = float(station_ratio.min())
    window = int(day_rows["active"].max())
    worst_txt = f"，最差 {worst} 仅 {worst_ratio:.0%}" if worst_ratio < ratio - 0.02 else ""
    status = "ok" if ratio >= 0.95 and worst_ratio >= 0.9 else ("warn" if ratio >= 0.8 and worst_ratio >= 0.6 else "fail")
    note = f"，在线窗口 {window} 个 15 分钟点" if window < 90 else ""
    return status, f"{latest_day} 采集到位 {ratio:.1%}（相对在线窗口）{worst_txt}{note}"


def _web_code_check(settings: Settings, process_start: str = "") -> tuple[str, str]:
    """控制台进程是否是旧代码：比较 pvdiag/web 下最新修改时间与 serve 进程启动时间。"""
    import subprocess
    import sys
    root = settings.data_dir.parent
    candidates = [p for p in (root / "pvdiag" / "web").glob("*.py")]
    if not candidates:
        return "ok", "未找到 web 源码目录，跳过"
    newest = max(p.stat().st_mtime for p in candidates)
    if not process_start:
        if sys.platform not in ("darwin", "linux"):
            return "ok", "非 macOS/Linux，跳过进程时间检查"
        try:
            pids = subprocess.run(["pgrep", "-f", "pvdiag serve"], capture_output=True, text=True, timeout=5).stdout.split()
            if not pids:
                return "ok", "控制台未在运行（pvdiag serve）"
            process_start = subprocess.run(["ps", "-o", "lstart=", "-p", pids[0]],
                                           capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            return "ok", "无法读取控制台进程（跳过）"
    try:
        from datetime import datetime as _dt
        started = _dt.strptime(process_start, "%a %b %d %H:%M:%S %Y").timestamp()
    except ValueError:
        return "ok", "进程启动时间格式未知（跳过）"
    if newest > started + 5:
        return "warn", "web 代码比控制台进程新：重启后页面才会更新（launchctl kickstart -k gui/$(id -u)/com.pvdiag.web）"
    return "ok", "控制台运行的是最新代码"


LAUNCHD_LABELS = ("com.pvdiag.web", "com.pvdiag.daily", "com.pvdiag.intervals", "com.pvdiag.demo")


def _launchd_check(labels: tuple = LAUNCHD_LABELS, runner=None) -> tuple[str, str]:
    """四个 launchd 任务是否都已加载（卸载/重装后最常见的"静默停摆"来源）。"""
    import subprocess
    import sys
    if runner is None:
        if sys.platform != "darwin":
            return "ok", "非 macOS，跳过 launchd 检查"
        runner = lambda label: subprocess.run(["launchctl", "print", f"gui/{__import__('os').getuid()}/{label}"],
                                              capture_output=True, text=True, timeout=10).returncode == 0
    missing = [x for x in labels if not runner(x)]
    if missing:
        return "warn", "未加载：" + "、".join(missing) + "（launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<label>.plist）"
    return "ok", f"{len(labels)} 个任务均已加载"


def _demo_sync_check(settings: Settings) -> tuple[str, str]:
    """公网静态快照的新鲜度：以"最后一次成功推送"为准（demo.last_ok），没有才退回日志时间。"""
    import json as _json
    from datetime import datetime as _dt
    logs = settings.data_dir / "logs"
    mark = logs / "demo.last_ok"
    err = logs / "demo.last_error"
    if err.exists() and (not mark.exists() or err.stat().st_mtime >= mark.stat().st_mtime):
        try:
            info = _json.loads(err.read_text(encoding="utf-8"))
            return "warn", f"最近一次同步失败（{info.get('at', '?')}，退出码 {info.get('code', '?')}）；查看 data/logs/demo.log"
        except (ValueError, TypeError):
            return "warn", "最近一次同步失败（错误标记无法解析）"
    if mark.exists():
        try:
            info = _json.loads(mark.read_text(encoding="utf-8"))
            raw_at = str(info.get("at"))
            if len(raw_at) >= 5 and raw_at[-5] in "+-" and raw_at[-3] != ":":   # +0800 → +08:00
                raw_at = raw_at[:-2] + ":" + raw_at[-2:]
            at = _dt.fromisoformat(raw_at)
            now = _clock_now()
            # 两边时区形态可能不同（标记是带偏移的 ISO，_clock_now 可能是朴素时间）→ 用同一种形态比较
            if at.tzinfo is not None and now.tzinfo is None:
                at = at.replace(tzinfo=None)
            elif at.tzinfo is None and now.tzinfo is not None:
                at = at.replace(tzinfo=now.tzinfo)
            minutes = (now - at).total_seconds() / 60
            text = (f"最近成功推送 {minutes:.0f} 分钟前（commit {info.get('commit', '?')}，"
                    f"{info.get('pages', '?')} 页；每 30 分钟一次）")
            if minutes > 180:
                return "warn", text + "：同步任务可能停了或推送失败"
            return "ok", text
        except (ValueError, TypeError):
            pass
    log = logs / "demo.log"
    if not log.exists():
        return "warn", "还没有公网快照同步记录（launchctl list | grep pvdiag.demo）"
    age = _clock_now() - _dt.fromtimestamp(log.stat().st_mtime, tz=_clock_now().tzinfo)
    minutes = age.total_seconds() / 60
    text = f"最近同步尝试 {minutes:.0f} 分钟前（成功记录缺失）"
    if minutes > 180:
        return "warn", text + "：同步任务可能停了"
    return "warn", text


def _consistency_check(store: Store) -> tuple[str, str]:
    dup_cases = int(store.scalar(
        "SELECT COUNT(*) FROM (SELECT station_id,string_id FROM suspects "
        "WHERE scope='string' AND status IN ('open','reviewing') AND string_id IS NOT NULL AND string_id<>'' "
        "GROUP BY station_id,string_id HAVING COUNT(*)>1)") or 0)
    orphan = int(store.scalar(
        "SELECT COUNT(*) FROM workorders w WHERE COALESCE(w.suspect_ids_json,'') NOT IN ('','[]') "
        "AND NOT EXISTS (SELECT 1 FROM suspects s WHERE instr(w.suspect_ids_json, s.suspect_id)>0)") or 0)
    dup_alerts = int(store.scalar(
        "SELECT COUNT(*) FROM (SELECT 1 FROM alerts WHERE resolved=0 GROUP BY source,message HAVING COUNT(*)>1)") or 0)
    if dup_cases:
        return "fail", f"{dup_cases} 个组串存在多条在办案例（分级/损失会重复计算）"
    if orphan:
        return "warn", f"{orphan} 张工单引用的案例已不存在"
    if dup_alerts:
        return "warn", f"{dup_alerts} 组重复未处理告警（pvdiag maintain 可合并）"
    return "ok", "无重复在办案例 / 无孤立工单 / 无重复告警"


def _heartbeat_check(settings: Settings, store: Store) -> tuple[str, str]:
    """机器休眠/任务被卸载时，tick 会静默停摆——用心跳时延判断，而不是等用户发现数据没更新。"""
    if not settings.interval_monitoring:
        return "ok", "未启用 15 分钟间隔诊断"
    state = store.get_state("interval:watchdog") or {}
    stamp = state.get("heartbeat")
    if not stamp:
        return "warn", "还没有心跳（interval_tick 未跑过）"
    try:
        from datetime import datetime as _dt
        from .clock import now as _now
        age_min = (_now() - _dt.fromisoformat(str(stamp)).replace(tzinfo=None)).total_seconds() / 60.0
    except (TypeError, ValueError):
        return "warn", f"心跳时间格式异常：{stamp}"
    status = "ok" if age_min <= 20 else ("warn" if age_min <= 180 else "fail")
    hint = "" if status == "ok" else "：机器可能休眠或 launchd 任务被卸载（launchctl list | grep pvdiag）"
    return status, f"最近心跳 {age_min:.0f} 分钟前（槽 {state.get('slot') or '—'}）{hint}"


def _timezone_check(settings: Settings) -> tuple[str, str]:
    import time
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(settings.timezone)
    except Exception as exc:                      # noqa: BLE001 - 缺 tzdata 时会抛 ZoneInfoNotFoundError
        return "fail", f"配置时区 {settings.timezone} 无法解析（{exc}）：容器/Windows 请安装 tzdata"
    process_tz = os.environ.get("TZ")
    # 别比时区缩写（"CST" 既可能是中国标准时间也可能是美国中部时间）：直接比同一时刻的本地时间差
    try:
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo
        skew = (_dt.now() - _dt.now(ZoneInfo(settings.timezone)).replace(tzinfo=None)).total_seconds()
    except Exception:                             # pragma: no cover - 上一段已处理解析失败
        return "warn", f"无法比较进程时区与 {settings.timezone}"
    if abs(skew) > 60:
        return "warn", (f"进程时区与配置 {settings.timezone} 相差 {skew/3600:+.0f} 小时"
                        f"（TZ={process_tz or '未设置'}）：日报与间隔诊断的日期会错开")
    return "ok", f"{settings.timezone}（进程 TZ={process_tz or '未设置'}，与配置一致）"


def _credential_check(store) -> tuple[str, str]:
    secret_keys = {"secret_key", "appkey", "password", "pwd", "token", "system_code", "key_secret", "access_key"}
    leaked = []
    for row in store.query("SELECT station_id, extra_json FROM stations").itertuples(index=False):
        try:
            cfg = (json.loads(row.extra_json or "{}") or {}).get("platform_config", {}) or {}
        except (TypeError, ValueError):
            continue
        for key, value in cfg.items():
            if key in secret_keys and value:
                leaked.append(f"{row.station_id}.{key}")
    if not leaked:
        return "ok", "平台凭证未以明文存在库里"
    return "warn", ("明文凭证：" + "、".join(leaked[:6])
                    + "；建议改用 *_env 指向环境变量后重新 platform register（如 secret_key_env=PVDIAG_SG_SECRET）")


def _backup_check(settings: Settings) -> tuple[str, str]:
    from .backup import latest_backup
    path = latest_backup(settings)
    if path is None:
        return "warn", "还没有数据库备份：建议每天跑 `pvdiag backup`（VACUUM INTO，冷拷贝会漏 WAL）"
    age = (_clock_now() - datetime.fromtimestamp(path.stat().st_mtime)).days
    status = "ok" if age <= 2 else ("warn" if age <= 7 else "fail")
    return status, f"最近备份 {path.name}（{age} 天前，{path.stat().st_size / 1e6:.1f} MB）"


def _logs_check(settings: Settings) -> tuple[str, str]:
    logs = Path(settings.data_dir) / "logs"
    if not logs.exists():
        return "ok", "无日志目录"
    size = sum(f.stat().st_size for f in logs.rglob("*") if f.is_file())
    mb = size / 1e6
    return ("ok" if mb < 512 else "warn" if mb < 2048 else "fail"), f"{mb:.0f} MB（无自动轮转，建议配 newsyslog 或定期清理）"


def summarize(checks: List[Dict]) -> Dict:
    return {"ok": sum(c["status"] == "ok" for c in checks), "warn": sum(c["status"] == "warn" for c in checks),
            "fail": sum(c["status"] == "fail" for c in checks), "failed": [c for c in checks if c["status"] == "fail"]}


def vacuum(store: Store) -> str:
    with store.tx() as conn:                  # 借事务拿连接锁，避免与 web 查询互踩
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    store.execute("VACUUM")
    return "已执行 wal_checkpoint(TRUNCATE) + VACUUM"
