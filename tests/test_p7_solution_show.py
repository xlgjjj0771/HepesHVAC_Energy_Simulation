"""P7 方案展示页面测试。

覆盖：主菜单入口与页面切换、控制模式单选、月份选择与日历重建、
日历选日联动、按月聚合数据回填（日历/明细/饼图/月累计 SCOP）、
各分区最小尺寸、明细表列。
"""

import csv
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtCore import QDate  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QGroupBox  # noqa: E402

from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.solution_show_dialog import (DAILY_EMPTY_TEXT, DETAIL_VISIBLE_ROWS,
                                        SolutionShowPage)  # noqa: E402

EXAMPLE = BASE / "projects" / "示例工程"
SCHEDULE_HEADERS = ("时间/time", "时长小时/hours", "冷负荷千瓦/load_kw",
                    "湿球温度摄氏度/wet_bulb_c", "干球温度摄氏度/dry_bulb_c",
                    "运行主机/chillers", "占空比/duty",
                    "冷冻水供水温度摄氏度/chw_supply_c", "冷冻水回水温度摄氏度/chw_return_c",
                    "冷却水供水温度摄氏度/cw_supply_c", "冷却水回水温度摄氏度/cw_return_c",
                    "冷冻水泵总流量立方米每小时/chw_pump_flow_m3h",
                    "冷却水流量立方米每小时/cw_flow_m3h",
                    "冷冻水旁通流量立方米每小时/chw_bypass_m3h",
                    "主机功率千瓦/chiller_kw", "冷冻水泵功率千瓦/chw_pump_kw",
                    "冷却水泵功率千瓦/cw_pump_kw", "冷却塔风机功率千瓦/tower_fan_kw",
                    "其他电耗千瓦时/startup_energy_kwh", "时段电耗千瓦时/interval_energy_kwh",
                    "主机组合COP/group_cop", "调度原因/decision_reason",
                    "冷水机组工况/chiller_settings", "冷冻水泵工况/chw_pump_settings",
                    "冷却水泵工况/cw_pump_settings", "冷却塔工况/tower_settings")
CHILLER_SETTINGS = json.dumps({
    "CH-01": {"plr": 0.5, "power_kw": 200.0, "status": "on"},
    "CH-02": {"plr": 0.6, "power_kw": 240.0, "status": "off"},
}, ensure_ascii=False)
CHW_PUMP_SETTINGS = json.dumps({
    "CWP-01": {"frequency_hz": 45.0, "power_kw": 20.0},
    "CWP-02": {"frequency_hz": 40.0, "power_kw": 15.0},
    "CWP-03": {"frequency_hz": 0.0, "power_kw": 0.0},
}, ensure_ascii=False)
CW_PUMP_SETTINGS = json.dumps({
    "CWP-01": {"frequency_hz": 48.0, "power_kw": 10.0},
}, ensure_ascii=False)
TOWER_SETTINGS = json.dumps({
    "CT-01": {"frequency_hz": 30.0, "power_kw": 5.0},
    "CT-02": {"frequency_hz": 25.0, "power_kw": 3.0},
}, ensure_ascii=False)
SCHEDULE_ROWS = (
    ("2026-07-24T00:00:00", "1.00", "0.00", "0.00", "0.00", "", "0.00",
     "0.00", "0.00", "0.00", "0.00", "0.00", "0.00", "0.00",
     "0.00", "0.00", "0.00", "0.00", "0.00", "0.00", "", "off",
     "{}", "{}", "{}", "{}"),
    ("2026-07-24T12:00:00", "1.00", "1000.00", "20.00", "24.50", "CH-01", "0.50",
     "7.00", "12.00", "30.00", "35.00", "300.00", "360.00", "0.00",
     "200.00", "20.00", "12.00", "5.00", "2.00", "119.50", "8.37", "strategy",
     CHILLER_SETTINGS, CHW_PUMP_SETTINGS, CW_PUMP_SETTINGS, TOWER_SETTINGS),
)


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def window(app):
    window = MainWindow(str(EXAMPLE))
    yield window
    window.dirty = False
    window.close()


@pytest.fixture()
def page(window):
    assert isinstance(window.solution_page, SolutionShowPage)
    return window.solution_page


def _box(page, title):
    return next(box for box in page.findChildren(QGroupBox) if box.title() == title)


def test_solution_menu_entry(window):
    actions = {action.text(): action for action in window.menuBar().actions()}
    assert actions["展示"] is window.solution_show_action
    assert window.solution_show_action.isEnabled()


def test_menu_click_switches_to_page(window):
    assert window.pages.currentWidget() is window.pages.widget(0)
    window.solution_show_action.trigger()
    assert window.pages.currentWidget() is window.solution_page
    window.show_home_page()
    assert window.pages.currentWidget() is window.pages.widget(0)


