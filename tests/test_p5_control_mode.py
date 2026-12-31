"""P5 控制模式交互界面测试（第一步）。

覆盖：主菜单入口、全尺寸页面切换、M0 强制锁定、卡片点亮/置灰、
保存（确定）/取消、菜单标题点击进出页面、日志复用与结果分析入口。
"""

import os
import shutil
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import (QApplication, QComboBox, QGroupBox, QMessageBox,  # noqa: E402
                               QPushButton, QToolBar)

from app.ui.control_mode_dialog import ControlModePage  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402

EXAMPLE = BASE / "projects" / "示例工程"


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def window(app, tmp_path):
    # 参数栏“确定”会自动落盘，用临时副本避免写回仓库内的示例工程。
    target = tmp_path / "示例工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    window = MainWindow(str(target))
    yield window
    window.dirty = False
    window.close()


@pytest.fixture()
def dialog(window):
    # 页面随主窗口构建，直接用主窗口持有的控制模式页面实例。
    page = window.control_page
    assert isinstance(page, ControlModePage)
    yield page


def test_control_mode_menu_present(window):
    assert window.control_mode_action is not None
    assert window.control_mode_action.isEnabled()
    names = [(action.text(), action.menu())
             for action in window.menuBar().actions()]
    control_menu = next((menu for name, menu in names
                         if "控制模式" in name and menu is not None), None)
    assert control_menu is not None
    texts = [action.text() for action in control_menu.actions() if action.text()]
    # 菜单标题已是“控制模式”，不再重复放同名子项
    assert "控制模式" not in texts


def test_m0_locked_and_cards_unlit_on_open(dialog):
    check = dialog.mode_checks["M0"]
    assert check.isChecked()
    assert not check.isEnabled()
    for mode in ("M1", "M2", "M3", "M4"):
        assert not dialog.mode_checks[mode].isChecked()
        assert not dialog.cards[mode].isEnabled()


def test_toggle_lights_card(dialog):
    dialog.mode_checks["M1"].setChecked(True)
    assert dialog.cards["M1"].isEnabled()
    dialog.mode_checks["M4"].setChecked(True)
    assert dialog.cards["M4"].isEnabled()
    dialog.mode_checks["M1"].setChecked(False)
    assert not dialog.cards["M1"].isEnabled()


def test_selected_modes_excludes_m0(dialog):
    dialog.mode_checks["M1"].setChecked(True)
    dialog.mode_checks["M3"].setChecked(True)
    assert dialog.selected_modes() == ["M1", "M3"]


def test_save_mode_writes_control(dialog):
    card = dialog.cards["M1"]
    card.flow.setCurrentText("温差控制")
    card.delta.setValue(4.0)
    card.supply.setCurrentText("固定出水温度")
    card.fixed.setValue(8.0)
    card.cw_delta.setValue(5.0)
    card.inlet.setCurrentText("湿球温度+最小逼近度")
    assert dialog.save_mode("M1")
    saved = dialog.project["control"]["M1"]
    assert saved["chw_flow_mode"] == "温差控制"
    assert saved["chw_delta_c"] == 4.0
    assert saved["chw_supply_rule"] == "固定出水温度"
    assert saved["chw_supply_fixed_c"] == 8.0


def test_save_mode_rejects_bad_bounds(dialog, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))
    card = dialog.cards["M1"]
    card.flow.setCurrentText("温差控制")
    card.delta.setValue(9.0)  # 超出系统 3–5℃ 边界
    assert not dialog.save_mode("M1")
    assert dialog.project["control"]["M1"]["chw_delta_c"] != 9.0


def test_cancel_restores_saved_values(dialog):
    card = dialog.cards["M1"]
    assert card.flow.currentText() == "负荷-流量模型"  # 示例工程保存值
    card.flow.setCurrentText("温差控制")
    card.reload()
    assert card.flow.currentText() == "负荷-流量模型"
    # 示例工程保存值为负荷-温度规则，M1 卡片不提供该选项，回退为固定出水温度
    assert card.supply.currentText() == "固定出水温度"


