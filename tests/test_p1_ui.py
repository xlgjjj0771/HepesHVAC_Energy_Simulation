"""P1 界面与组态逻辑测试（无显示环境）。"""

import os
import shutil
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtWidgets import QApplication, QGroupBox, QPushButton, QMessageBox  # noqa: E402

from app.domain import schema  # noqa: E402
from app.services import audit_export, engine_adapter, project_store  # noqa: E402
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


def test_window_loads_example(window):
    devices = window.project["devices"]
    assert len(devices) >= 12
    assert len(window.canvas.scene_.items()) == len(devices)
    assert window.control_page.assoc_table.rowCount() == len([d for d in devices if d["kind"] == "chiller"])


def test_all_one_to_one_audit_passes(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    project = project_store.open_project(target)
    for key in ("chiller_chw_pump_link", "chiller_cw_pump_link", "chiller_tower_link"):
        project["system"][key] = "一对一配套"
    project_store.save(project, target)
    audit_export.export(project, target)
    inspection = engine_adapter.audit(target)
    assert inspection["equipment_counts"] == {"主机": 3, "冷冻水泵": 3, "冷却水泵": 3, "冷却塔": 3}
    assert inspection["equipment_connections"] == {
        "paired_pump": "一对一配套", "paired_cw_pump": "一对一配套", "paired_tower": "一对一配套"}


def test_service_host_reassignment_and_delete(window, monkeypatch):
    window.assign_service_host("CHWP-02", "CH-01")
    chiller = window.find_device("CH-01")
    assert chiller["bindings"]["chwp"] == "CHWP-02"
    assert all((d.get("bindings") or {}).get("chwp") != "CHWP-01"
               for d in window.project["devices"] if d["kind"] == "chiller")

    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)
    window.delete_device("CHWP-02")
    assert window.find_device("CHWP-02") is None
    assert window.find_device("CH-01")["bindings"]["chwp"] is None


def test_common_header_device_cards_save_service_host_for_m2_and_m3(window, monkeypatch):
    from app.ui.device_dialog import LINK_KEYS, DeviceDialog

    chiller = window.find_device("CH-01")
    for binding, topology in LINK_KEYS.values():
        window.project["system"][topology] = "公共母管自由组合"
        chiller["bindings"][binding] = None

    def select_host(dialog):
        assert dialog.service_combo.isEnabled()
        dialog.service_combo.setCurrentIndex(dialog.service_combo.findData("CH-01"))
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(DeviceDialog, "exec", select_host)
    for device_id in ("CHWP-01", "CWP-01", "CT-01"):
        window.edit_device(device_id)
    assert window.save()
    saved = project_store.open_project(window.root)
    audit_export.export(saved, window.root)
    inspection = engine_adapter.audit(window.root)
    assert inspection["logical_bindings"]["CH-01"] == {
        "paired_pump": "CHWP-01", "paired_cw_pump": "CWP-01", "paired_tower": "CT-01",
    }
    for mode in ("M2", "M3"):
        assert not any("逻辑编组" in issue for issue in inspection["strategy_input_issues"][mode])


def test_new_project_roundtrip(tmp_path):
    project = project_store.create(tmp_path / "空工程", "空工程")
    # 命名规则：“工程名+project.json”
    assert schema.load(tmp_path / "空工程" / "空工程project.json")["project"]["name"] == "空工程"
    assert project["devices"] == []
    assert project["system"]["chiller_tower_link"] == "公共母管自由组合"


def test_chiller_dialog_fields_and_auto_flow(window):
    from PySide6.QtWidgets import QAbstractSpinBox

    from app.ui.device_dialog import DeviceDialog

    dialog = DeviceDialog(window.find_device("CH-01"), window.project, window)
    assert "冷冻水额定流量" in dialog.spins and "冷却水额定流量" in dialog.spins
    assert "冷冻水进水额定温度" in dialog.spins and "冷却水进水额定温度" in dialog.spins
    assert dialog.spins["额定制冷量"].suffix() == ""
    assert dialog.spins["额定制冷量"].buttonSymbols() == QAbstractSpinBox.NoButtons

    dialog.spins["额定制冷量"].setValue(800)
    dialog.spins["额定COP"].setValue(6.0)
    dialog.spins["冷冻水进水额定温度"].setValue(12)
    dialog.spins["用户模型工况冷冻水出水温度"].setValue(7)
    dialog.spins["冷却水进水额定温度"].setValue(30)
    dialog.spins["用户模型工况冷却水出水温度"].setValue(35)
    assert dialog.spins["冷冻水额定流量"].value() == round(800 * 0.863 / 5, 3)
    assert dialog.spins["冷却水额定流量"].value() == round(800 * (1 / 6.0 + 1) / 5 * 0.863, 3)
    assert dialog.spins["冷冻水额定流量"].isReadOnly()
    assert dialog.spins["冷却水额定流量"].isReadOnly()
    dialog.close()


@pytest.mark.parametrize(("kind", "left", "right", "flag"), [
    ("chiller", "额定制冷量", "最小负荷率", "是否变频冷水机组"),
    ("tower", "额定冷却水量", "冷却塔静扬程", "风机是否变频"),
])
def test_device_dialog_compact_parameter_columns(window, kind, left, right, flag):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QLabel
    from app.ui.device_dialog import DeviceDialog

    device = next(item for item in window.project["devices"] if item["kind"] == kind)
    dialog = DeviceDialog(device, window.project, window)
    try:
        dialog.show()
        QApplication.processEvents()
        left_box, right_box = dialog.spins[left], dialog.spins[right]
        left_pos = left_box.mapTo(dialog, QPoint())
        right_pos = right_box.mapTo(dialog, QPoint())
        assert right_pos.x() > left_pos.x()
        assert abs(right_pos.y() - left_pos.y()) <= 2
        assert dialog.flags[flag].mapTo(dialog, QPoint()).x() == right_pos.x()
        for spin in dialog.spins.values():
            assert spin.width() <= 110
            unit = spin.parentWidget().findChild(QLabel)
            if unit.text():
                assert unit.x() >= spin.x() + spin.width()
        assert dialog.standby.mapTo(dialog, QPoint()).y() > dialog.flags[flag].mapTo(dialog, QPoint()).y()
    finally:
        dialog.close()


def test_chiller_flow_limits_follow_rated_conditions_until_edited(window):
    from app.ui.device_dialog import DeviceDialog

    device = schema.new_device("chiller", "CH-99", window.find_device("CH-01")["category_path"])
    dialog = DeviceDialog(device, window.project, window)
    spins = dialog.spins
    spins["额定COP"].setValue(5)
    spins["额定制冷量"].setValue(500)
    assert spins["蒸发器最小流量"].value() == pytest.approx(34.52)
    assert spins["蒸发器最大流量"].value() == pytest.approx(103.56)
    assert spins["冷凝器最小流量"].value() == pytest.approx(41.424)
    assert spins["冷凝器最大流量"].value() == pytest.approx(124.272)
    spins["蒸发器最小流量"].setValue(42)
    spins["额定制冷量"].setValue(1000)
    assert spins["蒸发器最小流量"].value() == 42
    assert spins["蒸发器最大流量"].value() == pytest.approx(207.12)
    assert dialog.ok_button.isEnabled()
    dialog.ok_button.click()
    reopened = DeviceDialog(dialog.device, window.project, window)
    assert reopened.spins["蒸发器最小流量"].value() == 42
    assert reopened.spins["蒸发器最大流量"].value() == pytest.approx(207.12)
    assert not reopened.ok_button.isEnabled()
    reopened.close()


@pytest.mark.parametrize("kind", ["chw_pump", "cw_pump"])
def test_pump_flow_limits_follow_rated_flow_until_edited(window, kind):
    from app.ui.device_dialog import DeviceDialog

    device = schema.new_device(kind, schema.next_device_id(window.project, kind))
    dialog = DeviceDialog(device, window.project, window)
    dialog.spins["额定流量"].setValue(100)
    assert dialog.spins["工频最小流量"].value() == 30
    assert dialog.spins["工频最大流量"].value() == 130
    dialog.spins["工频最大流量"].setValue(140)
    dialog.spins["额定流量"].setValue(120)
    assert dialog.spins["工频最小流量"].value() == 36
    assert dialog.spins["工频最大流量"].value() == 140
    dialog.close()


def test_device_dialog_confirm_enabled_only_after_change(window):
    from PySide6.QtTest import QTest
    from app.ui.device_dialog import DeviceDialog

    dialog = DeviceDialog(window.find_device("CH-01"), window.project, window)
    spin = dialog.spins["最大负荷率"]
    original = spin.value()
    assert dialog.ok_button.text() == "确定"
    assert not dialog.ok_button.isEnabled()
    spin.lineEdit().selectAll()
    QTest.keyClicks(spin.lineEdit(), "95")
    assert spin.value() == original  # 输入尚未失焦或提交。
    assert dialog.ok_button.isEnabled()
    dialog.ok_button.click()
    assert dialog.device["params"]["最大负荷率"] == 95.0