def test_project_menu_title_returns_home(window):
    window.solution_show_action.trigger()
    assert window.pages.currentWidget() is window.solution_page
    window.project_menu.aboutToShow.emit()
    assert window.pages.currentWidget() is window.pages.widget(0)


def test_repeated_solution_page_open_skips_unchanged_refresh(window, monkeypatch):
    refreshed = []
    monkeypatch.setattr(window.solution_page, "on_project_changed",
                        lambda project: refreshed.append(project))

    window.open_solution_show()
    window.show_home_page()
    window.open_solution_show()

    assert refreshed == []


def test_solution_page_refreshes_after_result_file_changes(app, tmp_path, monkeypatch):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    window = MainWindow(str(target))
    refreshed = []
    try:
        monkeypatch.setattr(window.solution_page, "on_project_changed",
                            lambda project: refreshed.append(project))
        result = target / "output" / "mode_comparison.json"
        result.parent.mkdir(exist_ok=True)
        result.write_text('{"comparison": []}', encoding="utf-8")

        window.open_solution_show()
        window.show_home_page()
        window.open_solution_show()

        assert refreshed == [window.project]
    finally:
        window.dirty = False
        window.close()


def test_single_mode_selector(page):
    assert isinstance(page.mode_combo, QComboBox)
    modes = [page.mode_combo.itemData(index) for index in range(page.mode_combo.count())]
    assert modes == ["M0", "M1", "M2", "M3", "M4"]
    assert page.current_mode() == "M0"


def test_month_selector(page):
    assert len(page.month_edit.month_cards) == 12
    assert sorted(page.month_edit.month_cards) == list(range(1, 13))
    assert page.month_edit.date().month() in range(1, 13)
    assert not hasattr(page, "start_month")
    assert not hasattr(page, "end_month")


def test_default_month_and_day(page):
    year = QDate.currentDate().year()
    assert page.month_edit.date() == QDate(year, 7, 1)
    assert page.selected_day == QDate(year, 7, 15)
    assert page.day_cards[15]._selected
    assert sum(1 for card in page.day_cards.values() if card._selected) == 1


def test_calendar_rebuilds_for_month(page):
    page.month_edit.setDate(QDate(2026, 7, 1))
    assert len(page.day_cards) == 31
    assert sorted(page.day_cards) == list(range(1, 32))
    # 2026-07-01 为周三：周一为第 0 列，应落在第 2 列、第 1 行
    row, column, _rowspan, _colspan = page.calendar_grid.getItemPosition(
        page.calendar_grid.indexOf(page.day_cards[1]))
    assert (row, column) == (1, 2)


def test_month_switch_rebuilds_calendar(page):
    page.month_edit.setDate(QDate(2026, 7, 1))
    assert len(page.day_cards) == 31
    page.month_edit.setDate(QDate(2026, 2, 1))
    assert len(page.day_cards) == 28


def test_day_click_updates_selection(page):
    page.month_edit.setDate(QDate(2026, 7, 1))
    page.select_day(QDate(2026, 7, 15))
    assert page.selected_day == QDate(2026, 7, 15)
    assert page.day_cards[15]._selected
    assert sum(1 for card in page.day_cards.values() if card._selected) == 1
    assert "2026-07-15" in page.daily_hint.text()


def test_section_minimum_sizes(page):
    expected = {"控制模式选择区": 72, "选择月份区": 84, "当月能效日历": 332,
                "当日设备能耗曲线组（由日历选中日驱动）": 332, "当月分项能耗饼图": 188,
                "当月机房累计 SCOP 图": 188, "当月多参数运行趋势图": 340}
    for title, height in expected.items():
        assert _box(page, title).minimumHeight() == height


def test_detail_area_shows_six_rows(page):
    row_height = page.detail_table.verticalHeader().defaultSectionSize()
    assert page.detail_table.height() >= row_height * DETAIL_VISIBLE_ROWS
    assert _box(page, "当月时段明细展示区").minimumHeight() < 300


def test_month_card_click_updates_month(page):
    page.month_edit.setDate(QDate(2026, 1, 1))
    page.month_edit.month_cards[7].clicked.emit(7)
    assert page.month_edit.date() == QDate(2026, 7, 1)
    assert page.month_edit.month_cards[7]._selected
    assert sum(1 for card in page.month_edit.month_cards.values() if card._selected) == 1
    assert "border:4px solid" in page.month_edit.month_cards[7].styleSheet()


def test_detail_table_columns(page):
    assert page.detail_table.columnCount() == 30
    assert page.detail_table.horizontalHeaderItem(0).text() == "时间"
    assert page.detail_table.horizontalHeaderItem(11).text() == "CH-01主机PLR（%）"
    assert page.detail_table.horizontalHeaderItem(27).text() == "其他电耗（kWh）"
    assert page.detail_table.horizontalHeaderItem(29).text() == "系统SCOP"