def test_removed_modes_are_absent_from_control_page(dialog):
    assert not ({"M1A", "M5"} & set(dialog.cards))


def test_m1_m1a_supply_combo_without_load_rule(dialog):
    # M1/M1A 卡片的出水温度下拉仅保留固定出水温度，M2/M3 仍含负荷-温度规则
    assert dialog.cards["M1"].supply.count() == 1
    assert dialog.cards["M1"].supply.currentText() == "固定出水温度"
    for mode in ("M2", "M3"):
        items = [dialog.cards[mode].supply.itemText(i)
                 for i in range(dialog.cards[mode].supply.count())]
        assert items == ["固定出水温度", "负荷-温度规则"]


def test_log_reuses_main_window_log_module(dialog):
    dialog._log("INFO", "对话框日志复用到主窗口")
    assert "对话框日志复用到主窗口" in dialog.window.log_view.toPlainText()
    assert "对话框日志复用到主窗口" in dialog.log_view.toPlainText()


def test_log_box_has_refresh_and_clear_buttons(dialog):
    dialog.log_view.clear()
    dialog.window.log_view.clear()
    dialog.window._append_log("INFO", "主窗口旧日志可刷新回页面")
    # 清空按钮
    dialog._log("INFO", "待清空内容")
    dialog._clear_log()
    assert dialog.log_view.toPlainText() == ""
    # 刷新按钮：从主窗口日志重新载入
    dialog._refresh_log()
    assert "主窗口旧日志可刷新回页面" in dialog.log_view.toPlainText()


def test_result_area_embeds_result_view(dialog):
    # 结果分析区内嵌运行结果分析视图，无结果时显示占位提示
    assert not hasattr(dialog, "result_button")
    assert dialog._result_stack.count() == 1


def test_mode_select_box_has_run_all_and_stop_buttons(dialog):
    # 同时计算/停止计算按钮位于顶部“控制模式选择区”
    assert dialog.run_all_button.text() == "同时计算已勾选对象"
    assert dialog.stop_run_button.text() == "停止计算"
    assert dialog.run_all_button.parent().title() == "控制模式选择区"
    assert not dialog.stop_run_button.isEnabled()  # 初始未在计算


def test_run_all_computes_only_checked_modes(dialog, monkeypatch):
    dialog.mode_checks["M1"].setChecked(True)
    dialog.mode_checks["M3"].setChecked(True)
    # M2/M4/M5 未勾选，不应被计算
    calls = []
    monkeypatch.setattr(dialog, "_start_run", lambda modes: calls.append(list(modes)))
    dialog.run_all()
    assert calls == [["M1", "M3"]]


def test_run_all_warns_without_selection(dialog, monkeypatch):
    calls = []
    monkeypatch.setattr(dialog, "_start_run", lambda modes: calls.append(list(modes)))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))
    dialog.run_all()
    assert calls == []


def test_menu_click_switches_to_page(window):
    assert window.pages.currentWidget() is window.pages.widget(0)
    window.control_mode_action.trigger()
    assert window.pages.currentWidget() is window.control_page
    window.show_home_page()
    assert window.pages.currentWidget() is window.pages.widget(0)


def test_repeated_control_page_open_skips_unchanged_refresh(window, monkeypatch):
    refreshed = []
    monkeypatch.setattr(window.control_page, "on_project_changed",
                        lambda project: refreshed.append(project))

    window.open_control_mode()
    window.show_home_page()
    window.open_control_mode()
    assert refreshed == []

    window.mark_dirty()
    window.open_control_mode()
    window.show_home_page()
    window.open_control_mode()
    assert refreshed == [window.project]


def test_project_menu_renamed(window):
    names = [action.text() for action in window.menuBar().actions()]
    assert "冷热源系统" in names
    assert "工程" not in names


