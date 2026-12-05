"""P5 结果读取、结果视图、Excel/PDF 导出与打包入口测试。"""

import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from openpyxl import Workbook, load_workbook  # noqa: E402
from PySide6.QtCore import QDate  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from app.services import report_export, result_service, run_history  # noqa: E402
from app.ui import workers  # noqa: E402

HEADERS = (
    "时间/time", "时长小时/hours", "冷负荷千瓦/load_kw",
    "干球温度摄氏度/dry_bulb_c", "湿球温度摄氏度/wet_bulb_c",
    "运行主机/chillers", "启动主机/started_chillers", "运行阶段/cycle_phase", "占空比/duty",
    "冷冻水供水温度摄氏度/chw_supply_c", "冷冻水进主机混合回水温度摄氏度/chw_return_c",
    "冷却水供水温度摄氏度/cw_supply_c", "冷却水回水温度摄氏度/cw_return_c",
    "主机功率千瓦/chiller_kw", "冷冻水泵功率千瓦/chw_pump_kw",
    "冷却水泵功率千瓦/cw_pump_kw", "冷却塔风机功率千瓦/tower_fan_kw",
    "时段电耗千瓦时/interval_energy_kwh", "其他电耗千瓦时/startup_energy_kwh",
    "主机组合COP/group_cop", "调度原因/decision_reason",
    "冷水机组工况/chiller_settings",
)
M1_ROWS = (
    ("2026-07-24T00:00:00", "0.00", "0.00", "", "0.00", "0.00", "0.00", "0.00", "0.00"),
    ("2026-07-24T01:00:00", "500.00", "24.50", "CH-01", "40.00", "20.00", "20.00", "20.00", "100.00"),
    ("2026-07-25T00:00:00", "600.00", "25.00", "CH-01,CH-02", "50.00", "25.00", "25.00", "20.00", "120.00"),
)
M2_ROWS = (
    ("2026-07-24T00:00:00", "0.00", "0.00", "", "0.00", "0.00", "0.00", "0.00", "0.00"),
    ("2026-07-24T01:00:00", "500.00", "24.50", "CH-01", "38.00", "18.00", "18.00", "18.00", "92.00"),
    ("2026-07-25T00:00:00", "600.00", "25.00", "CH-01", "45.00", "22.00", "22.00", "19.00", "108.00"),
)


def _write_schedule(root, mode, rows):
    folder = root / "output" / mode
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"dispatch_schedule_V9.8_{mode}.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS)
        for time, load, wet, chillers, chiller, chwp, cwp, tower, energy in rows:
            writer.writerow([
                time, "1.00", load, "35.00", wet, chillers, "", "off", "0.00",
                "7.50", "12.50", "30.00", "35.00",
                chiller, chwp, cwp, tower, energy, "0.00", "5.00",
                "strategy_selection", json.dumps({"CH-01": {"status": "on"}}),
            ])
    return path


def _record(mode, name, total, scop, saving=0.0, status="complete"):
    return {
        "mode": mode, "mode_name": name, "status": status,
        "valid_intervals": 3, "excluded_intervals": 0,
        "served_cooling_kwh": 1100.0,
        "chiller_energy_kwh": total * 0.6, "chw_pump_energy_kwh": total * 0.15,
        "cw_pump_energy_kwh": total * 0.15, "tower_fan_energy_kwh": total * 0.1,
        "startup_energy_kwh": 0.0, "total_energy_kwh": total, "scop": scop,
        "aligned_intervals": 3, "aligned_energy_kwh": total,
        "aligned_baseline_energy_kwh": 220.0, "saving_vs_baseline_pct": saving,
        "warning_count": 0, "capacity_alert_count": 0,
        "calculation_time_s": 1.5, "input_issues": "", "first_warning": "",
    }


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "测试工程"
    root.mkdir()
    (root / "project.json").write_text(
        json.dumps({"project": {"name": "测试工程"}}, ensure_ascii=False), encoding="utf-8")
    _write_schedule(root, "M1", M1_ROWS)
    _write_schedule(root, "M2", M2_ROWS)
    report = {
        "version": "V9.8", "comparison_baseline": "M0", "status": "complete",
        "comparison": [
            _record("M1", "变频自动", 220.0, 5.0),
            _record("M2", "温差寻优", 200.0, 5.5, saving=9.09),
        ],
        "aligned_times": [],
    }
    (root / "output" / "mode_comparison.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8")
    m3 = root / "output" / "M3"
    m3.mkdir()
    (m3 / "dispatch_result.json").write_text(json.dumps({
        "mode": "M3", "mode_name": "固定温差", "status": "complete",
        "valid_intervals": 2, "excluded_intervals": 1,
        "served_cooling_kwh": 800.0, "total_energy_kwh": 300.0, "scop": 4.2,
        "startup_energy_kwh": 5.0, "calculation_time_s": 0.8,
        "energy_by_equipment_kind": {"chiller": 200.0, "chw_pump": 40.0,
                                     "cw_pump": 35.0, "tower_fan": 20.0},
        "warnings": [{"message": "超负荷"}], "alerts": [{}, {}],
    }, ensure_ascii=False), encoding="utf-8")
    return root