def test_model_popup_keeps_open_on_group_click(app):
    """点击分组只展开/收起，弹层不能因此收起；点叶子才回填型号并关闭弹层。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QStandardItem, QStandardItemModel
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QTreeView

    from app.ui.device_dialog import ModelCombo

    combo = ModelCombo()
    tree = QTreeView(combo)
    combo.setView(tree)
    model = QStandardItemModel(combo)
    group = QStandardItem("分组")
    leaf = QStandardItem("型号A")
    leaf.setData({"model_name": "型号A"}, Qt.UserRole)
    group.appendRow(leaf)
    model.appendRow(group)
    combo.setModel(model)
    picked = []
    combo.model_picked.connect(lambda index: picked.append(index.data()))
    combo.show()
    combo.showPopup()
    QTest.qWait(20)

    rect = tree.visualRect(model.index(0, 0))
    QTest.mousePress(tree.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    QTest.mouseRelease(tree.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    QTest.qWait(20)
    assert tree.isVisible() and tree.isExpanded(model.index(0, 0))
    assert picked == []

    leaf_rect = tree.visualRect(model.index(0, 0, model.index(0, 0)))
    QTest.mousePress(tree.viewport(), Qt.LeftButton, Qt.NoModifier, leaf_rect.center())
    QTest.qWait(20)
    assert not tree.isVisible()
    assert picked == ["型号A"]
    combo.close()


def test_pump_vfd_off_forces_and_disables_motor(app, window):
    """水泵选择非变频时，专用变频电机自动为否并置灰；切回变频后恢复可编辑。"""
    from app.ui.device_dialog import DeviceDialog

    for pump_id in ("CHWP-01", "CWP-01"):
        pump = window.find_device(pump_id)
        pump["params"]["是否采用变频水泵"] = "否"
        pump["params"]["变频专用电机"] = "是"
        dialog = DeviceDialog(pump, window.project)
        assert dialog.flags["是否采用变频水泵"].currentText() == "否"
        motor = dialog.flags["变频专用电机"]
        assert motor.currentText() == "否"
        assert not motor.isEnabled()
        dialog.accept()
        assert dialog.device["params"]["变频专用电机"] == "否"
        dialog.close()

        pump["params"]["是否采用变频水泵"] = "是"
        pump["params"]["变频专用电机"] = "是"
        dialog = DeviceDialog(pump, window.project)
        vfd = dialog.flags["是否采用变频水泵"]
        motor = dialog.flags["变频专用电机"]
        assert motor.isEnabled()
        vfd.setCurrentText("否")
        assert motor.currentText() == "否" and not motor.isEnabled()
        vfd.setCurrentText("是")
        assert motor.isEnabled()
        dialog.close()


def test_system_dialog_auto_values(window):
    from app.ui.system_dialog import FIELDS, SystemDialog
    from app.ui.widgets import ReadOnlyValue

    dialog = SystemDialog(window.project)
    capacity = dialog.widgets["_capacity"]
    chw = dialog.widgets["chw_design_flow_m3h"]
    cw = dialog.widgets["cw_design_flow_m3h"]
    static_head = dialog.widgets["cw_static_head_m"]
    peak = dialog.widgets["design_peak_load_kw"]
    expected = schema.derived_system_values(window.project)
    assert isinstance(capacity, ReadOnlyValue) and capacity.isReadOnly()
    assert capacity.value() == pytest.approx(expected["capacity_kw"], abs=1e-6)
    assert chw.value() == pytest.approx(expected["chw_flow_m3h"], abs=1e-3)
    assert cw.value() == pytest.approx(expected["cw_flow_m3h"], abs=1e-3)
    assert isinstance(static_head, ReadOnlyValue) and static_head.isReadOnly()
    assert static_head.value() == pytest.approx(schema.tower_static_head(window.project), abs=1e-6)
    assert not isinstance(peak, ReadOnlyValue) and not peak.isReadOnly()
    # 未传 root 时读不到负荷文件，峰值回落到工程填写值
    assert peak.value() == pytest.approx(
        float(window.project["system"]["design_peak_load_kw"]), abs=1e-6)
    labels = [field[1] for _, fields in FIELDS for field in fields]
    assert "运行设备的总制冷量" in labels
    assert "峰值负荷" in labels and "设计峰值冷负荷" not in labels
    assert "水系统水阻" in labels and "水系统水阻与压差设计" not in labels
    assert "塔净水头" in labels
    assert "冷却水系统静扬程 H₀" not in labels
    assert "额定冷冻水流量" in labels and "额定冷却水流量" in labels
    assert "冷冻水最小温差" in labels and "冷却水最大温差" in labels
    dialog.close()


def test_system_dialog_confirm_enabled_only_after_change(window):
    from app.ui.system_dialog import SystemDialog

    dialog = SystemDialog(window.project)
    assert dialog.ok_button.text() == "确定"
    assert not dialog.ok_button.isEnabled()          # 未修改时不可按
    dialog.widgets["chw_supply_min_c"].setValue(
        float(window.project["system"]["chw_supply_min_c"]) + 0.5)
    assert dialog.ok_button.isEnabled()              # 参数变化后恢复可按下
    dialog.close()


def test_system_dialog_peak_load_auto_writes_back(app, tmp_path):
    from app.ui.system_dialog import SystemDialog

    project = schema.blank_project("峰值工程")
    directory = tmp_path / "input" / "Cooling Load"
    directory.mkdir(parents=True)
    target = directory / "建筑负荷.csv"
    with target.open("w", encoding="utf-8-sig", newline="") as stream:
        import csv
        from app.services import load_service

        writer = csv.writer(stream)
        writer.writerow(load_service.HEADERS)
        for hour in range(24):
            writer.writerow([1, 1, hour, 100.0 + hour, "", 30.0, 25.0])
    project["load"] = {"source": "import", "file": target.name}

    dialog = SystemDialog(project, tmp_path)
    peak = dialog.widgets["design_peak_load_kw"]
    assert not peak.isReadOnly()
    assert peak.value() == pytest.approx(123.0, abs=1e-6)   # 自动读取负荷表峰值
    dialog.accept()
    assert project["system"]["design_peak_load_kw"] == pytest.approx(123.0, abs=1e-6)
    assert project["system"]["design_peak_source"] == "auto"
    dialog.close()

    # 手工填写优先：改写后不再被负荷表峰值覆盖
    manual = SystemDialog(project, tmp_path)
    manual.widgets["design_peak_load_kw"].setValue(150.0)
    manual.accept()
    assert project["system"]["design_peak_load_kw"] == pytest.approx(150.0, abs=1e-6)
    assert project["system"]["design_peak_source"] == "manual"
    manual.close()
    reopened = SystemDialog(project, tmp_path)
    assert reopened.widgets["design_peak_load_kw"].value() == pytest.approx(150.0, abs=1e-6)
    reopened.close()

    # 写回自动值即恢复自动来源
    back = SystemDialog(project, tmp_path)
    back.widgets["design_peak_load_kw"].setValue(123.0)
    back.accept()
    assert project["system"]["design_peak_source"] == "auto"
    back.close()

    # 无负荷文件：保留工程填写值，且保存校验允许 0。
    empty_project = schema.blank_project("空负荷工程")
    empty_dialog = SystemDialog(empty_project, tmp_path)
    assert empty_dialog.widgets["design_peak_load_kw"].value() == 0.0
    assert not empty_dialog.widgets["design_peak_load_kw"].text().strip()
    empty_dialog.widgets["design_peak_load_kw"].setValue(0.0)
    empty_dialog.accept()
    assert empty_project["system"]["design_peak_load_kw"] == 0.0
    schema.save(tmp_path / "空负荷工程" / "project.json", empty_project)
    empty_dialog.close()


def test_building_load_peak_handles_missing_and_errors(tmp_path):
    from app.services import load_service

    directory = tmp_path / "Cooling Load"
    directory.mkdir()
    assert load_service.building_load_peak(directory / "缺失.csv") == 0.0

    unreadable = directory / "无表头.csv"
    unreadable.write_text("\n\n", encoding="utf-8")
    assert load_service.building_load_peak(unreadable) == 0.0


def test_system_auto_values_refresh_without_reopening(app, tmp_path):
    """新增设备与更换负荷文件后，主界面“系统参数”栏自动值需就地刷新（无需重开工程）。"""
    import copy
    import csv

    from app.services import load_service

    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    try:
        capacity = window.system_widgets["_capacity"].value()
        chiller = next(d for d in window.project["devices"] if d["kind"] == "chiller")
        window.project["devices"].append({**copy.deepcopy(chiller), "id": "CH-99"})
        window.mark_dirty()
        assert window.system_widgets["_capacity"].value() == pytest.approx(
            capacity + float(chiller["params"]["额定制冷量"]), abs=1e-3)

        load_file = target / "input" / "Cooling Load" / "回归峰值.csv"
        with load_file.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(load_service.HEADERS)
            for hour in range(24):
                writer.writerow([1, 1, hour, 300.0, "", 30.0, 25.0])
        window.project["load"] = {"source": "import", "file": load_file.name}
        window.mark_dirty()
        assert window.system_widgets["design_peak_load_kw"].value() == pytest.approx(300.0, abs=1e-6)

        # 手工填写后，刷新不再覆盖工程值
        window.project["system"]["design_peak_source"] = "manual"
        window.project["system"]["design_peak_load_kw"] = 450.0
        window.mark_dirty()
        assert window.system_widgets["design_peak_load_kw"].value() == pytest.approx(450.0, abs=1e-6)
        assert window.project["system"]["design_peak_load_kw"] == pytest.approx(450.0, abs=1e-6)
    finally:
        window.dirty = False
        window.close()


def test_system_group_confirm_saves_project_file(app, tmp_path):
    """设计栏“确定”后直接写入工程 JSON，无需另点“保存工程”。"""
    target = tmp_path / "确认落盘"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    try:
        window.system_widgets["design_peak_load_kw"].setValue(1500.0)
        design = next(box for box in window.system_form_host.findChildren(QGroupBox)
                      if box.title() == "设计")
        next(btn for btn in design.findChildren(QPushButton) if btn.text() == "确定").click()
        saved = project_store.open_project(target)
        assert saved["system"]["design_peak_load_kw"] == pytest.approx(1500.0)
        assert saved["system"]["design_peak_source"] == "manual"
        assert window.dirty is False
    finally:
        window.dirty = False
        window.close()


def test_tower_static_head_drives_system_h0(window):
    from app.ui.device_dialog import DeviceDialog

    towers = [d for d in window.project["devices"] if d["kind"] == "tower"]
    dialog = DeviceDialog(towers[0], window.project, window)
    assert "冷却塔静扬程" in dialog.spins
    assert dialog.spins["冷却塔静扬程"].suffix() == ""
    dialog.close()

    system = window.project["system"]
    migrated = system["cw_static_head_m"]
    assert migrated == pytest.approx(schema.tower_static_head(window.project), abs=1e-6)
    assert all(t["params"]["冷却塔静扬程"] == pytest.approx(migrated, abs=1e-6) for t in towers)
    towers[0]["params"]["冷却塔静扬程"] = 9
    towers[1]["params"]["冷却塔静扬程"] = 4
    schema.normalize(window.project)
    assert system["cw_static_head_m"] == pytest.approx(9, abs=1e-6)


def test_qt_standard_buttons_are_chinese(app):
    from PySide6.QtWidgets import QMessageBox

    from app.main import _install_chinese

    _install_chinese(app)
    box = QMessageBox(QMessageBox.Question, "标题", "内容", QMessageBox.Yes | QMessageBox.No)
    assert "是" in box.button(QMessageBox.Yes).text()
    assert "否" in box.button(QMessageBox.No).text()


def test_qt_dialog_chinese_fallback_without_catalog(app, monkeypatch, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QFileDialog, QLabel
    from app.ui import qt_chinese

    monkeypatch.setattr(qt_chinese, "QLibraryInfo", type("MissingTranslations", (), {
        "TranslationsPath": 0, "path": staticmethod(lambda _path: str(tmp_path)),
    }))
    qt_chinese.install_chinese(app)
    box = QMessageBox(QMessageBox.Question, "标题", "内容",
                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
    box.setDetailedText("详细内容")
    labels = {button.text() for button in box.buttons()}
    assert {"保存", "不保存", "取消", "显示详情…"} <= labels
    assert not app.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    dialog = QFileDialog()
    dialog.setOption(QFileDialog.DontUseNativeDialog)
    assert "文件名：" in {label.text() for label in dialog.findChildren(QLabel)}


def test_raw_diagnostics_are_localized_before_popup(window, monkeypatch):
    from app.ui.localization import chinese_message

    messages = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _parent, _title, text: messages.append(text))
    window._audit_fail("Design flows must be positive finite numbers")
    assert messages == ["设计流量必须为大于零的有限数值"]
    assert chinese_message("无法读取文件 Cooling Load.xlsx：File is not a zip file") == (
        "无法读取文件 Cooling Load.xlsx：文件不是有效的压缩格式，可能已损坏")
    assert chinese_message("Unknown diagnostic from an external library") == (
        "操作未能完成，请检查相关输入或文件后重试。")

    monkeypatch.setattr(QMessageBox, "exec", lambda box: messages.append(box.detailedText()))
    window._audit_ok({"summary": {
        "equipment_counts": {"主机": 1}, "grades": {"C": ["CH-01"]},
        "connections": {"paired_pump": "一对一配套"}, "load_rows": 10,
        "load_discontinuities": [{"from_row": 2, "to_row": 3, "elapsed_hours": 2.}],
        "review_required": False, "issues": {"M2": ["M2控制策略的cw_delta_c缺失"]},
    }})
    assert "主机—冷冻水泵为一对一配套" in messages[-1]
    assert "第 2 至 3 行相隔 2 小时" in messages[-1]
    assert "M2控制策略的冷却水温差缺失" in messages[-1]


def test_typing_replaces_value_and_commits_on_accept(window):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from app.ui.device_dialog import DeviceDialog

    dialog = DeviceDialog(window.find_device("CH-01"), window.project, window)
    dialog.show()
    app = QApplication.instance()
    app.processEvents()
    spin = dialog.spins["额定制冷量"]
    QTest.mouseClick(spin, Qt.LeftButton, Qt.NoModifier, QPoint(spin.width() // 2, spin.height() // 2))
    app.processEvents()
    QTest.keyClicks(spin, "812.5")
    dialog.accept()
    assert dialog.device["params"]["额定制冷量"] == 812.5


def test_number_box_click_anywhere_selects_all(window):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from app.ui.device_dialog import DeviceDialog

    dialog = DeviceDialog(window.find_device("CH-01"), window.project, window)
    dialog.show()
    app = QApplication.instance()
    app.processEvents()
    spin = dialog.spins["额定COP"]
    edit = spin.lineEdit()
    for x in (2, edit.width() // 2, edit.width() - 2):
        QTest.mouseClick(edit, Qt.LeftButton, Qt.NoModifier, QPoint(x, edit.height() // 2))
        app.processEvents()
        assert edit.selectedText() == edit.text(), f"点击 x={x} 未全选"
    QTest.keyClicks(edit, "6.5")
    dialog.accept()
    assert dialog.device["params"]["额定COP"] == 6.5


def test_number_box_keeps_editable_width_with_app_style(app):
    from app.main import STYLE
    from app.ui.widgets import NumberBox

    app.setStyleSheet(STYLE)
    box = NumberBox()
    box.setRange(0, 1e9)
    box.setDecimals(3)
    box.setValue(705)
    box.resize(266, 28)
    box.show()
    app.processEvents()
    assert box.lineEdit().width() > 100, "全局样式把数值框内部编辑区压扁了"
    box.close()
    box.deleteLater()
    app.setStyleSheet("")


def test_water_resistance_panel_matches_system(window):
    system = window.project["system"]
    total = schema.water_resistance_total(system)
    assert window.resistance_total.value() == pytest.approx(total, abs=1e-6)
    assert window.resistance_total.isReadOnly()
    assert window.setpoint_kind.currentText() == system["pressure_setpoint_kind"]
    assert window.setpoint_value.value() == pytest.approx(system["pressure_setpoint_m"], abs=1e-6)
    assert window.setpoint_value.isReadOnly() is False


def test_resistance_edits_update_setpoint_and_engine_inputs(window):
    system = window.project["system"]
    committed_head = system["chw_design_head_m"]
    window.resistance_inputs["terminal_resistance_m"].setValue(12)
    window.resistance_inputs["network_resistance_m"].setValue(5)
    window.resistance_inputs["plant_resistance_m"].setValue(10)
    assert window.resistance_total.value() == pytest.approx(27, abs=1e-6)
    assert window.setpoint_value.value() == pytest.approx(12, abs=1e-6)

    window.setpoint_kind.setCurrentText("机房供、回水集管间")
    assert window.setpoint_value.value() == pytest.approx(17, abs=1e-6)

    window.setpoint_value.setValue(20)
    assert system["chw_design_head_m"] == pytest.approx(committed_head, abs=1e-6)

    window.hydraulic_save.click()
    assert schema.water_resistance_total(system) == pytest.approx(27, abs=1e-6)
    assert system["pressure_setpoint_m"] == pytest.approx(20, abs=1e-6)
    assert system["chw_design_head_m"] == pytest.approx(27, abs=1e-6)
    assert system["chw_pressure_setpoint_kpa"] == pytest.approx(20 * 9.80665, abs=1e-3)


def test_resistance_cancel_restores_committed_values(window):
    system = window.project["system"]
    original = dict(system)
    window.resistance_inputs["terminal_resistance_m"].setValue(original["terminal_resistance_m"] + 3)
    window.setpoint_value.setValue(original["pressure_setpoint_m"] + 2)
    window.hydraulic_cancel.click()
    assert window.resistance_inputs["terminal_resistance_m"].value() == pytest.approx(
        original["terminal_resistance_m"], abs=1e-6)
    assert window.setpoint_value.value() == pytest.approx(original["pressure_setpoint_m"], abs=1e-6)
    assert system["terminal_resistance_m"] == pytest.approx(original["terminal_resistance_m"], abs=1e-6)
    assert system["chw_design_head_m"] == pytest.approx(original["chw_design_head_m"], abs=1e-6)


def test_terminal_device_added_without_dialog(window):
    for device in [d for d in window.project["devices"] if d["kind"] == "terminal"]:
        window.project["devices"].remove(device)
        window.project["ui"]["canvas"].pop(device["id"], None)
    window.refresh()
    before = len(window.project["devices"])
    window.add_device_at("terminal", "", 120, 90)
    terminal = next(d for d in window.project["devices"] if d["kind"] == "terminal")
    assert terminal["id"] == "LOAD-01"
    assert window.project["ui"]["canvas"]["LOAD-01"] == [120, 90]
    assert len(window.canvas.scene_.items()) == before + 1
    schema.validate(window.project, strict=False)

    from app.services import audit_export
    workbook = audit_export.export(window.project, EXAMPLE)
    from openpyxl import load_workbook
    book = load_workbook(workbook)
    kinds = {book["设备配置"].cell(row=row, column=1).value
             for row in range(5, book["设备配置"].max_row + 1)}
    assert "末端冷负荷" not in kinds
    book.close()


def test_device_tree_collapsed_by_default(window):
    assert window.tree.topLevelItemCount() > 0
    for index in range(window.tree.topLevelItemCount()):
        assert not window.tree.topLevelItem(index).isExpanded()


@pytest.mark.parametrize(("speed", "expected"), [("定频", "否"), ("变频", "是")])
def test_device_tree_chiller_defaults_match_selected_speed(window, speed, expected):
    from app.ui.device_dialog import DeviceDialog

    water_cooled = window.tree.topLevelItem(0).child(0)
    branch = next(water_cooled.child(i) for i in range(water_cooled.childCount())
                  if water_cooled.child(i).text(0) == speed)
    window.tree.itemDoubleClicked.emit(branch.child(0), 0)
    device = window.project["devices"][-1]
    assert device["category_path"] == f"水冷|{speed}|螺杆"
    dialog = DeviceDialog(device, window.project, window)
    try:
        assert dialog.flags["是否变频冷水机组"].currentText() == expected
        assert device["params"]["是否变频冷水机组"] == expected
        assert not dialog.ok_button.isEnabled()
    finally:
        dialog.close()


def test_canvas_menu_commands_by_device_kind():
    from app.ui.canvas import LOAD_COMMANDS, PERFORMANCE_COMMANDS

    assert [label for _, label in PERFORMANCE_COMMANDS] == ["下载性能模板", "导入设备性能表",
                                                            "导出设备性能"]
    assert [label for _, label in LOAD_COMMANDS] == ["生成测试负荷", "下载负荷模板", "导入建筑负荷",
                                                    "导出目前建筑负荷"]


def test_add_device_without_dialog(window, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from app.ui.device_dialog import DeviceDialog

    monkeypatch.setattr(DeviceDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    count = len(window.project["devices"])
    window.add_device_at("chiller", "水冷|变频|螺杆", 420, 200)
    assert len(window.project["devices"]) == count + 1
    assert len(window.canvas.scene_.items()) == count + 1
    assert window.find_device("CH-04") is not None


def test_add_device_rejects_non_calculable_category(window, monkeypatch):
    """风冷/蒸发冷/水地源机组不得加入画布，仅提示。"""
    from app.ui import main_window as module

    warned = []
    monkeypatch.setattr(module.QMessageBox, "information",
                        lambda *args, **kwargs: warned.append(args))
    count = len(window.project["devices"])
    for path in ("风冷|变频|螺杆", "蒸发冷|定频|离心", "水地源|变频|悬浮"):
        window.add_device_at("chiller", path, 420, 200)
    assert len(window.project["devices"]) == count
    assert len(warned) == 3


def test_resistance_panel_moved_up_50px(app, window):
    """V0.3.6 上移 200 px 调整为仅上移 50 px（即相对原位置上移量减 150 px）。"""
    window.show()
    app.processEvents()
    app.processEvents()
    resistance_top = window.resistance_box.mapTo(
        window, window.resistance_box.rect().topLeft()).y()
    audit_top = window.audit_box.mapTo(window, window.audit_box.rect().topLeft()).y()
    assert resistance_top < audit_top
    left_panel = window.resistance_box.parentWidget()
    panel_bottom = left_panel.mapTo(window, left_panel.rect().bottomLeft()).y()
    resistance_bottom = window.resistance_box.mapTo(
        window, window.resistance_box.rect().bottomLeft()).y()
    assert panel_bottom - resistance_bottom >= 50


def test_import_performance_and_csv_load(app, tmp_path, monkeypatch):
    from openpyxl import Workbook, load_workbook

    from PySide6.QtWidgets import QFileDialog, QMessageBox

    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: QMessageBox.Ok)
    # 校验失败会弹模态警告，测试中无人工点击，故打桩为直接失败以免挂起。
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *args, **kwargs: pytest.fail(f"不应弹出警告：{args[1:]}"))
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)
    target = tmp_path / "导入工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    try:
        performance = tmp_path / "自定义机组性能.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.append(["型号名称", "冷冻水出水温度(℃)", "冷却水进水温度(℃)", "冷却水出水温度(℃)",
                      "部分负荷率(%)", "COP(能效比)"])
        sheet.append(["自定义机组", 7, 30, 35, 100, 5.5])
        sheet.append(["自定义机组", 7, 30, 35, 50, 5.8])
        book.save(performance)
        book.close()
        monkeypatch.setattr(QFileDialog, "getOpenFileName",
                            lambda *args, **kwargs: (str(performance), "性能表 (*.xlsx *.csv)"))
        chiller = window.find_device("CH-01")
        window._import_performance(chiller)
        assert chiller["performance"]["source"] == "import"
        assert chiller["performance"]["file"] == performance.name
        assert (target / "input" / "Equipment Specification Sheet" / performance.name).is_file()

        load_csv = tmp_path / "负荷.csv"
        load_csv.write_text("月,日,时,冷负荷,湿球温度\n7,1,9,800.5,26.5\n", encoding="utf-8-sig")
        monkeypatch.setattr(QFileDialog, "getOpenFileName",
                            lambda *args, **kwargs: (str(load_csv), "负荷文件 (*.xlsx *.csv)"))
        window._import_load()
        assert window.project["load"]["file"] == "负荷.xlsx"
        converted = load_workbook(target / "input" / "Cooling Load" / "负荷.xlsx")
        values = list(converted.active.values)
        converted.close()
        assert values[0][:3] == ("月", "日", "时")
        assert values[1] == (7, 1, 9, 800.5, 26.5)
    finally:
        window.dirty = False
        window.close()


def test_load_generator_dialog_defaults(app, window, tmp_path, monkeypatch):
    from app.services import load_service
    from app.ui.load_dialog import LoadGeneratorDialog

    dialog = LoadGeneratorDialog(window.project, tmp_path)
    assert dialog.year == load_service.catalog()["year"]
    assert dialog.province.count() > 0 and dialog.city.count() > 0
    assert dialog.building.count() > 0
    assert not hasattr(dialog, "area")
    assert not dialog.all_day.isChecked()
    assert dialog.on_hour.isEnabled() and dialog.off_hour.isEnabled()
    assert dialog.on_hour.value() == 8 and dialog.off_hour.value() == 18
    assert dialog.weekend_off.isChecked()
    assert dialog.start.date().toPython().isoformat() == f"{dialog.year}-04-01"
    assert dialog.end.date().toPython().isoformat() == f"{dialog.year}-10-31"

    def generate(parent, title, operation, workspace, **settings):
        workspace = Path(workspace)
        assert workspace.parent == tmp_path and operation == "generate_load"
        assert settings["start_date"] == f"{dialog.year}-04-01"
        assert settings["end_date"] == f"{dialog.year}-10-31"
        assert (settings["operating_start"], settings["operating_end"]) == (8, 18)
        assert settings["weekend_off"] is True
        generated = workspace / "测试负荷.csv"
        generated.touch()
        return {"path": str(generated), "summary": {}, "stats": {}, "params": settings}

    monkeypatch.setattr("app.ui.load_dialog.run_file_task", generate)
    dialog.accept()
    assert dialog.result["params"]["weekend_off"] is True
    dialog.all_day.setChecked(True)
    assert not dialog.on_hour.isEnabled() and not dialog.off_hour.isEnabled()
    assert dialog.on_hour.value() == 0 and dialog.off_hour.value() == 23
    dialog.close()


def test_terminal_actions_dialog_and_tree_label(app, window):
    from PySide6.QtWidgets import QPushButton

    from app.ui.load_dialog import TerminalActionsDialog

    dialog = TerminalActionsDialog()
    labels = [button.text() for button in dialog.findChildren(QPushButton)]
    for expected in ("生成测试负荷", "下载负荷模板", "导入建筑负荷"):
        assert expected in labels
    dialog.close()

    titles = [window.tree.topLevelItem(index).text(0)
              for index in range(window.tree.topLevelItemCount())]
    assert "末端负荷" in titles and "末端冷负荷" not in titles


def test_export_generated_load(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    source = tmp_path / "测试负荷_2026全年.csv"
    source.write_bytes(b"load-bytes")
    target = tmp_path / "导出" / "测试负荷导出.csv"
    target.parent.mkdir()
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args, **kwargs: (str(target), "CSV 文件 (*.csv)"))
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: QMessageBox.Ok)
    window._export_load(source)
    assert target.read_bytes() == b"load-bytes"


def test_export_current_building_load(window, tmp_path, monkeypatch):
    """末端负荷卡片右键“导出目前建筑负荷”：导出当前活动负荷文件并保留 Excel 格式。"""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    load_id = next(d["id"] for d in window.project["devices"] if d["kind"] == "terminal")
    source = Path(window.root) / "input" / "Cooling Load" / window.project["load"]["file"]
    target = tmp_path / "导出" / source.name
    target.parent.mkdir()
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args, **kwargs: (str(target), "Excel 工作簿 (*.xlsx)"))
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: QMessageBox.Ok)
    window.canvas_command(load_id, "export_load")
    assert target.suffix == ".xlsx"
    assert target.read_bytes() == source.read_bytes()


def test_generated_load_is_valid_and_auditable(app, tmp_path):
    from datetime import date

    from app.services import load_service

    year = date.today().year
    assert load_service.catalog()["year"] == year
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    load_dir = target / "input" / "Cooling Load"
    short, summary, stats, params = load_service.generate(
        load_dir, province="广西", city="南宁", building="展览会场",
        indoor_t=26, indoor_rh=50, peak_kw=750, start_date=date(year, 6, 18),
        end_date=date(year, 6, 20), operating_start=9, operating_end=18)
    assert stats["rows"] == 72 and stats["gaps"] == 0
    assert load_service._records(short)[0][1].year == year
    assert 0 < summary["含开机增项的区间峰值(kW)"] <= 750.01
    assert params["operating_start"] == 9

    import csv as csv_module

    with short.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv_module.reader(stream))
    assert rows[0] == list(load_service.HEADERS)
    assert len(rows) == 73 and len(rows[0]) == 7
    assert rows[1][:3] == ["6", "18", "0"] and rows[1][4] == ""
    assert all(float(rows[1][index]) for index in (5, 6))

    project = project_store.open_project(target)
    project["load"] = {"source": "generated", "file": short.name,
                       "generated_at": "", "active": True}
    project_store.save(project, target)
    audit_export.export(project, target)
    summary_short = engine_adapter.summarize(engine_adapter.audit(target))
    assert summary_short["load_rows"] == 72
    assert summary_short["load_discontinuities"] == []

    full, _, full_stats, _ = load_service.generate(
        load_dir, province="广西", city="南宁", building="展览会场",
        indoor_t=26, indoor_rh=50, peak_kw=750, start_date=date(year, 1, 1),
        end_date=date(year, 12, 31))
    expected_hours = (date(year + 1, 1, 1) - date(year, 1, 1)).days * 24
    assert full_stats["rows"] == expected_hours and full_stats["gaps"] == 0
    project["load"] = {"source": "generated", "file": full.name,
                       "generated_at": "", "active": True}
    project_store.save(project, target)
    audit_export.export(project, target)
    summary_full = engine_adapter.summarize(engine_adapter.audit(target))
    assert summary_full["load_rows"] == expected_hours
    assert summary_full["load_discontinuities"] == []


def test_generated_load_before_april_follows_temperature_and_schedule(tmp_path):
    from datetime import date
    from app.services import load_service

    year = load_service.catalog()["year"]
    import csv

    path, summary, stats, _ = load_service.generate(
        tmp_path, province="广西", city="南宁", building="展览会场",
        indoor_t=26, indoor_rh=50, peak_kw=750,
        start_date=date(year, 1, 19), end_date=date(year, 1, 20),
        operating_start=8, operating_end=18)
    assert stats["rows"] == 48
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        next(reader)
        positive = [(int(day), int(hour)) for _, day, hour, load, *_ in reader if float(load) > 0]
    assert positive
    assert all(day == 19 and 8 <= hour < 18 for day, hour in positive)
    assert summary["未满足连续4小时判据天数(d)"] == 1


def test_load_validation_rejects_bad_rows(tmp_path):
    from datetime import datetime

    from openpyxl import Workbook

    from app.services import load_service

    def workbook(name, rows):
        book = Workbook()
        sheet = book.active
        sheet.append(("时间", "冷负荷(kW)", "湿球温度(℃)"))
        for row in rows:
            sheet.append(row)
        path = tmp_path / name
        book.save(path)
        book.close()
        return path

    duplicate = workbook("dup.xlsx", [(datetime(2026, 6, 1, 1), 100, 25),
                                      (datetime(2026, 6, 1, 1), 100, 25)])
    with pytest.raises(load_service.LoadError, match="重复或倒序"):
        load_service.validate(duplicate)
    negative = workbook("neg.xlsx", [(datetime(2026, 6, 1, 1), -1, 25)])
    with pytest.raises(load_service.LoadError, match="冷负荷"):
        load_service.validate(negative)
    bad_wet = workbook("wet.xlsx", [(datetime(2026, 6, 1, 1), 100, 90)])
    with pytest.raises(load_service.LoadError, match="湿球温度"):
        load_service.validate(bad_wet)
    gapped = workbook("gap.xlsx", [(datetime(2026, 6, 1, 1), 100, 25),
                                   (datetime(2026, 6, 1, 3), 100, 25)])
    assert load_service.validate(gapped)["gaps"] == 1


def test_load_validation_handles_short_csv_rows_and_corrupt_workbook(tmp_path):
    from app.services import load_service

    csv = tmp_path / "负荷.csv"
    header = "时间,冷负荷,湿球温度,干球温度\n"
    csv.write_text(header + "2026-06-01T00:00:00,100\n", encoding="utf-8")
    with pytest.raises(load_service.LoadError, match="第2行缺少"):
        load_service.validate(csv)

    csv.write_text(header + "2026-06-01T00:00:00,100,25\n", encoding="utf-8")
    assert load_service.validate(csv)["rows"] == 1

    corrupt = tmp_path / "损坏.xlsx"
    corrupt.write_bytes(b"invalid workbook")
    with pytest.raises(load_service.LoadError, match="无法读取冷负荷文件"):
        load_service.validate(corrupt)


def test_load_preview_panel_renders_active_load(app):
    from datetime import datetime, timedelta

    from app.ui.load_preview import LoadPreviewPanel

    times = [datetime(2026, 6, 18) + timedelta(hours=index) for index in range(24)]
    profile = {"rows": 24, "points": 24, "dry_violations": 0,
               "curves": {"cooling": {"time": times, "values": [index * 10.0 for index in range(24)]},
                          "wet": {"time": times, "values": [20.0 + index * 0.1 for index in range(24)]},
                          "dry": {"time": times, "values": [25.0 + index * 0.1 for index in range(24)]}}}
    panel = LoadPreviewPanel()
    panel.set_profile("负荷.xlsx", "generated", {"rows": 24, "zero_rows": 0, "gaps": 0}, profile)
    assert "数据源：测试负荷生成｜负荷.xlsx" in panel.summary_label.text()
    assert "干球温度" in panel.summary_label.text()
    assert len(panel.chart_view.chart().series()) == 3
    assert panel.chart_view.height() == 200
    panel.clear()
    assert panel.summary_label.text().startswith("尚未设置负荷")


def test_generate_load_confirm_and_cancel(app, tmp_path, monkeypatch):
    from datetime import date

    from PySide6.QtWidgets import QDialog

    from app.services import load_service
    from app.ui import main_window as mw

    year = date.today().year
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    load_dir = target / "input" / "Cooling Load"

    def generate(directory, peak_kw):
        return load_service.generate(
            directory, province="广西", city="南宁", building="展览会场",
            indoor_t=26, indoor_rh=50, peak_kw=peak_kw, start_date=date(year, 6, 18),
            end_date=date(year, 6, 20), operating_start=9, operating_end=18)

    class FakeGeneratorDialog:
        peak_kw = 750

        def __init__(self, project, directory, parent):
            path, summary, stats, params = generate(directory, self.peak_kw)
            self.result = {"path": path, "summary": summary, "stats": stats, "params": params}

        def exec(self):
            return QDialog.DialogCode.Accepted

    class FakeResultDialog:
        answer = QDialog.DialogCode.Rejected

        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return FakeResultDialog.answer

    monkeypatch.setattr(mw, "LoadGeneratorDialog", FakeGeneratorDialog)
    monkeypatch.setattr(mw, "LoadResultDialog", FakeResultDialog)

    before = dict(window.project["load"])
    window._generate_load()
    assert not list(load_dir.glob(f"测试负荷_{year}0618-{year}0620*.csv"))
    assert window.project["load"] == before

    FakeResultDialog.answer = QDialog.DialogCode.Accepted
    saved_before = project_store.open_project(target)
    window._generate_load()
    path = load_dir / window.project["load"]["file"]
    assert path.name.startswith(f"测试负荷_{year}0618-{year}0620")
    original = path.read_bytes()
    assert "数据源：测试负荷生成" in window.load_preview.summary_label.text()
    assert window.dirty
    assert project_store.open_project(target)["load"] == saved_before["load"]
    assert window.save()
    assert project_store.open_project(target)["load"]["file"] == path.name

    FakeGeneratorDialog.peak_kw = 1000
    FakeResultDialog.answer = QDialog.DialogCode.Rejected
    window._generate_load()
    assert window.project["load"]["file"] == path.name
    assert window.project["load"]["params"]["peak_kw"] == 750
    assert path.read_bytes() == original
    window.dirty = False
    window.close()


def test_canvas_accepts_tree_drop(app):
    import json

    from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
    from PySide6.QtGui import QDropEvent

    from app.ui.canvas import DeviceCanvas
    from app.ui.device_tree import DEVICE_MIME

    captured = {}
    canvas = DeviceCanvas(lambda *_: None, lambda *_: None,
                          lambda kind, path, x, y: captured.update(kind=kind, path=path, x=x, y=y))
    mime = QMimeData()
    mime.setData(DEVICE_MIME, json.dumps({"kind": "chiller", "category_path": "水冷|变频|螺杆"}).encode())
    event = QDropEvent(QPointF(200, 160), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    point = canvas.mapToScene(QPoint(200, 160))
    canvas.dropEvent(event)
    assert captured["kind"] == "chiller"
    assert captured["path"] == "水冷|变频|螺杆"
    assert captured["x"] == point.x() - 90 and captured["y"] == point.y() - 46
    canvas.deleteLater()


def test_canvas_auto_connect_and_clear(app):
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QGraphicsEllipseItem, QGraphicsPathItem
    from app.ui.control_mode_dialog import MODE_CARD_COLORS
    from app.ui.canvas import (CHW_LINK_COLORS, CW_LINK_COLORS, DeviceCanvas,
                               DeviceItem, LAYOUT_COLUMN_GAP, LAYOUT_ROW_GAP,
                               LINK_LINE_GAP)

    project = schema.blank_project("连线测试", 1000)
    chiller = schema.new_device("chiller", "CH-1")
    terminal = schema.new_device("terminal", "L-1")
    pump = schema.new_device("chw_pump", "P-1")
    cw_pump = schema.new_device("cw_pump", "CP-1")
    tower = schema.new_device("tower", "T-1")
    chiller["bindings"] = {"chwp": "P-1", "cwp": "CP-1", "ct": "T-1"}
    project["devices"] = [terminal, chiller, pump, cw_pump, tower]
    project["system"]["chiller_chw_pump_link"] = "一对一配套"
    project["system"]["chiller_tower_link"] = "公共母管自由组合"
    canvas = DeviceCanvas(None, None)
    canvas.reload(project)
    assert not canvas._links

    canvas.auto_connect()
    assert (LAYOUT_COLUMN_GAP, LAYOUT_ROW_GAP) == (135, 45)
    cards = {item.device["kind"]: item for item in canvas.scene_.items()
             if isinstance(item, DeviceItem)}
    assert cards["chiller"].pos().x() - cards["chw_pump"].pos().x() == DeviceItem.WIDTH + 135
    assert project["ui"]["show_canvas_links"] is True
    assert LINK_LINE_GAP == 12
    assert all(color in MODE_CARD_COLORS for color in CHW_LINK_COLORS + CW_LINK_COLORS)
    assert len(canvas._links) == 16  # 两组双节点、六组双线
    nodes = [item for item in canvas._links if isinstance(item, QGraphicsEllipseItem)]
    assert len(nodes) == 4
    for index, (original, shifted) in enumerate(zip(nodes[::2], nodes[1::2])):
        colors = CHW_LINK_COLORS if index == 0 else CW_LINK_COLORS
        assert original.pen().color().name() == colors[0]
        assert shifted.pen().color().name() == colors[1]
        assert original.rect().width() == shifted.rect().width() == 6
        assert shifted.rect().x() - original.rect().x() == LINK_LINE_GAP
        assert shifted.rect().y() - original.rect().y() == LINK_LINE_GAP
    lines = [item for item in canvas._links if isinstance(item, QGraphicsPathItem)]
    for index, (original, shifted) in enumerate(zip(lines[::2], lines[1::2])):
        colors = CHW_LINK_COLORS if index < 3 else CW_LINK_COLORS
        assert original.pen().widthF() == shifted.pen().widthF() == 1
        assert original.pen().color().name() == colors[0]
        assert shifted.pen().color().name() == colors[1]
        first, second = original.path(), shifted.path()
        assert second.elementAt(0).y - first.elementAt(0).y == LINK_LINE_GAP
        direction = 1 if first.elementAt(first.elementCount() - 1).x >= first.elementAt(0).x else -1
        assert second.elementAt(1).x - first.elementAt(1).x == direction * LINK_LINE_GAP
        for path in (first, second):
            for index in range(1, path.elementCount()):
                a, b = path.elementAt(index - 1), path.elementAt(index)
                assert a.x == b.x or a.y == b.y
    project["system"]["chiller_tower_link"] = "一对一配套"
    canvas.reload(project)
    assert len(canvas._links) == 12  # 冷却水泵连接冷却塔，不画主机直连冷却塔
    project["system"]["chiller_tower_link"] = "公共母管自由组合"
    canvas.reload(project)
    card = next(item for item in canvas.scene_.items()
                if isinstance(item, DeviceItem) and item.device["id"] == "T-1")
    card.setPos(QPointF(800, 150))
    assert len(canvas._links) == 16
    canvas.reload(project)
    assert len(canvas._links) == 16

    canvas.clear_links()
    assert project["ui"]["show_canvas_links"] is False
    assert not canvas._links
    canvas.reload(project)
    assert not canvas._links
    canvas.deleteLater()


def test_preview_tooltip_hidden_outside_plot_area(app):
    from types import SimpleNamespace

    from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
    from PySide6.QtGui import QMouseEvent

    from app.ui.load_preview import _PreviewChartView

    panel = SimpleNamespace(_time_axis=None, _hover_points=[])
    view = _PreviewChartView(panel)
    view.chart = lambda: SimpleNamespace(plotArea=lambda: QRectF(0, 0, 100, 100))
    shown = []
    view._show_tip = lambda *args: shown.append(args)

    def move(x, y):
        return QMouseEvent(QEvent.Type.MouseMove, QPointF(x, y), QPointF(x, y),
                           QPointF(x, y), Qt.MouseButton.NoButton,
                           Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)

    view.mouseMoveEvent(move(50, 50))   # 绘图区内：无数据时也不弹浮窗
    assert not view._tip.isVisible()
    assert shown == []

    view.mouseMoveEvent(move(150, 50))  # 绘图区外：隐藏且不再被后续逻辑弹回
    assert not view._tip.isVisible()
    assert shown == []
    view.deleteLater()


def test_preview_wheel_zooms_time_axis(app):
    """滚轮以光标时刻为锚点缩放时间轴，范围限制在 [2 小时, 全量程]。"""
    from types import SimpleNamespace

    from PySide6.QtCharts import QDateTimeAxis
    from PySide6.QtCore import QDateTime, QPoint, QPointF, QRectF, Qt
    from PySide6.QtGui import QWheelEvent

    from app.ui.load_preview import MIN_SPAN_MS, _PreviewChartView

    axis = QDateTimeAxis()
    start = QDateTime.fromString("2026-01-01T00:00:00", Qt.ISODate)
    end = start.addDays(365)
    axis.setRange(start, end)
    axis.setFormat("MM-dd")
    full = end.toMSecsSinceEpoch() - start.toMSecsSinceEpoch()
    panel = SimpleNamespace(_time_axis=axis, _hover_points=[],
                            _full_range=(start.toMSecsSinceEpoch(), end.toMSecsSinceEpoch()))
    view = _PreviewChartView(panel)
    view.chart = lambda: SimpleNamespace(plotArea=lambda: QRectF(100, 0, 400, 100))

    def wheel(delta, x=300):
        view.wheelEvent(QWheelEvent(QPointF(x, 50), QPointF(x, 50), QPoint(0, 0),
                                    QPoint(0, delta), Qt.NoButton, Qt.NoModifier,
                                    Qt.NoScrollPhase, False))

    def span():
        return axis.max().toMSecsSinceEpoch() - axis.min().toMSecsSinceEpoch()

    wheel(120)                                  # 上滚放大到 0.8 倍，光标居中
    assert span() == pytest.approx(full * 0.8, rel=1e-6)
    assert axis.min().toMSecsSinceEpoch() == pytest.approx(
        start.toMSecsSinceEpoch() + full * 0.1, abs=2000)
    assert axis.format() == "MM-dd"

    wheel(120, x=150)                           # 靠左放大：左端更靠近数据起点
    assert span() == pytest.approx(full * 0.8 * 0.8, rel=1e-6)

    for _ in range(200):                        # 持续放大到最小跨度并切换刻度格式
        wheel(120)
    assert span() == MIN_SPAN_MS
    assert axis.format() == "HH:mm"

    before = span()
    wheel(120, x=5000)                          # 绘图区外：不处理
    assert span() == before

    for _ in range(200):                        # 持续缩小最多回到全量程
        wheel(-120)
    assert span() == pytest.approx(full, rel=1e-6)
    assert axis.format() == "MM-dd"
    view.deleteLater()


def test_device_card_menu_has_copy_entry(app, window):
    """冷机/泵/塔卡片右键含"复制设备"，末端负荷卡片不含。"""
    from app.ui.canvas import DeviceItem

    chiller_menu = DeviceItem(window.find_device("CH-01")).build_menu()
    labels = [action.text() for action in chiller_menu.actions() if not action.isSeparator()]
    assert "配置设备参数" in labels and "复制设备" in labels
    assert labels.index("复制设备") == labels.index("配置设备参数") + 1

    terminal_menu = DeviceItem(window.find_device("LOAD-01")).build_menu()
    terminal_labels = [action.text() for action in terminal_menu.actions()
                       if not action.isSeparator()]
    assert "复制设备" not in terminal_labels
    chiller_menu.deleteLater()
    terminal_menu.deleteLater()


def test_canvas_blank_menu_and_zoom(app, window):
    """空白处菜单含预检入口，粘贴随剪贴板启用，缩放有上下限。"""
    from app.ui.canvas import MAX_SCALE, MIN_SCALE

    canvas = window.canvas
    actions = canvas.build_context_menu().actions()
    labels = [action.text() for action in actions if not action.isSeparator()]
    assert labels == ["保存系统配置", "粘贴设备", "预检与审核", "放大", "缩小"]
    assert not actions[1].isEnabled()

    canvas.set_clipboard(window.find_device("CH-01"))
    assert canvas.build_context_menu().actions()[1].isEnabled()

    assert canvas.transform().m11() == pytest.approx(1.0)
    canvas.zoom_in()
    assert canvas.transform().m11() == pytest.approx(1.2)
    for _ in range(20):
        canvas.zoom_in()
    assert 2.9 < canvas.transform().m11() <= MAX_SCALE
    for _ in range(20):
        canvas.zoom_out()
    assert MIN_SCALE <= canvas.transform().m11() < 0.42


def test_canvas_menus_share_existing_audit_action(window, monkeypatch):
    from app.ui.canvas import DeviceItem

    started = []
    monkeypatch.setattr(window, "_commit_hydraulic", lambda: started.append(True))
    monkeypatch.setattr(window, "_set_busy", lambda *_args: None)

    class FakeAuditWorker:
        def __init__(self, *args):
            self.succeeded = self.failed = self.cancelled = self.finished = self

        def connect(self, slot):
            pass

        def start(self):
            started.append("审核")

    from app.ui import main_window

    monkeypatch.setattr(main_window, "AuditWorker", FakeAuditWorker)
    canvas = window.canvas
    card = next(item for item in canvas.scene().items() if isinstance(item, DeviceItem))
    menus = [canvas.build_context_menu(), card.build_menu(), card.build_multi_menu(2)]
    for menu in menus:
        assert window.audit_action in menu.actions()
    menus[0].actions()[2].trigger()
    assert started == [True, "审核"]
    window.worker = None


def test_canvas_wheel_zooms_with_existing_limits(app, window):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from app.ui.canvas import DeviceCanvas, MAX_SCALE, MIN_SCALE

    canvas = window.canvas
    point = QPointF(200, 150)

    def wheel(delta):
        event = QWheelEvent(point, point, QPoint(0, 0), QPoint(0, delta),
                            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        canvas.wheelEvent(event)
        assert event.isAccepted()

    wheel(120)
    assert canvas.transform().m11() == pytest.approx(1.2)
    wheel(-120)
    assert canvas.transform().m11() == pytest.approx(1.0)
    for _ in range(30):
        wheel(120)
    assert canvas.transform().m11() <= MAX_SCALE
    for _ in range(40):
        wheel(-120)
    assert canvas.transform().m11() >= MIN_SCALE

    anchored = DeviceCanvas(None, None)
    anchored.resize(700, 500)
    anchored.scene_.setSceneRect(-1000, -1000, 3000, 3000)
    anchored.show()
    app.processEvents()
    mouse = QPoint(275, 225)
    before = anchored.mapToScene(mouse)
    event = QWheelEvent(QPointF(mouse), QPointF(mouse), QPoint(0, 0), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    QApplication.sendEvent(anchored.viewport(), event)
    assert (anchored.mapToScene(mouse) - before).manhattanLength() < 2
    anchored.close()


def test_canvas_keyboard_copy_paste_and_delete(app, window, monkeypatch):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    canvas = window.canvas
    canvas.setFocus()

    def press(key, modifiers=Qt.NoModifier):
        event = QKeyEvent(QEvent.KeyPress, key, modifiers)
        QApplication.sendEvent(canvas, event)
        return event

    cards = _card_items(window)
    cards["CH-01"].setSelected(True)
    assert press(Qt.Key_C, Qt.ControlModifier).isAccepted()
    assert canvas.clipboard["id"] == "CH-01"
    assert press(Qt.Key_V, Qt.ControlModifier).isAccepted()
    assert window.find_device("CH-04") is not None
    assert window.find_device("CH-04")["bindings"] == {"chwp": None, "cwp": None, "ct": None}

    # Delete 复用原有批量确认及绑定清理，不直接删除性能表。
    window.assign_service_host("CHWP-02", "CH-01")
    canvas.scene_.clearSelection()
    cards = _card_items(window)
    cards["CHWP-02"].setSelected(True)
    cards["CWP-02"].setSelected(True)
    prompts = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *args, **kwargs: prompts.append(args[2]) or QMessageBox.Yes)
    assert press(Qt.Key_Delete).isAccepted()
    assert len(prompts) == 1 and "2 台设备" in prompts[0]
    assert window.find_device("CHWP-02") is None
    assert window.find_device("CWP-02") is None
    assert window.find_device("CH-01")["bindings"]["chwp"] is None


def test_canvas_save_command_saves_project(app, window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "save", lambda: calls.append(True) or True)
    window.canvas_command(None, "save_project")
    assert calls == [True]


def test_download_load_template_preserves_uploaded_xltx(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from app.services import template_service

    source = BASE / "templates" / template_service.DOWNLOAD_LOAD_FILE
    target = tmp_path / "用户负荷模板.xltx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args, **kwargs: (str(target), ""))
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)

    window.canvas_command("LOAD-01", "download_load_template")
    assert target.read_bytes() == source.read_bytes()


def test_copy_paste_device_renumbers_and_keeps_params(app, tmp_path):
    """粘贴设备编号顺延、参数与型号保留，主机服务绑定清空。"""
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    chiller = window.find_device("CH-01")
    window._copy_device(chiller)
    window._paste_device()

    pasted = window.find_device("CH-04")
    assert pasted is not None
    assert pasted["params"] == chiller["params"]
    assert pasted["model_name"] == chiller["model_name"]
    assert pasted["category_path"] == chiller["category_path"]
    assert pasted["bindings"] == {"chwp": None, "cwp": None, "ct": None}

    window._paste_device()
    assert window.find_device("CH-05") is not None
    first = window.project["ui"]["canvas"]["CH-04"]
    second = window.project["ui"]["canvas"]["CH-05"]
    assert second[0] > first[0] and second[1] > first[1]
    window.dirty = False
    window.close()


def test_paste_device_copies_imported_performance_table(app, tmp_path, monkeypatch):
    """粘贴带性能表的设备时另存一份表体，原文件不被占用。"""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from app.ui import main_window as module

    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    pump = window.find_device("CHWP-01")
    source = EXAMPLE / "input" / "Equipment Specification Sheet" / "冷冻水泵性能参数VB9.7.xlsx"
    monkeypatch.setattr(module.QFileDialog, "getOpenFileName",
                        lambda *args, **kwargs: (str(source), ""))
    monkeypatch.setattr(module.QMessageBox, "question",
                        lambda *args, **kwargs: QMessageBox.Yes)
    window._import_performance(pump)
    original = pump["performance"]["file"]
    folder = target / "input" / "Equipment Specification Sheet"

    window._copy_device(pump)
    window._paste_device()
    pasted = window.find_device("CHWP-04")
    assert pasted["performance"]["file"] == f"CHWP-04_{original}"
    assert pasted["performance"]["sha256"] == pump["performance"]["sha256"]
    assert (folder / original).is_file()
    copied = folder / pasted["performance"]["file"]
    assert copied.is_file()
    assert copied.read_bytes() == (folder / original).read_bytes()
    window.dirty = False
    window.close()


def _card_items(window):
    from app.ui.canvas import DeviceItem

    return {item.device["id"]: item for item in window.canvas.scene_.items()
            if isinstance(item, DeviceItem)}


def test_selected_border_stays_inside_repaint_area(app, window):
    """选中边框外扩部分必须落在 boundingRect 内，否则取消选中会留下残影。"""
    from PySide6.QtCore import QRectF

    from app.ui.canvas import SELECTED_WIDTH, DeviceItem

    item = DeviceItem(window.find_device("CH-01"))
    rect = item.boundingRect()
    margin = SELECTED_WIDTH / 2
    assert rect.left() <= -margin and rect.top() <= -margin
    assert rect.right() >= item.WIDTH + margin
    assert rect.bottom() >= item.HEIGHT + margin

    body = item.shape().boundingRect()
    assert body.left() == pytest.approx(0) and body.top() == pytest.approx(0)
    assert body.width() == pytest.approx(item.WIDTH)
    assert body.height() == pytest.approx(item.HEIGHT)
    assert QRectF(0, 0, item.WIDTH, item.HEIGHT).contains(rect.center())


def test_save_as_copies_project_to_new_folder(app, tmp_path, monkeypatch):
    """另存为把当前工程复制到新文件夹，工程名改为新文件夹名，不复制 output。"""
    from app.ui import main_window as module

    source = tmp_path / "源工程"
    shutil.copytree(EXAMPLE, source, ignore=shutil.ignore_patterns("output"))
    destination = tmp_path / "另存工程"
    prompts = []

    def select_location(parent, start, default_name):
        assert start == source.parent
        assert default_name == window.project["project"]["name"]
        assert not destination.exists()
        prompts.append("location_and_name")
        return str(tmp_path), destination.name

    monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location", select_location)
    window = MainWindow(str(source))
    try:
        assert window.save_as() is True
        assert window.root == destination
        assert prompts == ["location_and_name"]
        assert source.is_dir()
        saved = schema.load(destination / "另存工程project.json")
        assert saved["project"]["name"] == "另存工程"
        assert len(saved["devices"]) == len(window.project["devices"])
        assert not (destination / "output").exists()
        assert (destination / "input" / "Equipment Specification Sheet").is_dir()
    finally:
        window.dirty = False
        window.close()


@pytest.mark.parametrize("confirmed", [False, True])
def test_save_as_overwrite_requires_confirmation(app, tmp_path, monkeypatch, confirmed):
    from app.ui import main_window as module

    source = tmp_path / "源工程"
    target = tmp_path / "已有工程"
    project_store.create(source, source.name)
    project_store.create(target, target.name)
    (source / "input" / "source.txt").write_text("new", encoding="utf-8")
    (target / "input" / "old.txt").write_text("old", encoding="utf-8")
    (target / "output").mkdir()
    (target / "output" / "old-cache.txt").write_text("old cache", encoding="utf-8")
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")
    window = MainWindow(str(source))
    try:
        source_file = project_store.find_project_file(source)
        original = source_file.read_bytes()
        monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                            lambda *a, **k: (str(target.parent), target.name))
        questions = []
        def question(*args):
            questions.append(args)
            assert args[-1] == QMessageBox.No
            return QMessageBox.Yes if confirmed else QMessageBox.No
        monkeypatch.setattr(QMessageBox, "question", question)
        assert window.save_as() is confirmed
        assert len(questions) == 1
        assert source_file.read_bytes() == original
        assert (source / "input" / "source.txt").read_text(encoding="utf-8") == "new"
        assert not list(tmp_path.glob(".lion-overwrite-*"))
        if confirmed:
            assert window.root == target and window.control_page.root == target
            assert (target / "input" / "source.txt").read_text(encoding="utf-8") == "new"
            assert not (target / "input" / "old.txt").exists()
            assert not (target / "output" / "old-cache.txt").exists()
            assert project_store.open_project(target)["project"]["name"] == target.name
        else:
            assert window.root == source
            assert (target / "input" / "old.txt").read_text(encoding="utf-8") == "old"
            assert (target / "output" / "old-cache.txt").exists()
    finally:
        window.dirty = False
        window.close()
        app.processEvents()


def test_save_as_same_project_is_save_and_keeps_cache(app, tmp_path, monkeypatch):
    from app.ui import main_window as module

    root = tmp_path / "原工程"
    project_store.create(root, root.name)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")
    window = MainWindow(str(root))
    try:
        cache = root / "output" / "M0" / "result_cache.json"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"cache-marker")
        monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                            lambda *a, **k: (str(root.parent), root.name))
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        assert window.save_as()
        assert window.root == root and window.control_page.root == root
        assert cache.read_bytes() == b"cache-marker"
    finally:
        window.dirty = False
        window.close()
        app.processEvents()


def test_save_as_rebinds_all_project_pages(app, tmp_path, monkeypatch):
    from app.ui import main_window as module

    source = tmp_path / "源工程"
    target = tmp_path / "副本工程"
    project_store.create(source, source.name)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")
    window = MainWindow(str(source))
    try:
        window.open_control_mode()
        window.open_solution_show()
        window.open_control_mode()
        old_state = window._page_refresh_state()
        monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                            lambda *a, **k: (str(target.parent), target.name))
        assert window.save_as()
        assert window.root == target
        assert window._page_refresh_state() != old_state
        assert window.control_page.root == target
        assert window.solution_page.root == target
        assert window.save()
        window.open_control_mode()
        assert window.control_page.root == target
        window.open_solution_show()
        assert window.solution_page.root == target
    finally:
        window.dirty = False
        window.close()
        app.processEvents()


def test_save_as_allows_folder_outside_signed_in_users_projects(app, tmp_path, monkeypatch):
    from app.ui import main_window as module

    source = tmp_path / "用户工程" / "源工程"
    shutil.copytree(EXAMPLE, source, ignore=shutil.ignore_patterns("output"))
    destination = tmp_path / "任意本地路径" / "另存工程"
    destination.parent.mkdir(parents=True)
    monkeypatch.setattr(module, "PROJECTS_DIR", tmp_path / "用户工程")
    monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                        lambda *a, **k: (str(destination.parent), destination.name))
    window = MainWindow(str(source))
    try:
        window._apply_identity("test_user")
        assert destination != window.user_root and window.user_root not in destination.parents
        assert window.save_as() is True
        assert window.root == destination
        assert schema.load(destination / "另存工程project.json")["project"]["name"] == "另存工程"
    finally:
        window.dirty = False
        window.close()


def test_device_dialog_delete_performance_clears_rated_fields(app, monkeypatch):
    """删除性能参数：性能来源回到默认，额定参数清零，并记录待删除文件。"""
    from PySide6.QtWidgets import QMessageBox

    from app.ui.device_dialog import DeviceDialog

    project = schema.blank_project("删除性能")
    device = schema.new_device("chiller", "CH-01")
    device["params"].update({"额定制冷量": 500.0, "额定COP": 5.0,
                             "冷冻水进水额定温度": 12.0,
                             "用户模型工况冷冻水出水温度": 7.0,
                             "冷却水进水额定温度": 30.0,
                             "用户模型工况冷却水出水温度": 35.0})
    device["performance"] = {"source": "import", "file": "性能表.xlsx",
                             "sha256": "abc", "grade": "B"}
    project["devices"].append(device)
    dialog = DeviceDialog(device, project)
    try:
        assert dialog.delete_performance.isEnabled()
        monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)
        dialog._delete_performance()
        assert dialog.device["performance"]["source"] == "default"
        assert dialog.removed_performance_file == "性能表.xlsx"
        assert dialog.spins["额定制冷量"].value() == dialog.spins["额定制冷量"].minimum()
        assert dialog.spins["额定COP"].value() == dialog.spins["额定COP"].minimum()
        assert dialog.spins["冷冻水额定流量"].value() == 0.0
        assert not dialog.delete_performance.isEnabled()
    finally:
        dialog.close()


def test_delete_performance_file_only_when_unreferenced(app, tmp_path):
    """删除设备性能表时，仍被其他设备引用的表体保留。"""
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    folder = target / "input" / "Equipment Specification Sheet"
    shared = folder / "共享性能表.xlsx"
    shutil.copyfile(folder / "冷冻水泵性能参数VB9.7.xlsx", shared)
    window = MainWindow(str(target))
    pumps = [window.find_device("CHWP-01"), window.find_device("CHWP-02")]
    try:
        for pump in pumps:
            pump["performance"] = {"source": "import", "file": shared.name,
                                   "sha256": "abc", "grade": "B"}
        window._delete_unused_performance(shared.name)
        assert shared.is_file()
        for pump in pumps:
            pump["performance"] = {"source": "default", "file": None,
                                   "sha256": None, "grade": None}
        window._delete_unused_performance(shared.name)
        assert not shared.is_file()
    finally:
        window.dirty = False
        window.close()


def test_shift_click_selects_multiple_cards(app, window):
    """Shift 点选可累加/取消选中，等价于 Excel 的选择对象。"""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    window.show()
    app.processEvents()
    canvas = window.canvas
    positions = window.project["ui"]["canvas"]

    def shift_click(device_id):
        x, y = positions[device_id]
        point = QPointF(canvas.mapFromScene(QPointF(x + 10, y + 10)))
        event = QMouseEvent(QEvent.Type.MouseButtonPress, point, point, point,
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.ShiftModifier)
        canvas.mousePressEvent(event)

    shift_click("CH-01")
    shift_click("CH-02")
    assert canvas.selected_device_ids() == ["CH-01", "CH-02"]
    shift_click("CH-01")
    assert canvas.selected_device_ids() == ["CH-02"]


def test_align_selected_cards(app, window):
    """对齐按选区边界取值：左/右/顶/底对齐与水平、垂直居中。"""
    canvas = window.canvas
    items = _card_items(window)
    for device_id in ("CH-01", "CH-02", "CH-03"):
        items[device_id].setSelected(True)

    items["CH-01"].setPos(40, 40)
    items["CH-02"].setPos(300, 160)
    items["CH-03"].setPos(640, 260)
    canvas.align_selected("align_left")
    assert [items[i].pos().x() for i in ("CH-01", "CH-02", "CH-03")] == [40, 40, 40]

    items["CH-01"].setPos(40, 40)
    items["CH-02"].setPos(300, 160)
    items["CH-03"].setPos(640, 260)
    canvas.align_selected("align_top")
    assert [items[i].pos().y() for i in ("CH-01", "CH-02", "CH-03")] == [40, 40, 40]

    items["CH-01"].setPos(0, 0)
    items["CH-02"].setPos(100, 50)
    items["CH-03"].setPos(500, 100)
    canvas.align_selected("align_center_x")
    centers = [items[i].pos().x() + 90 for i in ("CH-01", "CH-02", "CH-03")]
    assert all(center == pytest.approx(340) for center in centers)


def test_distribute_selected_cards(app, window):
    """横向分布保持首尾位置，其余卡片左边缘等距；仅 2 台时不动。"""
    canvas = window.canvas
    items = _card_items(window)
    for device_id in ("CH-01", "CH-02", "CH-03"):
        items[device_id].setSelected(True)
    items["CH-01"].setPos(0, 0)
    items["CH-02"].setPos(100, 40)
    items["CH-03"].setPos(500, 80)
    canvas.align_selected("distribute_x")
    assert [items[i].pos().x() for i in ("CH-01", "CH-02", "CH-03")] == [0, 250, 500]
    assert [items[i].pos().y() for i in ("CH-01", "CH-02", "CH-03")] == [0, 40, 80]

    items["CH-03"].setSelected(False)
    items["CH-01"].setPos(0, 0)
    items["CH-02"].setPos(100, 40)
    canvas.align_selected("distribute_x")
    assert items["CH-02"].pos().x() == 100


def test_multi_selection_menu(app, window):
    """多选菜单含对齐子菜单与批量删除；不足 3 台时分布项禁用。"""
    from app.ui.canvas import ALIGN_COMMANDS

    items = _card_items(window)
    items["CH-01"].setSelected(True)
    items["CH-02"].setSelected(True)
    menu = items["CH-01"].build_multi_menu(2)
    align = next(action for action in menu.actions() if action.text() == "对齐")
    assert [action.text() for action in align.menu().actions()] == \
        [label for _command, label in ALIGN_COMMANDS]
    assert not align.menu().actions()[6].isEnabled()
    assert not align.menu().actions()[7].isEnabled()
    assert [action.text() for action in menu.actions()
            if not action.isSeparator() and action.text() != "对齐"] == [
                "删除选中设备（2 台）", "预检与审核"]

    three = items["CH-01"].build_multi_menu(3)
    align3 = next(action for action in three.actions() if action.text() == "对齐")
    assert align3.menu().actions()[6].isEnabled()
    menu.deleteLater()
    three.deleteLater()


def test_delete_selected_devices(app, monkeypatch, tmp_path):
    """批量删除一次确认，清空画布位置并解除其他主机对已删设备的绑定。"""
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)

    items = _card_items(window)
    items["CH-01"].setSelected(True)
    items["CHWP-01"].setSelected(True)
    captured, original = [], window.delete_devices
    window.delete_devices = lambda ids: captured.append(ids)
    window.canvas_command(None, "delete_selected")
    assert captured == [["CH-01", "CHWP-01"]]
    window.delete_devices = original

    window.find_device("CH-02")["bindings"]["chwp"] = "CHWP-01"
    before = len(window.project["devices"])
    window.delete_devices(["CH-01", "CHWP-01"])
    assert len(window.project["devices"]) == before - 2
    assert window.find_device("CH-01") is None
    assert window.find_device("CHWP-01") is None
    assert "CH-01" not in window.project["ui"]["canvas"]
    assert "CHWP-01" not in window.project["ui"]["canvas"]
    assert window.find_device("CH-02")["bindings"]["chwp"] is None
    window.dirty = False
    window.close()


def test_toolbox_menu_and_launch(window, monkeypatch):
    """「工具」保留独立计算工具，不含设备库入口。"""
    from app.ui import main_window as mw

    menus = {action.text(): action.menu() for action in window.menuBar().actions()}
    toolbox = menus.get("工具")
    assert toolbox is not None
    titles = [action.text() for action in toolbox.actions()]
    assert titles == ["湿空气焓湿计算…", "风管、水管水力计算…",
                      "简要操作手册", "关于..."]
    assert "性能库" not in menus

    # 模块定位：两个工具脚本必须真实存在（目录名含不可见字符按通配符解析）
    psychro, hydraulic = mw._psychro_script(), mw._hydraulic_script()
    assert psychro.exists() and psychro.name == "psychro_gui.py"
    assert hydraulic.exists() and hydraulic.name == "main.py"

    # 启动：捕获 Popen 参数，确认使用当前解释器与工具脚本路径
    captured = {}
    monkeypatch.setattr(mw.subprocess, "Popen",
                        lambda cmd, cwd=None, creationflags=0: captured.update(
                            cmd=cmd, cwd=cwd, flags=creationflags))
    window.open_psychro_tool()
    assert captured["cmd"] == [sys.executable, str(psychro)]
    assert captured["cwd"] == str(psychro.parent)
    window.open_hydraulic_tool()
    assert captured["cmd"] == [sys.executable, str(hydraulic)]
    assert captured["cwd"] == str(hydraulic.parent)


def test_toolbox_document_actions(window, monkeypatch):
    from app.ui import main_window as mw

    opened = []
    shown = []
    monkeypatch.setattr(mw.QDesktopServices, "openUrl",
                        lambda url: opened.append(url.toLocalFile()) or True)
    monkeypatch.setattr(mw.QDialog, "exec", lambda dialog: shown.append(dialog))
    window.manual_action.trigger()
    window.about_action.trigger()
    assert [Path(path) for path in opened] == [mw.BASE / "简要操作手册.pdf"]
    assert len(shown) == 1
    dialog = shown[0]
    assert dialog.windowTitle() == "关于..."
    assert dialog.width() == 560
    labels = "\n".join(label.text() for label in dialog.findChildren(mw.QLabel))
    assert "空调冷源能耗仿真" in labels
    assert "V1.0" in labels
    assert "984943019@qq.com" in labels


def test_toolbox_launch_in_frozen_mode(window, monkeypatch, tmp_path):
    """打包模式：以本程序的 --tool 分支启动工具，工作目录仍为工具目录。"""
    from app.ui import main_window as mw

    script = tmp_path / "psychro_gui.py"
    script.write_text("print('ok')", encoding="utf-8")
    captured = {}
    monkeypatch.setattr(mw.subprocess, "Popen",
                        lambda cmd, cwd=None, creationflags=0: captured.update(
                            cmd=cmd, cwd=cwd, flags=creationflags))
    monkeypatch.setattr(mw.sys, "frozen", True, raising=False)
    window._launch_tool(script, "湿空气焓湿计算")
    assert captured["cmd"] == [sys.executable, "--tool", str(script)]
    assert captured["cwd"] == str(script.parent)


def test_toolbox_frozen_paths(monkeypatch):
    """打包模式的两个工具入口位于 exe 同级的 tools 目录。"""
    from app.ui import main_window as mw

    monkeypatch.setattr(mw.sys, "frozen", True, raising=False)
    assert mw._psychro_script() == mw.TOOL_WORKSPACE / "tools" / "psychrometric" / "psychro_gui.py"
    assert mw._hydraulic_script() == mw.TOOL_WORKSPACE / "tools" / "hydraulic" / "main.py"


def test_run_tool_executes_script(tmp_path):
    """--tool 分支以脚本身份运行工具文件，并把脚本目录加入模块搜索路径。"""
    from app.main import _run_tool

    marker = tmp_path / "marker.txt"
    (tmp_path / "helper.py").write_text("VALUE = 'ok'", encoding="utf-8")
    script = tmp_path / "tool.py"
    script.write_text(
        "import helper\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).write_text(helper.VALUE, encoding='utf-8')\n",
        encoding="utf-8")
    assert _run_tool(script) == 0
    assert marker.read_text(encoding="utf-8") == "ok"
    assert _run_tool(tmp_path / "缺失.py") == 1


def test_toolbox_missing_script_warns(window, monkeypatch, tmp_path):
    """工具模块缺失时弹窗提示且不启动进程。"""
    from app.ui import main_window as mw

    warned, spawned = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[1]))
    monkeypatch.setattr(mw.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    window._launch_tool(tmp_path / "不存在.py", "工具箱")
    assert warned == ["工具箱"]
    assert spawned == []


@pytest.mark.parametrize("topology", ["一对一配套", "公共母管自由组合"])
def test_multiple_towers_keep_their_service_host_and_audit_roundtrip(window, monkeypatch, topology):
    from app.ui.device_dialog import DeviceDialog

    window.project["system"]["chiller_tower_link"] = topology
    extra = window.find_device("CT-01").copy()
    extra["id"] = "CT-04"
    window.project["devices"].append(extra)

    def select_host(dialog):
        dialog.service_combo.setCurrentIndex(dialog.service_combo.findData("CH-01"))
        dialog.accept()
        return dialog.result()

    def unexpected_replacement(*args, **kwargs):
        pytest.fail("添加第二台冷却塔时弹出了替换原设备的提示")

    monkeypatch.setattr(QMessageBox, "question", unexpected_replacement)
    monkeypatch.setattr(DeviceDialog, "exec", select_host)
    window.edit_device("CT-04")
    assert window.save()
    saved = project_store.open_project(window.root)
    audit_export.export(saved, window.root)
    inspection = engine_adapter.audit(window.root)
    assert inspection["logical_bindings"]["CH-01"]["paired_tower"] == ["CT-01", "CT-04"]
    for mode in ("M2", "M3"):
        assert not any("冷却塔" in issue for issue in inspection["strategy_input_issues"][mode])

    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)
    window.delete_device("CT-04")
    assert window.find_device("CH-01")["bindings"]["ct"] == "CT-01"
    window.find_device("CT-01")["standby"] = True
    with pytest.raises(schema.ProjectError, match="CH-01.*可用冷却塔"):
        audit_export.export(window.project, window.root)


@pytest.mark.parametrize("topology", ["一对一配套", "公共母管自由组合"])
def test_m2_m3_dispatch_both_towers_when_single_tower_flow_is_insufficient(tmp_path, topology):
    from copy import deepcopy
    from engine.dispatch.control_strategies import schedule_strategy
    from engine.io.config import InputPaths, load_plant
    from engine.io.load_generate import read_intervals
    from engine.runner import resolve_model_decision

    root = tmp_path / "工程"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("output", "runs"))
    project = project_store.open_project(root)
    project["system"]["chiller_tower_link"] = topology
    devices = {device["id"]: device for device in project["devices"]}
    devices["CH-01"]["bindings"]["ct"] = ["CT-01", "CT-04"]
    devices["CH-02"]["standby"] = True
    extra = deepcopy(devices["CT-01"])
    extra["id"] = "CT-04"
    for tower in (devices["CT-01"], extra):
        tower["params"]["额定冷却水量"] = 75.0
        tower["performance"] = {"source": "default", "file": None}
    project["devices"].append(extra)
    audit_export.export(project, root)
    paths = InputPaths.from_project(root)
    plant = load_plant(paths)
    resolve_model_decision(plant, root)
    sample = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)[0][0][8]
    load = {**sample, "load_kw": 525., "hours": 1., "wet_bulb_c": 20.}

    for mode in ("M2", "M3"):
        result = schedule_strategy([[load]], plant, mode, "lionOPT")
        assert result["valid_intervals"] == 1
        point = result["segments"][0]["rows"][0]
        assert point["chillers"] == ["CH-01"]
        assert set(point["towers"]) == {"CT-01", "CT-04"}
        flows = [tower["flow_m3h"] for tower in point["towers"].values()]
        assert sum(flows) == pytest.approx(point["cw_tower_flow_m3h"])
        assert sum(flows) > 90.  # 单台塔最大布水量为 75 × 120%。
        assert flows[0] == pytest.approx(flows[1])
        assert sum(tower["rejection_kw"] for tower in point["towers"].values()) == pytest.approx(
            point["instantaneous_cooling_kw"] + point["power_kw"]["chiller"])