def test_menu_actions_regrouped(window):
    menus = {action.text(): [item.text() for item in action.menu().actions() if item.text()]
             for action in window.menuBar().actions() if action.menu() is not None}
    assert menus["冷热源系统"] == ["系统参数", "预检与审核"]
    assert menus["控制模式"][-3:] == ["运行设置", "运行计算", "结果分析…"]
    run_menu = window.run_settings_menu
    assert run_menu.title() == "运行设置"
    assert [action.text() for action in run_menu.actions()] == \
        ["运行参数设置…", "负荷-流量指数设置…", "湿球-冷冻水修正…",
         "冷却塔性能系数设置…"]
    assert "任务历史…" not in [text for items in menus.values() for text in items]


def test_toolbar_without_run_action(window):
    texts = [action.text() for toolbar in window.findChildren(QToolBar)
             for action in toolbar.actions()]
    assert "运行计算" not in texts
    assert "运行设置…" in texts


def test_project_info_box_removed(window):
    assert "工程" not in [box.title() for box in window.findChildren(QGroupBox)]
    assert not hasattr(window, "name_label")


def test_system_form_order_with_side_by_side_water_boxes(window):
    container = window.system_form_host.layout().itemAt(0).widget()
    layout = container.layout()
    order = []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item.widget() is not None:
            order.append(item.widget().title())
        else:
            row = item.layout()
            order.append([row.itemAt(i).widget().title() for i in range(row.count())])
    assert order[0] == "设计"
    assert order[1] == "连接方式"
    assert set(order[2]) == {"冷冻水系统", "冷却水系统"}