_DIALOGS = []


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    yield application
    # 保持在测试期间存活，最后在 QApplication 仍有效时统一销毁，避免 Qt 退出期崩溃。
    for dialog in _DIALOGS:
        dialog.close()
        dialog.deleteLater()
    _DIALOGS.clear()
    application.processEvents()


def test_result_service_reads_kpi_and_aligns_csv(project):
    bundle = result_service.load_bundle(project)
    assert bundle.modes == ["M1", "M2"]
    assert bundle.baseline == "M0"
    m1 = bundle.result("M1")
    assert m1.kpi["total_energy_kwh"] == 220.0
    assert m1.kpi["served_cooling_kwh"] == 1100.0
    assert m1.kpi["scop"] == 5.0
    assert len(m1.schedule) == 3
    assert result_service.csv_sum_energy(m1.schedule) == pytest.approx(220.0)
    assert result_service.csv_sum_cooling(m1.schedule) == pytest.approx(1100.0)


def test_scop_saving_is_recomputed_for_view_and_excel_report(project, tmp_path):
    report_path = project / "output" / "mode_comparison.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["comparison"].insert(0, _record("M0", "人工开机", 250.0, 4.0, saving=88.0))
    report_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    _write_schedule(project, "M0", M1_ROWS)

    bundle = result_service.load_bundle(project)
    assert bundle.result("M0").kpi["saving_vs_baseline_pct"] == 0.0
    assert bundle.result("M1").kpi["saving_vs_baseline_pct"] == pytest.approx(25.0)
    assert bundle.result("M2").kpi["saving_vs_baseline_pct"] == pytest.approx(37.5)

    target = report_export.export_excel(project, tmp_path / "SCOP节能率.xlsx")
    workbook = load_workbook(target, data_only=True)
    sheet = workbook["KPI"]
    headers = [cell.value for cell in sheet[1]]
    mode_column = headers.index("模式代码/mode") + 1
    saving_column = headers.index("相对M0节能率（%）/saving_vs_baseline_pct") + 1
    savings = {sheet.cell(row=row, column=mode_column).value:
               sheet.cell(row=row, column=saving_column).value
               for row in range(2, sheet.max_row + 1)}
    assert savings == {"M0": 0.0, "M1": 25.0, "M2": 37.5}


def test_result_series_and_detail_columns(project):
    result = result_service.load_bundle(project).result("M1")
    series = result.series()
    assert series["load_kw"] == [0.0, 500.0, 600.0]
    assert series["chiller_kw"] == [0.0, 40.0, 50.0]
    assert series["interval_energy_kwh"] == [0.0, 100.0, 120.0]
    assert result.times()[1] == datetime(2026, 7, 24, 1, 0, 0)
    for key, _label in result_service.DETAIL_COLUMNS:
        assert key in result.schedule.keys


def test_result_from_dispatch_result_fallback(project):
    result = result_service.load_bundle(project).result_from_summary("M3")
    assert result.kpi["total_energy_kwh"] == 300.0
    assert result.kpi["chiller_energy_kwh"] == 200.0
    assert result.kpi["warning_count"] == 1
    assert result.kpi["capacity_alert_count"] == 2


def test_missing_results_raise(tmp_path):
    with pytest.raises(result_service.ResultError):
        result_service.load_bundle(tmp_path)
    assert result_service.has_results(tmp_path) is False


