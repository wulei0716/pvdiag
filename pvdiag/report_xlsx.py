"""把日报导出成 Excel（管理层/周会直接发文件，比截图 Markdown 更实用）。"""
from __future__ import annotations

import io
from typing import Dict

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="E8EEF6")
HEADER_FONT = Font(bold=True, size=10)
BODY_FONT = Font(size=10)


def _sheet(wb: Workbook, title: str, headers: list, rows: list, widths: list | None = None):
    ws = wb.create_sheet(title[:31])
    ws.append(headers)
    for cell in ws[1]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        ws.append(row)
    for i, width in enumerate(widths or [14] * len(headers), start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    return ws


def build_report_xlsx(report: Dict, *, date: str = "") -> bytes:
    """report 是 report.json 的内容；缺字段时生成空表而不是报错。"""
    wb = Workbook()
    wb.remove(wb.active)

    agents = report.get("agents") or {}
    loss = report.get("loss") or {}
    totals = loss.get("totals") or {}
    kpi_rows = [
        ("日期", date or report.get("date") or ""),
        ("嫌疑总数", len(report.get("suspects") or [])),
        ("未修复损失（kWh）", round(float(totals.get("lost_kwh") or 0), 1)),
        ("未修复损失（元）", round(float(totals.get("lost_yuan") or 0), 1)),
        ("工单（草稿/全部）", len(report.get("workorders") or [])),
        ("失败智能体", "、".join(k for k, v in agents.items() if v.get("status") == "fail") or "无"),
    ]
    ops = (report.get("board") or {}).get("ops_week") or {}
    if ops:
        kpi_rows += [("近 7 天复核", ops.get("reviews", 0)),
                     ("近 7 天驳回率", f"{(ops.get('reject_rate') or 0):.0%}"),
                     ("近 7 天静默开关变更", ops.get("switch_changes", 0))]
    _sheet(wb, "概览", ["指标", "值"], kpi_rows, [22, 40])

    suspects = report.get("suspects") or []
    _sheet(wb, "嫌疑清单",
           ["分级", "对象", "偏差%", "持续天数", "规则原因", "AI原因", "置信度", "状态"],
           [[s.get("grade"), s.get("string_id") or s.get("inverter_id"),
             round(float(s["dev_today"]) * 100, 2) if s.get("dev_today") is not None else None,
             s.get("persist_days"), s.get("rule_cause"), s.get("ai_cause"),
             round(float(s["confidence"]), 3) if s.get("confidence") is not None else None,
             s.get("status")] for s in suspects],
           [6, 26, 9, 9, 16, 16, 9, 10])

    workorders = report.get("workorders") or []
    _sheet(wb, "工单",
           ["工单", "电站", "区域", "原因", "优先级", "日损失kWh", "累计损失元", "状态"],
           [[w.get("wo_id"), w.get("station_id"), w.get("roof_area"), w.get("cause"),
             w.get("priority"), w.get("loss_kwh_per_day"), w.get("loss_yuan_total"), w.get("status")]
            for w in workorders],
           [22, 16, 14, 18, 9, 12, 13, 10])

    by_station = loss.get("by_station") or {}
    _sheet(wb, "损失台账", ["电站", "损失kWh", "损失元"],
           [[sid, round(float(v.get("lost_kwh") or 0), 1), round(float(v.get("lost_yuan") or 0), 1)]
            for sid, v in by_station.items()], [22, 12, 12])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