def test_link_combo_ignores_wheel(window):
    combo = window.link_combos["chiller_chw_pump_link"]
    combo.setFocus()
    combo.setCurrentIndex(0)
    event = QWheelEvent(QPointF(1, 1), QPointF(1, 1), QPoint(0, 0), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    combo.wheelEvent(event)
    assert combo.currentIndex() == 0


def _water_group_buttons(window, title):
    box = next(box for box in window.findChildren(QGroupBox) if box.title() == title)
    buttons = {button.text(): button for button in box.findChildren(QPushButton)}
    return buttons["确定"], buttons["取消"]


def test_water_groups_have_own_confirm_buttons(window):
    for title in ("冷冻水系统", "冷却水系统"):
        save, cancel = _water_group_buttons(window, title)
        assert save.text() == "确定"
        assert cancel.text() == "取消"
        assert not save.isEnabled()      # 未修改时保持已确认（不可按）


def test_water_group_confirm_writes_only_its_section(window):
    from PySide6.QtTest import QTest

    system = window.project["system"]
    chw_saved = system["chw_supply_min_c"]
    cw_saved = system["cw_inlet_min_c"]
    spin = window.system_widgets["chw_supply_min_c"]
    spin.lineEdit().selectAll()
    QTest.keyClicks(spin.lineEdit(), f"{chw_saved + 0.5:g}")
    assert spin.value() == chw_saved
    window.system_widgets["cw_inlet_min_c"].setValue(cw_saved + 0.5)

    save, _cancel = _water_group_buttons(window, "冷冻水系统")
    assert save.isEnabled()
    save.click()
    assert system["chw_supply_min_c"] == pytest.approx(chw_saved + 0.5)
    assert system["cw_inlet_min_c"] == pytest.approx(cw_saved)   # 冷却水栏未被写入
    assert not save.isEnabled()
    assert _water_group_buttons(window, "冷却水系统")[0].isEnabled()   # 冷却水栏仍有未确认修改


def test_water_group_cancel_restores_section(window):
    system = window.project["system"]
    saved = system["cw_delta_max_c"]
    window.system_widgets["cw_delta_max_c"].setValue(saved + 0.5)

    _save, _cancel = _water_group_buttons(window, "冷却水系统")
    _cancel.click()
    assert window.system_widgets["cw_delta_max_c"].value() == pytest.approx(saved)
    assert system["cw_delta_max_c"] == pytest.approx(saved)
    assert not _water_group_buttons(window, "冷却水系统")[0].isEnabled()


def test_menu_bar_title_click_switches_pages(window):
    # 点击“控制模式”菜单标题（不选子项）即进入控制模式页面
    window.control_menu.aboutToShow.emit()
    assert window.pages.currentWidget() is window.control_page
    # 点击“冷热源系统”菜单标题（不选子项）即回到主界面
    window.project_menu.aboutToShow.emit()
    assert window.pages.currentWidget() is window.pages.widget(0)


def test_file_menu_actions_run_directly_on_control_page(window, monkeypatch):
    # “文件”菜单动作在控制模式页面直接执行，无需先切回主界面
    called = []
    monkeypatch.setattr(window, "save", lambda: called.append(True))
    window.open_control_mode()
    window.save_action.trigger()
    assert window.pages.currentWidget() is window.control_page
    assert called == [True]


def test_project_menu_action_returns_home_first(window, monkeypatch):
    # “冷热源系统”菜单子动作：先切回主界面，再执行原动作
    called = []
    monkeypatch.setattr(window, "edit_system", lambda: called.append(True))
    window.open_control_mode()
    window.system_action.trigger()
    assert window.pages.currentWidget() is window.pages.widget(0)
    assert called == [True]


def test_side_panel_button_texts(window):
    save, cancel = _water_group_buttons(window, "设计")
    assert save.text() == "确定"
    assert cancel.text() == "取消"
    assert window.link_save.text() == "确定"
    assert window.link_cancel.text() == "取消"
    # 连接方式下拉不再即改即存到工程
    assert not any(combo.receivers("currentTextChanged")
                   for combo in window.link_combos.values())


def test_design_group_save_and_cancel(window):
    original = window.project["project"]["name"]
    edit = window.system_widgets["name"]
    save, cancel = _water_group_buttons(window, "设计")
    edit.setText(original + "-改")
    save.click()
    assert window.project["project"]["name"] == original + "-改"
    assert not save.isEnabled()
    edit.setText(original + "-再改")
    cancel.click()
    assert edit.text() == original + "-改"       # 取消回读已保存的项目名称
    assert not save.isEnabled()


def test_link_combos_save_and_cancel(window):
    key = "chiller_chw_pump_link"
    original = window.project["system"][key]
    other = "公共母管自由组合" if original != "公共母管自由组合" else "一对一配套"
    window.link_combos[key].setCurrentText(other)
    assert window.project["system"][key] == original  # 未点确定不写库
    window._save_links()
    assert window.project["system"][key] == other
    window._cancel_links()
    assert window.link_combos[key].currentText() == other  # 回读工程值


def test_tower_assoc_table_follows_public_bus_after_link_save(window):
    combo = window.link_combos["chiller_tower_link"]
    combo.setCurrentIndex(combo.findData("公共母管自由组合"))
    window._save_links()

    page = window.control_page
    tower_column = 3
    values = [page.assoc_table.item(row, tower_column).text()
              for row in range(page.assoc_table.rowCount())]
    assert values == ["公共母管"] * page.assoc_table.rowCount()


def test_card_save_button_text(dialog):
    assert dialog.cards["M1"].save_button.text() == "确定"
    assert dialog.cards["M1"].run_button.text() == "单独计算"
    card = dialog.cards["M1"]
    row = card.layout().itemAt(card.layout().count() - 1).layout()
    assert [row.itemAt(i).widget().text() for i in range(row.count())] == \
        ["单独计算", "确定", "取消"]
    # 全局寻优/MPC控制卡片（M4/M5）无参数，确定/取消不可用
    assert not dialog.cards["M4"].save_button.isEnabled()


def test_confirm_buttons_disabled_until_parameter_changes(window):
    from PySide6.QtTest import QTest

    design_save, _design_cancel = _water_group_buttons(window, "设计")
    assert not design_save.isEnabled()
    assert not window.link_save.isEnabled()
    assert not window.hydraulic_save.isEnabled()
    assert window.audit_button.isEnabled()

    window.system_widgets["name"].setText(
        window.project["project"]["name"] + "-改")
    assert design_save.isEnabled()
    design_save.click()
    assert not design_save.isEnabled()

    spin = window.resistance_inputs["terminal_resistance_m"]
    original = spin.value()
    spin.lineEdit().selectAll()
    QTest.keyClicks(spin.lineEdit(), "6")
    assert spin.value() == original
    assert window.hydraulic_save.isEnabled()
    window.hydraulic_save.click()
    assert window.project["system"]["terminal_resistance_m"] == 6.0
    assert not window.hydraulic_save.isEnabled()


def test_link_confirm_enables_on_user_selection(window):
    combo = window.link_combos["chiller_chw_pump_link"]
    assert not window.link_save.isEnabled()
    combo.activated.emit(combo.currentIndex())
    assert window.link_save.isEnabled()
    window._save_links()
    assert not window.link_save.isEnabled()


def test_audit_button_regreys_after_audit(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda self: None)
    payload = {"summary": {"equipment_counts": {}, "grades": {}, "connections": {},
                           "load_rows": 0, "load_discontinuities": 0,
                           "review_required": False, "issues": {}}}
    assert window.audit_button.isEnabled()
    window._audit_ok(payload)
    assert not window.audit_button.isEnabled()
    window.mark_dirty()
    assert window.audit_button.isEnabled()


def test_card_confirm_button_tracks_parameter_changes(dialog):
    from PySide6.QtTest import QTest

    dialog.mode_checks["M1"].setChecked(True)
    card = dialog.cards["M1"]
    assert not card.save_button.isEnabled()
    original = card.cw_delta.value()
    card.cw_delta.lineEdit().selectAll()
    QTest.keyClicks(card.cw_delta.lineEdit(), "4.5")
    assert card.cw_delta.value() == original
    assert card.save_button.isEnabled()
    card.save_button.click()
    assert dialog.project["control"]["M1"]["cw_delta_c"] == 4.5
    assert not card.save_button.isEnabled()


def test_setting_groups_follow_pdf_layout(dialog):
    # PDF 布局：设置区1＝M1/M1A/M2，设置区2＝M3/M4/M5，矩阵对齐布置
    assert dialog.setting_groups == {
        "控制模式设置区1": ("M1", "M2", "M3"),
        "控制模式设置区2": ("M4",),
    }
    assert set(dialog.cards) == {"M1", "M2", "M3", "M4"}


def test_setting_groups_single_row_three_cards(dialog):
    # 卡片位置：M1/M1A/M2 排成一行，M3/M4/M5 排成一行（每组 1 行×3 列）
    grid1 = dialog.setting_grids["控制模式设置区1"]
    assert grid1.rowCount() == 1
    assert grid1.columnCount() == 3
    grid2 = dialog.setting_grids["控制模式设置区2"]
    # 两设置区均仅含卡片一行；“同时计算/停止计算”已上移置控制模式选择区
    assert grid2.rowCount() == 1
    assert grid2.columnCount() == 1


def test_optimizer_combo_is_available_for_m4_only(dialog):
    # M4 卡片内“寻优方法”可独立选择并即时写回工程运行配置；
    # M5（MPC 控制）固定采用 MPC 滚动时域寻优，不再提供寻优方法下拉框。
    m4 = dialog.cards["M4"].optimizer
    assert isinstance(m4, QComboBox)
    assert m4.currentData() == dialog.project["run"]["optimizer"] == "lionOPT"
    index = m4.findData("milp_pso")
    assert index >= 0
    m4.setCurrentIndex(index)
    assert m4.currentData() == "milp_pso"
    assert dialog.project["run"]["optimizer"] == "milp_pso"


def test_top_area_split_select_and_assoc(dialog):
    # 顶部一行：左侧选择区＋右侧设备关联清单区；底部横贯运行日志区
    titles = [box.title() for box in dialog.findChildren(QGroupBox)]
    assert "控制模式选择区" in titles
    assert "设备关联清单区" in titles
    assert "结果分析区" in titles
    assert "运行日志区" in titles


def test_control_mode_run_drives_main_window_clock(dialog, monkeypatch):
    # 控制模式界面发起计算须驱动主窗口右下角“已用时”时钟与滚动进度条，结束后停止并定格
    from PySide6.QtCore import QObject, Signal

    from app.ui import control_mode_dialog as mod

    class FakeWorker(QObject):
        log = Signal(object)
        stage = Signal(object)
        audited = Signal(object)
        decision_required = Signal(object)
        succeeded = Signal(object)
        failed = Signal(str)
        cancelled = Signal()
        finished = Signal()

        def __init__(self, root, modes, optimizer, parent):
            super().__init__(parent)
            self.root = root
            self.modes = modes
            self.optimizer = optimizer
            self.started = False
            self.deleted = False

        def start(self):
            self.started = True

        def deleteLater(self):
            self.deleted = True

    monkeypatch.setattr(mod, "CalculateWorker", FakeWorker)
    monkeypatch.setattr(dialog, "save_mode", lambda mode: True)
    saved = []
    monkeypatch.setattr(dialog.window, "save", lambda: saved.append(True) or True)

    window = dialog.window
    assert not window.run_timer.isActive()
    dialog._start_run(("M1",))
    assert not saved, "控制模式计算不应自动保存工程"
    assert window.run_timer.isActive(), "控制模式计算应启动主窗口“已用时”时钟"
    assert window._run_clock is not None
    assert window.run_clock_label.text() == "已用时 0 s"
    # 进度条进入不确定模式（滚动色条：range 0~0）示意计算进行中
    assert (window.run_progress.minimum(), window.run_progress.maximum()) == (0, 0)

    dialog._on_finished()
    assert not window.run_timer.isActive(), "计算结束后时钟应停止"
    assert dialog._busy is False
    # 进度条恢复为静止状态（range 0~1、值 0）
    assert (window.run_progress.minimum(), window.run_progress.maximum()) == (0, 1)
    assert window.run_progress.value() == 0


def test_run_status_widgets_embedded_in_mode_select_box(window, dialog):
    """进度色条、计时栏与取消按钮应嵌入“控制模式选择区”底部，不再挂在窗口状态栏。"""
    box = next(b for b in dialog.findChildren(QGroupBox)
               if b.title() == "控制模式选择区")
    for widget in (window.run_progress, window.run_clock_label, window.run_cancel_button):
        assert box.isAncestorOf(widget)
        assert widget not in window.statusBar().findChildren(type(widget))
    assert window.run_progress.width() == 360
    assert window.run_progress.height() == 16


def test_same_control_values_do_not_mark_project_dirty(dialog):
    # The first confirmed parameters are saved to disk; pressing Calculate
    # with the identical settings must not make the project unsaved again.
    window = dialog.window
    modes = [mode for mode, card in dialog.cards.items() if card.has_params]
    for mode in modes:
        assert dialog.save_mode(mode)
    assert window.save()
    for mode in modes:
        assert dialog.save_mode(mode)
        assert not window.dirty, mode


def test_changed_optimizer_marks_dirty_but_reload_does_not(dialog):
    window = dialog.window
    assert window.save()
    dialog._load_optimizer_from_project()
    assert not window.dirty
    combo = dialog.optimizer_combo
    different = next(i for i in range(combo.count()) if i != combo.currentIndex())
    combo.setCurrentIndex(different)
    assert window.dirty
    assert window.save()
    dialog._load_optimizer_from_project()
    assert not window.dirty