def test_export_excel_contains_required_fields(project, tmp_path):
    target = tmp_path / "报告.xlsx"
    report_export.export_excel(project, target)
    workbook = load_workbook(target)
    assert {"封面", "KPI", "明细_M1", "明细_M2"} <= set(workbook.sheetnames)
    cover = workbook["封面"]
    assert cover["A1"].value == "字段/field"
    kpi = workbook["KPI"]
    headers = [cell.value for cell in kpi[1]]
    assert "总电耗（kWh）/total_energy_kwh" in headers
    assert "SCOP/scop" in headers
    mode_column = headers.index("模式代码/mode") + 1
    name_column = headers.index("控制模式/mode_name") + 1
    total_column = headers.index("总电耗（kWh）/total_energy_kwh") + 1
    values = {kpi.cell(row=row, column=mode_column).value:
              kpi.cell(row=row, column=total_column).value for row in (2, 3)}
    assert values == {"M1": 220.0, "M2": 200.0}
    assert {kpi.cell(row=row, column=name_column).value for row in (2, 3)} == \
        {"变频自动", "基础群控"}
    detail = workbook["明细_M1"]
    assert len(list(detail.iter_rows())) == 4
    assert detail["A1"].value == "时间/time"
    assert {cell.value for cell in detail[1]} >= {
        "冷冻水供水温度（℃）/chw_supply_c", "冷冻水回水温度（℃）/chw_return_c",
        "冷却水供水温度（℃）/cw_supply_c", "冷却水回水温度（℃）/cw_return_c",
    }


def test_new_temperature_labels_are_reverted_on_read_and_export(project, tmp_path):
    renamed_headers = (
        "蒸发器出水温度摄氏度/chw_supply_c", "蒸发器进水温度摄氏度/chw_return_c",
        "冷凝器进水温度摄氏度/cw_supply_c", "冷凝器出水温度摄氏度/cw_return_c",
    )
    schedule_path = tmp_path / "历史调度.csv"
    with schedule_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(renamed_headers)
        writer.writerow((7, 12, 30, 35))
    schedule = result_service.read_schedule(schedule_path)
    assert schedule.labels == [
        ("冷冻水供水温度摄氏度", "chw_supply_c"), ("冷冻水进主机混合回水温度摄氏度", "chw_return_c"),
        ("冷却水供水温度摄氏度", "cw_supply_c"), ("冷却水回水温度摄氏度", "cw_return_c"),
    ]
    assert schedule.series()["cw_return_c"] == [35.0]

    from engine.io.config import system_values

    audit_path = project / report_export.AUDIT_WORKBOOK_DIR / report_export.AUDIT_WORKBOOK_NAME
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit = Workbook()
    sheet = audit.active
    sheet.title = "系统与运行参数"
    sheet["B5"], sheet["C5"] = "项目名称", "冷冻水供水测试"
    for row, (label, value) in enumerate((
        ("蒸发器出水温度下限", 7), ("蒸发器出水温度上限", 10),
        ("冷凝器进水温度下限", 20), ("冷凝器进水温度上限", 38),
    ), start=11):
        sheet.cell(row=row, column=2, value=label)
        sheet.cell(row=row, column=3, value=value)
    audit.save(audit_path)
    _, values = system_values(sheet)
    assert [values[i] for i in range(10, 14)] == [7, 10, 20, 38]

    target = report_export.export_excel(project, tmp_path / "新版报告.xlsx")
    with_audit = load_workbook(target)
    try:
        exported = with_audit["系统与运行参数"]
        assert exported["C5"].value == "冷冻水供水测试"
        assert [exported[f"B{row}"].value for row in range(11, 15)] == [
            "冷冻水供水温度下限", "冷冻水供水温度上限", "冷却水进主机温度下限", "冷却水进主机温度上限",
        ]
        assert [exported[f"C{row}"].value for row in range(11, 15)] == [7, 10, 20, 38]
    finally:
        with_audit.close()


def test_dispatch_csv_uses_current_bilingual_temperature_headers(tmp_path):
    from engine.io.dispatch_report import write_schedule_csv

    target = tmp_path / "调度.csv"
    write_schedule_csv(target, [], {"equipment": {}, "by_row": {28: .25}})
    with target.open(encoding="utf-8-sig", newline="") as stream:
        assert set(next(csv.reader(stream))) >= {
            "冷冻水供水温度摄氏度/chw_supply_c", "冷冻水进主机混合回水温度摄氏度/chw_return_c",
            "冷却水供水温度摄氏度/cw_supply_c", "冷却水回水温度摄氏度/cw_return_c",
        }