# ---------- 按月聚合数据回填 ----------

@pytest.fixture()
def result_project(tmp_path):
    root = tmp_path / "结果工程"
    folder = root / "output" / "M1"
    folder.mkdir(parents=True)
    (root / "output" / "mode_comparison.json").write_text(json.dumps({
        "version": "V9.8", "comparison_baseline": "M0",
        "comparison": [{"mode": "M1", "mode_name": "变频自动", "status": "complete"}],
    }, ensure_ascii=False), encoding="utf-8")
    with (folder / "dispatch_schedule_V9.8_M1.csv").open(
            "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(SCHEDULE_HEADERS)
        writer.writerows(SCHEDULE_ROWS)
    return root


@pytest.fixture()
def result_page(app, result_project):
    from types import SimpleNamespace

    page = SolutionShowPage(SimpleNamespace(project={}, root=result_project))
    page.month_edit.setDate(QDate(2026, 7, 1))
    yield page
    page.close()


def test_mode_falls_back_to_available_result(result_page):
    assert result_page.current_mode() == "M1"


def test_mode_combo_disables_modes_without_results(result_page):
    """无计算数据的控制模式在下拉菜单中置灰且不可选。"""
    combo = result_page.mode_combo
    model = combo.model()
    states = {combo.itemData(index): (model.item(index).isEnabled(),
                                     model.item(index).foreground().color().name())
              for index in range(combo.count())}
    assert [mode for mode, (enabled, _color) in states.items() if enabled] == ["M1"]
    assert states["M1"][1] == "#1f2937"
    for mode in ("M0", "M2", "M3", "M4"):
        assert states[mode] == (False, "#9ca3af")


def test_calendar_fills_daily_totals(result_page):
    card = result_page.day_cards[24]
    assert card.value_labels["cooling"].text() == "制冷量 1000.00"
    assert card.value_labels["energy"].text() == "耗电量 119.50"
    assert card.value_labels["scop"].text() == "SCOP 8.37"


def test_calendar_missing_days_zero(result_page):
    card = result_page.day_cards[1]
    assert card.value_labels["cooling"].text() == "制冷量 0.00"
    assert card.value_labels["energy"].text() == "耗电量 0.00"
    assert card.value_labels["scop"].text() == "SCOP 0.00"


def test_detail_table_fills_month_rows(result_page):
    table = result_page.detail_table
    assert table.rowCount() == 2
    row = 1
    assert table.item(row, 0).text() == "2026-07-24T12:00:00"
    assert table.item(row, 1).text() == "1000.00"       # 冷负荷
    assert table.item(row, 2).text() == "24.50"         # 干球温度
    assert table.item(row, 3).text() == "20.00"         # 湿球温度
    assert table.item(row, 4).text() == "CH-01"         # 运行主机
    assert table.item(row, 5).text() == "300.00"        # 冷冻水流量
    assert table.item(row, 8).text() == "360.00"        # 冷却水流量
    assert table.item(row, 11).text() == "50.00"        # CH-01 PLR（0.5×100）
    assert table.item(row, 12).text() == "60.00"        # CH-02 PLR（0.6×100）
    assert table.item(row, 13).text() == "—"            # CH-03 未运行
    assert table.item(row, 14).text() == "200.00"       # 主机总功率
    assert table.item(row, 15).text() == "45.00"        # CWP-01 冷冻泵频率
    assert table.item(row, 17).text() == "0.00"         # CWP-03 冷冻泵频率（停运 0Hz）
    assert table.item(row, 19).text() == "48.00"        # CWP-01 冷却泵频率
    assert table.item(row, 20).text() == "—"            # CWP-02 冷却泵未运行
    assert table.item(row, 23).text() == "30.00"        # CT-01 塔风机频率
    assert table.item(row, 25).text() == "—"            # CT-03 未运行
    assert table.item(row, 26).text() == "5.00"         # 塔风机总功率
    assert table.item(row, 27).text() == "2.00"         # 其他电耗
    assert table.item(row, 28).text() == "119.50"       # 时段总电耗
    assert table.item(row, 29).text() == "8.37"         # 系统 SCOP
    assert table.item(0, 29).text() == "—"              # 空载时段无 SCOP


def test_month_summary_pie_and_scop(result_page):
    series = result_page.pie_chart.chart().series()
    assert len(series) == 1
    assert len(series[0].slices()) == 5
    labels = [item.label() for item in series[0].slices()]
    assert any(label.startswith("主机") for label in labels)
    assert any(label.startswith("其他") for label in labels)
    assert result_page.pie_chart.chart().legend().isVisible()
    assert all(not item.isLabelVisible() for item in series[0].slices())
    assert result_page.scop_chart.month_text == "2026年7月"
    assert result_page.scop_chart.cooling_kwh == pytest.approx(1000.0)
    assert result_page.scop_chart.energy_kwh == pytest.approx(119.5)
    assert result_page.scop_chart.current_scop == pytest.approx(1000.0 / 119.5)
    assert "月制冷量 1000.00 kWh" in result_page.scop_chart.status_text
    assert "月耗电量 119.50 kWh" in result_page.scop_chart.status_text
    assert "累计 SCOP 8.37" in result_page.scop_chart.status_text


def test_day_click_shows_daily_summary(result_page):
    result_page.select_day(QDate(2026, 7, 24))
    text = result_page.daily_hint.text()
    assert "2026-07-24" in text
    assert "制冷量 1000.00 kWh" in text
    assert "SCOP 8.37" in text


def test_day_click_renders_daily_curves(result_page):
    result_page.select_day(QDate(2026, 7, 24))
    series = result_page.chiller_chart.chart().series()
    assert len(series) == 1
    assert series[0].count() == 2
    assert len(result_page.system_chart._rows) == 2    # 月趋势按当月时段行数绘制


def test_month_curve_axis_matches_detail_times(result_page):
    from datetime import datetime
    rows = result_page.system_chart._rows
    table = result_page.detail_table
    assert table.rowCount() == 2
    assert datetime.fromtimestamp(rows[0]["t"] / 1000).isoformat() == \
        table.item(0, 0).text()
    assert datetime.fromtimestamp(rows[-1]["t"] / 1000).isoformat() == \
        table.item(table.rowCount() - 1, 0).text()
    assert rows[1]["chiller"] == pytest.approx(200.0)
    assert rows[1]["chw_pump"] == pytest.approx(20.0)        # 冷冻水泵功率
    assert rows[1]["cw_pump"] == pytest.approx(12.0)         # 冷却水泵功率
    assert rows[1]["tower"] == pytest.approx(5.0)
    assert rows[1]["total"] == pytest.approx(200.0 + 20.0 + 12.0 + 5.0)
    assert rows[1]["load"] == pytest.approx(1000.0)
    assert rows[1]["chw_supply"] == pytest.approx(7.0)
    assert rows[1]["cw_return"] == pytest.approx(35.0)


def test_month_curve_scop_none_as_null(result_page):
    rows = result_page.system_chart._rows
    assert len(rows) == 2
    assert rows[0]["scop"] is None                # 无电耗时段 SCOP 为空值（曲线断线）
    assert rows[1]["scop"] == pytest.approx(1000.0 / 119.5)


def test_trend_chart_series_layout():
    from app.ui.solution_show_dialog import _TrendChart
    definition = {item[0]: item for item in _TrendChart.SERIES}
    assert list(definition) == ["chiller", "chw_pump", "cw_pump", "tower", "total",
                               "load", "chw_supply", "cw_return", "scop"]
    # 四项设备功率共用一个堆叠组；设备功率、系统总功率与冷负荷做渐变面积
    assert [key for key, item in definition.items() if item[5]] == \
        ["chiller", "chw_pump", "cw_pump", "tower"]
    assert [key for key, item in definition.items() if item[6]] == \
        ["chiller", "chw_pump", "cw_pump", "tower", "total", "load"]
    # 每条曲线独立 Y 轴（隐藏刻度），曲线数 = 轴数
    html = _TrendChart._HTML
    assert "yAxisIndex: i" in html and "function buildAxes()" in html
    assert "axisLabel: {show: false}" in html
    assert "smooth: 0.4, smoothMonotone: 'x'" in html


def test_month_curve_thickens_nonzero_runs_only(app):
    from datetime import datetime

    from app.ui.result_dialog import _CurveChart
    chart = _CurveChart()
    times = [datetime(2026, 7, 1, hour) for hour in range(5)]
    chart.render(times, [{"name": "时段总电耗", "color": "#b03a2e",
                          "values": [0.0, 10.0, 12.0, 0.0, 8.0]}],
                 "总电耗（kWh）", from_zero=True, zero_drop_scale=3.0)
    series = chart.chart().series()
    base, wide = series[0], series[1]
    assert base.count() == 5                     # 细线保留数值到 0 的过渡段
    assert wide.count() == 2                     # 只加粗连续非零段
    assert wide.pen().widthF() == pytest.approx(base.pen().widthF() * 3)


def test_empty_day_shows_placeholder(result_page):
    result_page.select_day(QDate(2026, 7, 1))
    chart = result_page.chiller_chart.chart()
    assert chart.title() == DAILY_EMPTY_TEXT
    assert chart.series() == []


def test_month_switch_clears_daily_curves(result_page):
    result_page.select_day(QDate(2026, 7, 24))
    result_page.month_edit.setDate(QDate(2026, 8, 1))
    assert result_page.chiller_chart.chart().title() == DAILY_EMPTY_TEXT
    assert result_page.system_chart._rows == []
