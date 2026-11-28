"""日报 Excel 导出：概览/嫌疑/工单/损失四张表，管理层直接发文件。"""
import io

from openpyxl import load_workbook

from pvdiag.report_xlsx import build_report_xlsx


def _report():
    return {"date": "2026-11-27",
            "agents": {"monitor": {"status": "ok"}, "ingest": {"status": "fail"}},
            "suspects": [{"grade": "B", "string_id": "S1-INV01-pv3", "dev_today": -0.062, "persist_days": 4,
                          "rule_cause": "遮挡/积灰", "ai_cause": "积灰", "confidence": 0.82, "status": "reviewing"}],
            "workorders": [{"wo_id": "WO-1", "station_id": "S1", "roof_area": "A区", "cause": "积灰",
                            "priority": 12.5, "loss_kwh_per_day": 2.1, "loss_yuan_total": 180.0, "status": "draft"}],
            "loss": {"totals": {"lost_kwh": 4321.5, "lost_yuan": 2889.2},
                     "by_station": {"S1": {"lost_kwh": 100.0, "lost_yuan": 60.0}}},
            "board": {"ops_week": {"reviews": 40, "rejects": 14, "reject_rate": 0.35, "switch_changes": 2}}}


def test_xlsx_has_four_sheets_and_values():
    data = build_report_xlsx(_report(), date="2026-11-27")
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["概览", "嫌疑清单", "工单", "损失台账"]
    overview = {row[0].value: row[1].value for row in wb["概览"].iter_rows(min_row=2)}
    assert overview["嫌疑总数"] == 1 and overview["未修复损失（元）"] == 2889.2
    assert overview["失败智能体"] == "ingest"
    assert "近 7 天复核" in overview
    row = [c.value for c in wb["嫌疑清单"][2]]
    assert row[1] == "S1-INV01-pv3" and abs(row[2] + 6.2) < 1e-6
    assert [c.value for c in wb["工单"][2]][0] == "WO-1"


def test_xlsx_tolerates_missing_sections():
    data = build_report_xlsx({"date": "2026-11-27"}, date="2026-11-27")
    wb = load_workbook(io.BytesIO(data))
    assert wb["嫌疑清单"].max_row == 1          # 只有表头