def test_detail_device_ids_merges_rows():
    """设备 ID 跨行取并集：泵/塔停机时段工况为空，不能只看单行。"""
    rows = (
        {"chiller_settings": '{"CH-02": {"status": "off"}}',
         "chw_pump_settings": '{"CHWP-02": {"frequency_hz": 40.0}}'},
        {"chiller_settings": '{"CH-01": {"status": "on"}, "CH-02": {"status": "on"}}',
         "cw_pump_settings": '{"CWP-01": {}}'},
    )
    assert result_service.detail_device_ids(rows) == (
        ("CH-01", "CH-02"), ("CHWP-02",), ("CWP-01",), ())


def test_excel_details_keep_all_equipment_even_when_never_dispatched(project, tmp_path):
    (project / "project.json").write_text(json.dumps({
        "project": {"name": "测试工程"},
        "devices": [
            {"id": "CH-02", "kind": "chiller", "standby": True},
            {"id": "CHWP-02", "kind": "chw_pump"},
            {"id": "CWP-02", "kind": "cw_pump"},
            {"id": "CT-02", "kind": "tower"},
            {"id": "LOAD-01", "kind": "terminal"},
        ],
    }), encoding="utf-8")
    output = project / "output"
    (output / "M1" / "dispatch_result.json").write_text(json.dumps({
        "equipment_models": {"CT-03": {"kind": "冷却塔", "standby": True}},
    }), encoding="utf-8")
    (output / "M0").mkdir()
    (output / "M0" / "dispatch_result.json").write_text(json.dumps({
        "equipment_models": {"CT-88": {"kind": "冷却塔"}},
    }), encoding="utf-8")  # 上一次运行的基线文件
    comparison_path = output / "mode_comparison.json"
    comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
    comparison["comparison"].append(_record("M3", "组合优化", 0.0, 0.0))
    comparison_path.write_text(json.dumps(comparison), encoding="utf-8")

    target = report_export.export_excel(project, tmp_path / "报告.xlsx")
    workbook = load_workbook(target)
    try:
        expected = [header for _, header in result_service.report_detail_columns(
            ("CH-01", "CH-02"), ("CHWP-02",), ("CWP-02",), ("CT-02", "CT-03"))]
        for mode in ("M1", "M2", "M3"):
            detail = workbook[f"明细_{mode}"]
            assert [cell.value for cell in detail[1]] == expected
            for index, header in enumerate(expected, start=1):
                if header.startswith(("CH-02", "CHWP-02", "CWP-02", "CT-02", "CT-03")):
                    assert all(row[0] is None for row in detail.iter_rows(
                        min_row=2, min_col=index, max_col=index, values_only=True))
        assert workbook["明细_M3"]["A2"].value == "无明细文件"
    finally:
        workbook.close()


def test_detail_columns_follow_device_config(tmp_path):
    """明细表设备级列按调度数据的实际设备清单生成：4 台主机时出现 CH-04 专属列。"""
    root = tmp_path / "四主机工程"
    root.mkdir()
    (root / "project.json").write_text(
        json.dumps({"project": {"name": "四主机工程"}}, ensure_ascii=False), encoding="utf-8")
    folder = root / "output" / "M1"
    folder.mkdir(parents=True)
    settings_rows = (
        ("2026-07-24T00:00:00", "0.00", "", {"CH-01": {"status": "off"}}),
        ("2026-07-24T01:00:00", "500.00", "24.50", {
            "CH-01": {"status": "on", "plr": 0.5, "power_kw": 100.0},
            "CH-02": {"status": "on", "plr": 0.4, "power_kw": 80.0},
            "CH-03": {"status": "off"},
        }),
        ("2026-07-24T02:00:00", "600.00", "25.00", {
            "CH-01": {"status": "on", "plr": 0.4, "power_kw": 90.0},
            "CH-02": {"status": "on", "plr": 0.5, "power_kw": 100.0},
            "CH-03": {"status": "on", "plr": 0.3, "power_kw": 60.0},
            "CH-04": {"status": "on", "plr": 0.6, "power_kw": 120.0},
        }),
    )
    path = folder / "dispatch_schedule_V9.8_M1.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS)
        for time, load, wet, settings in settings_rows:
            writer.writerow([
                time, "1.00", load, "35.00", wet, "CH-01", "", "off", "0.00",
                "7.50", "12.50", "30.00", "35.00",
                "100.00", "20.00", "15.00", "10.00", "150.00", "0.00", "5.00",
                "strategy_selection", json.dumps(settings, ensure_ascii=False),
            ])
    (root / "output" / "mode_comparison.json").write_text(json.dumps({
        "version": "V9.8", "comparison_baseline": "M0", "status": "complete",
        "comparison": [_record("M1", "变频自动", 300.0, 5.0)],
    }, ensure_ascii=False), encoding="utf-8")

    target = tmp_path / "报告.xlsx"
    report_export.export_excel(root, target)
    detail = load_workbook(target)["明细_M1"]
    headers = [cell.value for cell in detail[1]]
    assert detail["A1"].value == "时间/time"
    for identifier in ("CH-01", "CH-02", "CH-03", "CH-04"):
        assert f"{identifier}主机PLR（%）" in headers
        assert f"{identifier}主机功率（kW）/chiller_kw" in headers
    plr_column = headers.index("CH-04主机PLR（%）") + 1
    power_column = headers.index("CH-04主机功率（kW）/chiller_kw") + 1
    assert detail.cell(row=2, column=plr_column).value is None    # 00:00 全停
    assert detail.cell(row=3, column=plr_column).value is None    # 01:00 CH-04 未运行
    assert detail.cell(row=4, column=plr_column).value == pytest.approx(60.0)
    assert detail.cell(row=4, column=power_column).value == pytest.approx(120.0)
    # 调度数据无泵/塔工况时不生成设备级泵塔列
    assert not [header for header in headers if "冷冻泵频率" in header]
    # 序号键兼容：方案展示页按 ID 排序取前三台（ch1~ch3），CH-04 无序号键
    rows = result_service.load_bundle(root).result("M1").schedule.rows
    cells = result_service.detail_cells(rows[2])
    assert cells["ch1_plr"] == pytest.approx(cells["CH-01_plr"])
    assert cells["ch3_power_kw"] == pytest.approx(cells["CH-03_power_kw"])
    assert "ch4_plr" not in cells and "CH-04_plr" in cells


def test_export_excel_repeatable(project, tmp_path):
    first = report_export.export_excel(project, tmp_path / "一.xlsx")
    second = report_export.export_excel(project, tmp_path / "二.xlsx")
    left, right = load_workbook(first), load_workbook(second)
    for name in left.sheetnames:
        rows_left = [[cell.value for cell in row] for row in left[name].iter_rows()]
        rows_right = [[cell.value for cell in row] for row in right[name].iter_rows()]
        assert rows_left == rows_right


def test_export_pdf_chinese_report(project, tmp_path):
    target = tmp_path / "报告.pdf"
    report_export.export_pdf(project, target)
    data = target.read_bytes()
    assert data.startswith(b"%PDF")
    assert len(data) > 20000
    from reportlab.pdfbase import pdfmetrics
    assert report_export._register_cn_font() in pdfmetrics.getRegisteredFontNames()

    repeat = report_export.export_pdf(project, tmp_path / "报告2.pdf")
    assert repeat.read_bytes() == data


def test_result_view_embedded_hides_close(app, project):
    from app.ui.result_dialog import ResultView

    view = ResultView(project, embedded=True)
    _DIALOGS.append(view)
    try:
        assert view.tabs.count() == 6
        assert "关闭" not in [button.text() for button in view.findChildren(QPushButton)]
    finally:
        view.close()


@pytest.mark.parametrize("embedded", [True, False])
def test_pdf_report_button_exports_pdf(app, project, tmp_path, monkeypatch, embedded):
    from app.ui import result_dialog

    target = tmp_path / "运行分析报告.pdf"

    def select_file(_parent, _title, default, file_filter):
        assert Path(default).suffix == ".pdf"
        assert file_filter == "PDF 文档 (*.pdf)"
        return str(target), file_filter

    monkeypatch.setattr(result_dialog.QFileDialog, "getSaveFileName", select_file)
    monkeypatch.setattr(result_dialog.QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(result_dialog.QMessageBox, "critical",
                        lambda *args: pytest.fail(str(args[-1])))
    view = result_dialog.ResultView(project, embedded=embedded)
    _DIALOGS.append(view)
    try:
        buttons = {button.text(): button for button in view.findChildren(QPushButton)}
        assert "导出Excel运行分析详表" in buttons
        buttons["导出PDF运行分析报告"].click()
        assert target.read_bytes().startswith(b"%PDF")
    finally:
        view.close()


def test_mode_labels_use_new_names():
    from app.domain.modes import mode_label

    assert [mode_label(mode) for mode in ("M0", "M1", "M2", "M3", "M4")] == \
        ["人工开机", "变频自动", "基础群控", "组合优化", "全局寻优"]


def test_result_dialog_kpi_filter_and_mode_switch(app, project):
    from app.ui.result_dialog import ResultDialog

    dialog = ResultDialog(project)
    _DIALOGS.append(dialog)
    try:
        assert dialog.tabs.count() == 6
        assert dialog.kpi_labels["total"].text() == "220.00"
        assert dialog.kpi_labels["cooling"].text() == "1100.00"
        assert dialog.kpi_labels["saving"].text() == "—"
        assert dialog.detail_proxy.rowCount() == 3
        assert dialog.comparison_table.rowCount() == 2
        assert [dialog.mode_combo.itemText(index) for index in range(dialog.mode_combo.count())] == \
            ["人工开机", "变频自动", "基础群控", "组合优化", "全局寻优"]
        enabled = {dialog.mode_combo.itemData(index):
                   dialog.mode_combo.model().item(index).isEnabled()
                   for index in range(dialog.mode_combo.count())}
        assert enabled == {"M0": False, "M1": True, "M2": True, "M3": False, "M4": False}
        # 明细 CSV 含干球温度列时，负荷图绘制“冷负荷 + 干球 + 湿球”三条曲线
        assert len(dialog.load_chart.chart().series()) == 3
        assert dialog.tabs.tabText(1) == "全年 SCOP"
        assert len(dialog.scop_chart.chart().series()) == 1
        # 首个无负荷/无电耗时段为空值，绘图跳过该点；后续有效点仍由同一折线连接。
        assert dialog.scop_chart.chart().series()[0].count() == 2

        dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData("M2"))
        assert dialog.kpi_labels["total"].text() == "200.00"
        assert dialog.kpi_labels["cooling"].text() == "1100.00"
        assert dialog.kpi_labels["saving"].text() == "—"

        dialog.start_date.setDate(QDate(2026, 7, 25))
        dialog.end_date.setDate(QDate(2026, 7, 25))
        dialog._apply_filter()
        assert dialog.detail_proxy.rowCount() == 1
    finally:
        dialog.close()


def test_history_dialog_opens_result_view(app, project, monkeypatch):
    from app.ui import history_dialog

    run_history.append(project, {
        "started_at": "2026-07-24T00:00:00", "finished_at": "2026-07-24T00:01:00",
        "modes": ["M1"], "optimizer": "milp_pso", "status": "complete",
        "duration_s": 1.0, "output_dir": str(project / "output"),
        "total_energy_kwh": {"M1": 220.0}, "scop": {"M1": 5.0},
    })
    captured = {}

    class FakeDialog:
        def __init__(self, root, parent=None):
            captured["root"] = Path(root)

        def exec(self):
            captured["exec"] = True

    monkeypatch.setattr(history_dialog, "ResultDialog", FakeDialog)
    dialog = history_dialog.HistoryDialog(project)
    _DIALOGS.append(dialog)
    try:
        dialog.table.setCurrentCell(0, 0)
        dialog._view_selected()
        assert captured == {"root": project, "exec": True}
    finally:
        dialog.close()


def test_result_charts_build_hover_data(app, project):
    from app.ui.result_dialog import ResultView

    view = ResultView(project, embedded=True)
    _DIALOGS.append(view)
    try:
        # 四张预览图渲染后均构建时间轴与悬停查找表
        for chart in (view.load_chart, view.scop_chart, view.cop_chart, view.temp_chart):
            assert chart._time_axis is not None
            assert chart._hover_points
        assert view.scop_chart._hover_points[0][1] == [("系统 SCOP", "—", "")]
        first = view.load_chart._hover_points[0]
        names = [name for name, _value, _unit in first[1]]
        assert "冷负荷" in names and "湿球温度" in names
        units = {unit for _name, _value, unit in first[1]}
        assert "kW" in units and "℃" in units
    finally:
        view.close()


def test_cop_temp_charts_zero_empty_values(app, project):
    """COP 预览在表值为空（缺失/None）时坐标值置 0；水温预览缺失值留空断线，不再下垂到 0。"""
    from app.ui.result_dialog import ResultView, _series_zeroed

    assert _series_zeroed({}, "group_cop", 4) == [0.0, 0.0, 0.0, 0.0]
    assert _series_zeroed({"group_cop": [None, 3.5, None, None]}, "group_cop", 4) == [
        0.0, 3.5, 0.0, 0.0]
    assert _series_zeroed({"chw_supply_c": [1.0, None, 2.0, None]}, "chw_supply_c", 4) == [
        1.0, 0.0, 2.0, 0.0]

    view = ResultView(project, embedded=True)
    _DIALOGS.append(view)
    try:
        view._render_charts(view.bundle.result("M1"))
        # 悬停查找表中 COP 与水温系列依然是浮点值（不再出现 None 断线）。
        cop = view.cop_chart._hover_points[0][1][0]
        assert cop[0] == "主机组合 COP" and cop[1] == 5.0
        temps = dict((name, value) for name, value, _unit in view.temp_chart._hover_points[0][1])
        assert temps == {"冷冻水供水": 7.5, "冷冻水回水": 12.5,
                         "冷却水供水": 30.0, "冷却水回水": 35.0}
    finally:
        view.close()


def test_result_chart_tooltip_behavior(app):
    from types import SimpleNamespace

    from PySide6.QtCharts import QDateTimeAxis
    from PySide6.QtCore import QDateTime, QEvent, QPointF, QRectF, QTime, Qt
    from PySide6.QtGui import QMouseEvent

    from app.ui.result_dialog import _CurveChart

    view = _CurveChart()
    _DIALOGS.append(view)
    try:
        view.chart = lambda: SimpleNamespace(plotArea=lambda: QRectF(0, 0, 100, 100))
        axis = QDateTimeAxis()
        start = QDateTime(QDate(2026, 7, 24), QTime(0, 0))
        end = QDateTime(QDate(2026, 7, 24), QTime(23, 0))
        axis.setRange(start, end)
        view._time_axis = axis
        view._hover_points = [
            (start.toMSecsSinceEpoch(), [("冷负荷", 500.0, "kW"), ("湿球温度", 24.5, "℃")]),
            (end.toMSecsSinceEpoch(), [("冷负荷", 600.0, "kW"), ("湿球温度", 25.0, "℃")]),
        ]

        shown = []
        view._show_tip = lambda *args: shown.append(args)

        def move(x, y):
            return QMouseEvent(QEvent.Type.MouseMove, QPointF(x, y), QPointF(x, y),
                               QPointF(x, y), Qt.MouseButton.NoButton,
                               Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)

        view.mouseMoveEvent(move(80, 50))   # 绘图区内：取最近点并显示数值
        assert shown, "悬停于数据点附近应触发浮窗"
        text = shown[0][1]
        assert "2026-07-24 23:00" in text
        assert "冷负荷：600.00 kW" in text and "湿球温度：25.00 ℃" in text

        view.mouseMoveEvent(move(150, 50))  # 绘图区外：立即隐藏且不再新增
        assert not view._tip.isVisible()
        assert len(shown) == 1

        view._tip.show()
        view.leaveEvent(move(80, 50))       # 移出视图后停留 3 秒再隐藏
        assert view._hide_timer.isActive()
        assert view._hide_timer.interval() == 3000
    finally:
        view.close()


def test_build_command_uses_worker_when_frozen(monkeypatch):
    monkeypatch.setattr(workers.sys, "frozen", True, raising=False)
    monkeypatch.setattr(workers.sys, "executable", r"C:\app\HepesHVAC.exe")
    command = workers.build_command(Path("工程"), ("M1", "M2"), "grid")
    assert command[:2] == [r"C:\app\HepesHVAC.exe", "--worker"]
    assert command[2:4] == ["--root", "工程"]
    assert "--modes" in command and command[command.index("--modes") + 1] == "M1,M2"
