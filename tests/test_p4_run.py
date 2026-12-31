"""P4 运行设置、子进程计算与任务历史测试。"""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QDialog, QFormLayout,  # noqa: E402
                               QLabel, QMessageBox, QPushButton)

from app.domain import schema  # noqa: E402
from app.services import audit_export, engine_adapter, project_store, result_service, run_history  # noqa: E402
from app.ui import workers  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.run_dialog import (AlphaSettingsDialog, RunSettingsDialog,
                               WetBulbChwCorrectionDialog)  # noqa: E402
from app.ui.workers import build_command  # noqa: E402
from engine import runner as engine_runner  # noqa: E402  (engine_adapter 已把引擎包加入导入路径)

EXAMPLE = BASE / "projects" / "示例工程"


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def _pump(app, worker, timeout=30):
    deadline = time.monotonic() + timeout
    while not worker.isFinished() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return worker.isFinished()


def _fake_child(tmp_path):
    script = tmp_path / "fake_engine.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "def emit(payload):\n"
        "    print(json.dumps(payload, ensure_ascii=False), flush=True)\n"
        "result = Path(sys.argv[1])\n"
        "emit({'event': 'audit', 'summary': {'review_required': True,\n"
        "      'equipment_counts': {'主机': 2}}})\n"
        "emit({'event': 'decision_required', 'reasons': {'CH-01': {\n"
        "      'source_file': 'x.xlsx', 'reasons': ['缺少独立验证']}}})\n"
        "if sys.stdin.readline().strip() != '2':\n"
        "    emit({'event': 'cancelled'})\n"
        "    sys.exit(0)\n"
        "emit({'event': 'progress', 'stage': 'calculate'})\n"
        "report = {'status': 'complete', 'comparison': [{'mode': 'M1',\n"
        "          'mode_name': '变频自动', 'total_energy_kwh': 1.5,\n"
        "          'scop': 2.0, 'valid_intervals': 3, 'excluded_intervals': 0,\n"
        "          'warning_count': 0}]}\n"
        "result.write_text(json.dumps(report, ensure_ascii=False), encoding='utf-8')\n"
        "emit({'event': 'done', 'result': str(result)})\n",
        encoding="utf-8")
    return script, tmp_path / "report.json"


def _worker(app, monkeypatch, script, result):
    monkeypatch.setattr(workers, "build_command",
                        lambda *args, **kwargs: [sys.executable, str(script), str(result)])
    return workers.CalculateWorker(Path(script).parent, ("M1",), "milp_pso")


def test_run_dialog_confirm_enabled_only_after_change(app):
    from PySide6.QtTest import QTest

    project = schema.blank_project("运行工程")
    dialog = RunSettingsDialog(project)
    assert dialog.ok_button.text() == "确定"
    assert not dialog.ok_button.isEnabled()          # 未修改时不可按
    spin = dialog.rows["M1"]["cw_delta"]
    original = spin.value()
    spin.lineEdit().selectAll()
    QTest.keyClicks(spin.lineEdit(), "4.5")
    assert spin.value() == original
    assert dialog.ok_button.isEnabled()
    dialog.close()


def test_alpha_dialog_default_range_and_save(app):
    from PySide6.QtTest import QTest

    project = schema.blank_project("指数工程")
    dialog = AlphaSettingsDialog(project)
    assert dialog.alpha.value() == 1.0
    assert dialog.alpha.buttonSymbols() == QAbstractSpinBox.UpDownArrows
    assert "设定流量=额定流量 × (负荷 ÷ 峰值负荷)^α" in \
        [label.text() for label in dialog.findChildren(QLabel)]
    dialog.alpha.setValue(0.99)
    dialog.alpha.stepBy(1)
    assert dialog.alpha.value() == 1.0
    dialog.alpha.stepBy(1)                       # 到上限后不再变化
    assert dialog.alpha.value() == 1.0
    dialog.alpha.setValue(0.11)
    dialog.alpha.stepBy(-50)
    assert dialog.alpha.value() == 0.1           # 到下限后不再变化
    dialog.restore_default()
    assert not dialog.ok_button.isEnabled()
    dialog.alpha.lineEdit().selectAll()
    QTest.keyClicks(dialog.alpha.lineEdit(), "0.5")
    assert dialog.alpha.value() == 1.0
    assert dialog.ok_button.isEnabled()
    dialog.ok_button.click()
    assert project["system"]["flow_model_alpha"] == 0.5
    dialog.close()


def test_alpha_dialog_warns_when_out_of_range(app, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *args, **kwargs: warned.append(args[2]) or QMessageBox.Ok))
    project = schema.blank_project("指数工程")
    project["system"]["flow_model_alpha"] = 0.4
    dialog = AlphaSettingsDialog(project)
    dialog.alpha.setValue(1.5)
    dialog.accept()
    assert warned and "0.10" in warned[0]
    assert project["system"]["flow_model_alpha"] == 0.4
    dialog.close()


def test_tower_coefficient_dialog_defaults_and_save(app):
    from PySide6.QtTest import QTest
    from app.ui.run_dialog import TowerCoefficientDialog

    project = schema.blank_project("冷却塔工程")
    dialog = TowerCoefficientDialog(project)
    assert [box.value() for box in dialog.editors.values()] == [4.2, 1.32, 1.11]
    assert not dialog.ok_button.isEnabled()
    labels = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "减小 c1" in labels and "增大 c2" in labels and "c3 对换热量影响不确定" in labels
    dialog.editors["tower_coefficient_c1"].setValue(2.5)
    dialog.editors["tower_coefficient_c2"].setValue(1.0)
    dialog.editors["tower_coefficient_c3"].setValue(1.3)
    dialog.restore_default()                      # 恢复为默认值：4.2 / 1.32 / 1.11
    assert [box.value() for box in dialog.editors.values()] == [4.2, 1.32, 1.11]
    assert not dialog.ok_button.isEnabled()
    box = dialog.editors["tower_coefficient_c1"]
    box.lineEdit().selectAll()
    QTest.keyClicks(box.lineEdit(), "2.5")
    assert box.value() == 4.2
    assert dialog.ok_button.isEnabled()
    dialog.editors["tower_coefficient_c2"].setValue(1.0)
    dialog.editors["tower_coefficient_c3"].setValue(1.3)
    dialog.ok_button.click()
    system = project["system"]
    assert (system["tower_coefficient_c1"], system["tower_coefficient_c2"],
            system["tower_coefficient_c3"]) == (2.5, 1.0, 1.3)
    dialog.close()


def test_tower_coefficient_dialog_rejects_out_of_range(app, monkeypatch):
    from app.ui.run_dialog import TowerCoefficientDialog

    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *args, **kwargs: warned.append(args[2]) or QMessageBox.Ok))
    project = schema.blank_project("冷却塔工程")
    dialog = TowerCoefficientDialog(project)
    dialog.editors["tower_coefficient_c2"].setValue(1.5)
    dialog.accept()
    assert warned and "0.62" in warned[0]
    assert project["system"]["tower_coefficient_c2"] == 1.32
    dialog.close()


def test_alpha_dialog_restores_default_value(app):
    from PySide6.QtWidgets import QDialogButtonBox

    project = schema.blank_project("指数工程")
    project["system"]["flow_model_alpha"] = 0.55
    dialog = AlphaSettingsDialog(project)
    texts = [button.text() for button in dialog.findChild(QDialogButtonBox).buttons()]
    assert "恢复为默认值" in texts and "确定" in texts and "取消" in texts
    dialog.alpha.setValue(0.8)
    dialog.restore_default()
    assert dialog.alpha.value() == pytest.approx(schema.FLOW_ALPHA_DEFAULT)
    dialog.close()


def test_settings_dialogs_require_authentication(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.ui import main_window as module

    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    window = MainWindow(str(target))
    asked, opened = [], []
    monkeypatch.setattr(module, "SettingsAuthDialog",
                        lambda username, title, parent=None: SimpleNamespace(
                            exec=lambda: asked.append(title) or QDialog.DialogCode.Rejected))
    monkeypatch.setattr(module, "AlphaSettingsDialog", lambda *a, **k: opened.append("alpha"))
    monkeypatch.setattr(module, "TowerCoefficientDialog", lambda *a, **k: opened.append("tower"))
    window.edit_flow_alpha()
    window.edit_tower_coefficients()
    assert asked == ["负荷-流量指数设置", "冷却塔性能系数设置"]
    assert opened == []                            # 验证未通过时不打开设置窗口
    window.dirty = False
    window.close()


def test_audit_workbook_writes_tower_coefficients(tmp_path):
    from openpyxl import load_workbook

    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    project = project_store.open_project(target)
    project["system"]["tower_coefficient_c1"] = 2.5
    workbook = audit_export.export(project, target)
    book = load_workbook(workbook, read_only=True, data_only=True)
    sheet = book["系统与运行参数"]
    rows = {sheet[f"B{r}"].value: sheet[f"C{r}"].value for r in (40, 41, 42)}
    book.close()
    assert rows == {"冷却塔性能系数 c1": 2.5, "冷却塔性能系数 c2": 1.32,
                    "冷却塔性能系数 c3": 1.11}


def test_run_dialog_defaults_and_roundtrip(app):
    project = schema.blank_project("运行工程")
    dialog = RunSettingsDialog(project)
    assert [mode for mode in ("M0", "M1", "M2", "M3", "M4")
            if dialog.mode_checks[mode].isChecked()] == ["M0", "M1", "M2", "M3", "M4"]
    assert dialog.optimizer.currentData() == "lionOPT"
    assert dialog.optimizer.findData("milp_pso") >= 0
    assert not dialog.rows["M1"]["delta"].isEnabled()
    assert not dialog.rows["M1"]["fixed"].isEnabled()

    flow = dialog.rows["M1"]["flow"]
    assert [flow.itemText(index) for index in range(flow.count())] == ["温差控制", "负荷-流量模型"]
    supply = dialog.rows["M1"]["supply"]
    assert [supply.itemText(index) for index in range(supply.count())] == \
        ["固定出水温度", "负荷-温度规则"]

    form = dialog.tabs.widget(0).layout()
    assert isinstance(form, QFormLayout)
    labels = [form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget().text()
              for row in range(form.rowCount())]
    assert labels == ["冷冻水流量控制方式", "冷冻水设定温差（℃）", "冷冻水供水温度规则",
                      "固定供水温度（℃）", "冷却水进主机温度规则", "冷却水控制温差（℃）"]

    dialog.rows["M1"]["flow"].setCurrentText("负荷-流量模型")
    assert not dialog.rows["M1"]["delta"].isEnabled()
    dialog.rows["M1"]["supply"].setCurrentText("负荷-温度规则")
    assert not dialog.rows["M1"]["fixed"].isEnabled()

    dialog.rows["M1"]["flow"].setCurrentText("温差控制")
    assert dialog.rows["M1"]["delta"].isEnabled()
    dialog.rows["M1"]["delta"].setValue(4.0)
    dialog.rows["M2"]["supply"].setCurrentText("固定出水温度")
    assert dialog.rows["M2"]["fixed"].isEnabled()
    dialog.rows["M2"]["fixed"].setValue(7.5)
    dialog.optimizer.setCurrentIndex(dialog.optimizer.findData("grid"))
    dialog.accept()

    assert dialog.result() == dialog.DialogCode.Accepted
    assert project["run"]["modes"] == ["M0", "M1", "M2", "M3", "M4"]
    assert project["run"]["optimizer"] == "grid"
    assert project["control"]["M1"]["chw_flow_mode"] == "温差控制"
    assert project["control"]["M1"]["chw_delta_c"] == 4.0
    assert project["control"]["M2"]["chw_supply_fixed_c"] == 7.5
    assert project["control"]["M3"]["chw_delta_c"] is None
    schema.validate(project, strict=False)

    reopened = RunSettingsDialog(project)
    assert not ({"M1A", "M5"} & set(reopened.mode_checks))
    assert reopened.optimizer.currentData() == "grid"
    assert reopened.rows["M1"]["flow"].currentText() == "温差控制"
    assert reopened.rows["M1"]["delta"].value() == pytest.approx(4.0)
    assert reopened.rows["M2"]["supply"].currentText() == "固定出水温度"
    assert reopened.rows["M2"]["fixed"].value() == pytest.approx(7.5)
    reopened.close()
    dialog.close()


def test_wet_bulb_chw_correction_defaults_and_save(app):
    project = schema.blank_project("湿球修正")
    dialog = WetBulbChwCorrectionDialog(project)
    assert dialog.coefficient.value() == pytest.approx(0.0)
    assert dialog.reference.value() == pytest.approx(20.0)
    assert "恢复默认设置" in [button.text() for button in dialog.findChildren(QPushButton)]
    assert dialog.layout().itemAt(0).layout().rowCount() == 2

    dialog.coefficient.setValue(0.2)
    dialog.reference.setValue(27.0)
    dialog.accept()

    assert project["system"]["wet_bulb_chw_coefficient"] == pytest.approx(0.2)
    assert project["system"]["wet_bulb_chw_reference_c"] == pytest.approx(27.0)
    dialog.restore_default()
    assert dialog.coefficient.value() == pytest.approx(0.0)
    assert dialog.reference.value() == pytest.approx(20.0)
    dialog.close()


def test_run_dialog_normalizes_legacy_control_options(app):
    """旧工程的二八特征模型/内置温度规则在加载时归一到现行名称。"""
    project = schema.blank_project("别名工程")
    project["control"]["M1"]["chw_flow_mode"] = "二八特征模型"
    project["control"]["M1"]["chw_supply_rule"] = "内置温度规则"
    schema.normalize(project)
    assert project["control"]["M1"]["chw_flow_mode"] == "负荷-流量模型"
    assert project["control"]["M1"]["chw_supply_rule"] == "负荷-温度规则"
    dialog = RunSettingsDialog(project)
    assert dialog.rows["M1"]["flow"].currentText() == "负荷-流量模型"
    assert dialog.rows["M1"]["supply"].currentText() == "负荷-温度规则"
    assert not dialog.rows["M1"]["delta"].isEnabled()
    assert not dialog.rows["M1"]["fixed"].isEnabled()
    dialog.accept()
    assert project["control"]["M1"]["chw_flow_mode"] == "负荷-流量模型"
    assert project["control"]["M1"]["chw_supply_rule"] == "负荷-温度规则"
    schema.validate(project, strict=False)
    dialog.close()


def test_run_dialog_rejects_invalid_combinations(app, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: warnings.append(args))
    project = schema.blank_project("运行工程")
    before = json.dumps(project["control"], ensure_ascii=False, sort_keys=True)

    dialog = RunSettingsDialog(project)
    for check in dialog.mode_checks.values():
        check.setChecked(False)
    dialog.accept()
    assert warnings and "至少选择一个运行模式" in warnings[-1][2]
    assert dialog.result() != dialog.DialogCode.Accepted

    dialog.mode_checks["M1"].setChecked(True)
    dialog.rows["M1"]["flow"].setCurrentText("温差控制")
    dialog.rows["M1"]["delta"].setValue(9.0)   # 系统温差上限 5℃
    dialog.accept()
    assert "设定温差" in warnings[-1][2]

    dialog.rows["M1"]["flow"].setCurrentText("负荷-流量模型")
    dialog.rows["M1"]["supply"].setCurrentText("固定出水温度")
    dialog.rows["M1"]["fixed"].setValue(20.0)  # 供水温度上限 9℃
    dialog.accept()
    assert "固定供水温度" in warnings[-1][2]
    assert json.dumps(project["control"], ensure_ascii=False, sort_keys=True) == before
    dialog.close()


def test_run_history_roundtrip(tmp_path):
    assert run_history.load(tmp_path) == []
    record = {"started_at": "2026-10-27T09:00:00", "finished_at": "2026-10-27T09:00:10",
              "modes": ["M1"], "optimizer": "milp_pso", "status": "complete",
              "duration_s": 10.0, "output_dir": str(tmp_path / "output"),
              "total_energy_kwh": {"M1": 7894.5}, "scop": {"M1": 4.97}}
    run_history.append(tmp_path, record)
    assert (tmp_path / "runs" / "history.json").is_file()
    assert run_history.load(tmp_path) == [record]
    assert not list(tmp_path.glob("*project.json"))


def test_calculate_worker_accepts_c_level_decision(app, tmp_path, monkeypatch):
    script, result = _fake_child(tmp_path)
    worker = _worker(app, monkeypatch, script, result)
    captured = {}
    worker.audited.connect(lambda summary: captured.setdefault("audit", summary))
    worker.decision_required.connect(
        lambda reasons: (captured.setdefault("reasons", reasons), worker.decide(True)))
    worker.succeeded.connect(lambda report: captured.setdefault("report", report))
    worker.start()
    assert _pump(app, worker), "worker 未在超时内结束"

    assert captured["audit"]["review_required"] is True
    assert "CH-01" in captured["reasons"]
    assert captured["report"]["comparison"][0]["total_energy_kwh"] == 1.5


def test_calculate_worker_rejects_c_level_without_result(app, tmp_path, monkeypatch):
    script, result = _fake_child(tmp_path)
    worker = _worker(app, monkeypatch, script, result)
    captured = {"cancelled": False}
    worker.decision_required.connect(lambda reasons: worker.decide(False))
    worker.cancelled.connect(lambda: captured.update(cancelled=True))
    worker.succeeded.connect(lambda report: captured.update(report=report))
    worker.start()
    assert _pump(app, worker), "worker 未在超时内结束"

    assert captured["cancelled"] is True
    assert "report" not in captured
    assert not result.exists()


def test_calculate_worker_cancel_terminates_process(app, tmp_path, monkeypatch):
    script = tmp_path / "sleep_forever.py"
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    monkeypatch.setattr(workers, "build_command",
                        lambda *args, **kwargs: [sys.executable, str(script)])
    worker = workers.CalculateWorker(tmp_path, ("M1",), "milp_pso")
    cancelled = []
    worker.cancelled.connect(lambda: cancelled.append(True))
    worker.start()
    deadline = time.monotonic() + 10
    while worker._process is None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)

    worker.cancel()
    assert worker.wait(10000), "取消后线程未结束"
    app.processEvents()
    assert worker._process.poll() is not None
    assert cancelled == [True]


def test_calculate_worker_reports_exit_without_result(app, tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "build_command",
                        lambda *args: [sys.executable, "-c", "print('[]')"])
    worker = workers.CalculateWorker(tmp_path, ("M1",))
    errors = []
    worker.failed.connect(errors.append)
    worker.start()
    assert _pump(app, worker)
    assert errors == ["计算进程已退出，但未返回计算结果"]


def test_main_window_busy_state_and_rejected_history(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    try:
        assert window.run_action.isEnabled() and window.control_mode_action.isEnabled()
        window._set_busy(True, "calculate")
        assert not window.run_action.isEnabled()
        assert not window.save_action.isEnabled()
        assert window.control_mode_action.isEnabled()
        assert window.solution_show_action.isEnabled()
        assert window.run_cancel_button.isEnabled()
        assert not window.log_dock.isHidden()

        window._run_modes = ("M1",)
        window._run_optimizer = "milp_pso"
        window._run_started = datetime.now()
        window._run_clock = time.monotonic()
        window._decision_accepted = False
        window._on_run_cancelled()
        record = run_history.load(target)[-1]
        assert record["status"] == "rejected"
        assert record["modes"] == ["M1"]
        assert record["total_energy_kwh"] == {}

        # 预检与审核任务不弹出运行日志区
        window.log_dock.hide()
        window._set_busy(True, "audit")
        assert not window.run_action.isEnabled()
        assert window.log_dock.isHidden()

        window._set_busy(False)
        assert window.run_action.isEnabled() and window.save_action.isEnabled()
    finally:
        window.dirty = False
        window.close()


def test_navigation_menus_respond_while_calculating(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    try:
        window._set_busy(True, "calculate")
        window.control_mode_action.trigger()
        assert window.pages.currentWidget() is window.control_page
        window.solution_show_action.trigger()
        assert window.pages.currentWidget() is window.solution_page
        assert not hasattr(window, "run_diagnosis_action")
        assert not hasattr(window, "efficiency_comparison_action")
    finally:
        window.dirty = False
        window.close()


def test_run_calculation_aborts_when_inputs_fail_validation(app, tmp_path, monkeypatch):
    from app.ui import main_window as module

    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    window = MainWindow(str(target))
    warned = []
    monkeypatch.setattr(module.QMessageBox, "warning",
                        lambda *args, **kwargs: warned.append(args))

    validate = schema.validate

    def fail(project, root=None, strict=True):
        if strict:
            raise schema.ProjectError("尚未设置末端冷负荷文件")
        validate(project, root, strict)

    monkeypatch.setattr(module.schema, "validate", fail)
    window.run_calculation()
    assert warned and "尚未设置末端冷负荷" in warned[-1][2]
    assert window.worker is None
    assert window._busy is False
    window.dirty = False
    window.close()


def test_run_calculation_keeps_unsaved_project_changes_in_memory(app, tmp_path, monkeypatch):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    window = MainWindow(str(target))
    try:
        project_file = project_store.find_project_file(target)
        saved_before = project_file.read_bytes()
        window.project["system"]["flow_model_alpha"] = 0.61
        window.mark_dirty()
        monkeypatch.setattr(window, "_begin_run", lambda *_args: None)

        window.run_calculation()

        assert project_file.read_bytes() == saved_before
        assert window.dirty
    finally:
        window.dirty = False
        window.close()


def _seed_output(target, text):
    output = target / "output"
    output.mkdir(exist_ok=True)
    (output / "mode_comparison.json").write_text(text, encoding="utf-8")
    return output


def test_unsaved_results_restored_to_saved_output_on_reopen(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    output = _seed_output(target, "saved")
    result_service.backup_results(target)
    _seed_output(target, "{}")
    result_service.mark_results_pending(target)

    window = MainWindow(str(target))
    try:
        assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "saved"
        assert not result_service.pending_marker_path(target).exists()
        assert not result_service.backup_dir(target).exists()
    finally:
        window.dirty = False
        window.close()


def test_closing_without_saving_restores_saved_output(app, tmp_path, monkeypatch):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    window = MainWindow(str(target))
    output = _seed_output(target, "saved")
    result_service.backup_results(target)
    _seed_output(target, "{}")
    result_service.mark_results_pending(target)
    window.dirty = True
    monkeypatch.setattr(MainWindow, "_confirm_discard", lambda self: True)

    window.close()

    assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "saved"
    assert not result_service.pending_marker_path(target).exists()
    assert not result_service.backup_dir(target).exists()


def test_unsaved_results_without_backup_are_cleared_on_reopen(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    _seed_output(target, "{}")
    result_service.mark_results_pending(target)

    window = MainWindow(str(target))
    try:
        assert not (target / "output").exists()
        assert not result_service.has_results(target)
    finally:
        window.dirty = False
        window.close()


def test_saving_project_keeps_new_results_and_drops_backup(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    window = MainWindow(str(target))
    try:
        output = _seed_output(target, "saved")
        result_service.backup_results(target)
        _seed_output(target, "{}")
        result_service.mark_results_pending(target)

        assert window.save()

        assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "{}"
        assert not result_service.pending_marker_path(target).exists()
        assert not result_service.backup_dir(target).exists()
    finally:
        window.dirty = False
        window.close()


def test_engine_task_real_m1_energy_accounting(tmp_path):
    """核验真实子进程计算的 M1 逐时能耗、分项合计及 SCOP 关系。"""
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    project = project_store.open_project(target)
    audit_export.export(project, target)
    completed = subprocess.run(build_command(target, ("M1",), "milp_pso"),
                               cwd=str(BASE), capture_output=True, text=True,
                               encoding="utf-8", timeout=600)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads((target / "output" / "mode_comparison.json")
                        .read_text(encoding="utf-8"))
    m1 = report["comparison"][0]
    assert m1["mode"] == "M1" and m1["status"] == "complete"
    result = json.loads((target / "output" / "M1" / "dispatch_result.json")
                        .read_text(encoding="utf-8"))
    assert report["version"] == result["version"]
    rows = [row for segment in result["segments"] for row in segment["rows"]]
    assert rows and m1["valid_intervals"] == len(rows)
    assert m1["excluded_intervals"] == 0
    assert m1["total_energy_kwh"] > 0
    assert m1["total_energy_kwh"] == pytest.approx(
        sum(row["interval_energy_kwh"] for row in rows), rel=1e-10)
    components = ("chiller", "chw_pump", "cw_pump", "tower_fan")
    for kind in components:
        assert m1[f"{kind}_energy_kwh"] == pytest.approx(sum(
            row["power_kw"][kind] * row["duty"] * row["hours"]
            for row in rows), rel=1e-10)
    assert m1["startup_energy_kwh"] == pytest.approx(
        sum(row["startup_energy_kwh"] for row in rows), rel=1e-10)
    assert m1["total_energy_kwh"] == pytest.approx(sum(m1[key] for key in (
        "chiller_energy_kwh", "chw_pump_energy_kwh", "cw_pump_energy_kwh",
        "tower_fan_energy_kwh", "startup_energy_kwh")), rel=1e-10)
    assert m1["scop"] == pytest.approx(sum(
        row["load_kw"] * row["hours"] for row in rows
    ) / m1["total_energy_kwh"], rel=1e-10)


def _schedule_rows(path):
    import csv

    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        keys = [header.split("/", 1)[1] for header in next(reader)]
        return [dict(zip(keys, values)) for values in reader]


def test_lionopt_csv_and_cache_follow_load_and_optimizer(tmp_path, monkeypatch):
    target = tmp_path / "工程"
    for name in ("config", "input", "models"):
        shutil.copytree(engine_adapter.ENGINE_ROOT / name, target / name)
    settings_path = target / "config/input_paths.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["cooling_load_workbook"] = "sample.csv"
    settings_path.write_text(json.dumps(settings), encoding="utf-8")
    load_path = target / settings["cooling_load_dir"] / "sample.csv"
    load_text = ("时间,冷负荷,湿球温度,dry_bulb_c\n"
                 "2026-09-01T08:00:00,0,24,28.1\n"
                 "2026-09-01T09:00:00,6965.11,25,30.2\n"
                 "2026-09-01T10:00:00,20000,25,32.4\n")
    load_path.write_text(load_text, encoding="utf-8")
    calls = []
    original = engine_runner.schedule_strategy

    def record(segments, plant, mode, optimizer):
        calls.append(optimizer)
        return original(segments, plant, mode, optimizer)

    monkeypatch.setattr(engine_runner, "schedule_strategy", record)
    first = engine_adapter.calculate(target, ("M4",))
    assert first["comparison"][0]["optimizer_method"] == "lionOPT"
    assert first["comparison"][0]["valid_intervals"] == 2
    schedule = target / "output/M4/dispatch_schedule_V11.11_M4.csv"
    rows = _schedule_rows(schedule)
    assert [row["dry_bulb_c"] for row in rows] == ["28.10", "30.20", "32.40"]
    schedule.with_name("dispatch_schedule_V10.0_M4.csv").write_text("旧版调度表", encoding="utf-8")
    assert result_service.load_bundle(target).result("M4").schedule.path == schedule
    assert "lionOPT" in rows[1]["flags"]
    assert rows[2]["flags"] == "OVERLOAD_SUPPLY_TEMPERATURE_LIMIT"
    assert (schedule.parent / "result_cache.json").is_file()
    assert engine_adapter.calculate(target, ("M4",))["reused_modes"] == ["M4"]
    assert calls == ["lionOPT"]

    load_path.write_text(load_text.replace("30.2", "31.2"), encoding="utf-8")
    assert engine_adapter.calculate(target, ("M4",))["reused_modes"] == []
    assert _schedule_rows(schedule)[1]["dry_bulb_c"] == "31.20"
    schedule.write_text("invalid", encoding="utf-8")
    assert engine_adapter.calculate(target, ("M4",))["reused_modes"] == []
    assert _schedule_rows(schedule)[1]["dry_bulb_c"] == "31.20"
    alternate = engine_adapter.calculate(target, ("M4",), optimizer="milp_pso")
    assert alternate["comparison"][0]["optimizer_method"] == "milp_pso"
    assert alternate["reused_modes"] == []
    assert calls == ["lionOPT", "lionOPT", "lionOPT", "milp_pso"]


def test_engine_m0_fixed_frequency_baseline(tmp_path):
    """M0 人工开机：泵塔 50 Hz、供水 7℃、冷却水 5℃ 温差，且比较以 M0 为基线。"""
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    project = project_store.open_project(target)
    audit_export.export(project, target)
    completed = subprocess.run(build_command(target, ("M0",), "milp_pso"),
                               cwd=str(BASE), capture_output=True, text=True,
                               encoding="utf-8", timeout=600)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads((target / "output" / "M0" / "dispatch_result.json")
                        .read_text(encoding="utf-8"))
    assert result["mode"] == "M0" and result["status"] == "complete"
    assert result["fixed_frequency_forced"] is True
    assert any("定频" in note for note in result["configuration_notes"])

    report = json.loads((target / "output" / "mode_comparison.json")
                        .read_text(encoding="utf-8"))
    assert report["comparison_baseline"] == "M0"
    row = report["comparison"][0]
    assert row["mode"] == "M0"
    assert row["saving_vs_m0_pct"] == 0.0
    assert row["aligned_m0_energy_kwh"] == row["aligned_energy_kwh"]

    rows = [item for item in _schedule_rows(
        target / "output" / "M0" / "dispatch_schedule_V11.11_M0.csv") if item["chillers"]]
    assert rows
    normal = [item for item in rows
              if item["chw_supply_control_mode"] == "固定出水温度"]
    assert normal and all(abs(float(item["chw_supply_c"]) - 7.0) < 1e-6 for item in normal)
    assert all(abs(float(item["cw_delta_target_c"]) - 5.0) < 1e-6 for item in rows)
    assert all(item["chw_flow_control_mode"] == "负荷-流量模型" for item in normal)
    pumps = [json.loads(item["chw_pump_settings"]) for item in rows]
    towers = [json.loads(item["tower_settings"]) for item in rows]
    assert all(state["frequency_hz"] == pytest.approx(50.0)
               for setting in pumps for state in setting.values())
    assert all(state["frequency_hz"] == pytest.approx(50.0)
               for setting in towers for state in setting.values())


def test_engine_mode_result_cache_reuse_and_invalidate(tmp_path, monkeypatch):
    """模式结果缓存：输入未变复用；其他模式参数变化不影响 M0；系统参数变化使 M0 失效。"""
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output", "runs"))
    project = project_store.open_project(target)
    audit_export.export(project, target)

    calls = []
    original = engine_runner.schedule_strategy

    def counting(segments, plant, mode, optimizer="milp_pso"):
        calls.append(mode)
        return original(segments, plant, mode, optimizer)

    monkeypatch.setattr(engine_runner, "schedule_strategy", counting)

    engine_adapter.calculate(target, ("M0",), optimizer="milp_pso")
    assert calls == ["M0"]
    assert (target / "output" / "M0" / "result_cache.json").is_file()

    engine_adapter.calculate(target, ("M0",), optimizer="milp_pso")
    assert calls == ["M0"]                      # 输入未变：复用，不重算
    report = json.loads((target / "output" / "mode_comparison.json").read_text(encoding="utf-8"))
    assert report["reused_modes"] == ["M0"]

    cache = target / "output" / "M0" / "result_cache.json"
    prior = cache.read_bytes()
    project["project"]["name"] = "仅改工程名"
    project_store.save(project, target)
    audit_export.export(project, target)
    assert engine_adapter.calculate(target, ("M0",), optimizer="milp_pso")["reused_modes"] == ["M0"]
    assert cache.read_bytes() == prior and calls == ["M0"]

    project["control"]["M2"]["cw_delta_c"] = 4.0
    project_store.save(project, target)
    audit_export.export(project, target)
    engine_adapter.calculate(target, ("M0",), optimizer="milp_pso")
    assert calls == ["M0"]                      # 仅 M2 参数变化不影响 M0

    project["system"]["terminal_resistance_m"] = 6.0
    schema.sync_hydraulic(project["system"])
    project_store.save(project, target)
    audit_export.export(project, target)
    engine_adapter.calculate(target, ("M0",), optimizer="milp_pso")
    assert calls == ["M0", "M0"]                # 系统参数变化：M0 重算



@pytest.mark.parametrize("entry", ["main", "control", "audit", "model_review"])
def test_escape_cancels_engine_without_publishing(app, tmp_path, monkeypatch, entry):
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtTest import QTest

    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    output = target / "output"
    output.mkdir()
    previous = output / "mode_comparison.json"
    previous.write_text('{"comparison": []}', encoding="utf-8")
    script = tmp_path / "engine.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "root = Path(sys.argv[1])\n"
        "workspace = Path(sys.argv[sys.argv.index('--workspace') + 1])\n"
        "partial = workspace / 'project' / 'output'\n"
        "partial.mkdir(parents=True)\n"
        "(partial / 'mode_comparison.json').write_text('partial')\n"
        "(root / 'ready').touch()\n"
        "if sys.argv[2] == 'model_review':\n"
        "    print(json.dumps({'event':'decision_required','reasons':{}}), flush=True)\n"
        "time.sleep(60)\n", encoding="utf-8")
    monkeypatch.setattr(workers, "build_command",
                        lambda *_: [sys.executable, str(script), str(target), entry])
    window = MainWindow(str(target))
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: pytest.fail(str(args[-1])))
    captured = []
    try:
        if entry == "audit":
            window.run_audit()
        elif entry == "control":
            window.control_page._start_run(("M1",))
        else:
            window._begin_run(("M0",), "lionOPT")
        worker = window.worker or window.control_page._worker
        worker.cancelled.connect(lambda: captured.append("cancelled"))
        receiver = QLabel(parent=window)
        end = time.monotonic() + 5

        def press_escape():
            if (target / "ready").exists():
                box = app.activeModalWidget() if entry == "model_review" else None
                if entry != "model_review" or box is not None:
                    QTest.keyClick(box or receiver, Qt.Key.Key_Escape)
                    return
            if time.monotonic() < end:
                QTimer.singleShot(10, press_escape)
            else:
                worker.cancel()
                if app.activeModalWidget() is not None:
                    app.activeModalWidget().reject()

        QTimer.singleShot(0, press_escape)
        assert _pump(app, worker, timeout=8)
        assert worker.cancel_requested
        assert captured == ["cancelled"]
        assert time.monotonic() < end
        assert not window._busy and not window.control_page._busy
        assert not window.run_timer.isActive()
        assert previous.read_text(encoding="utf-8") == '{"comparison": []}'
        assert not list(target.glob(".lion-run-*"))
        if entry in ("main", "model_review"):
            assert run_history.load(target)[-1]["status"] == "cancelled"
    finally:
        window.dirty = False
        window.close()


def test_audit_and_dispatch_publish_only_completed_work_and_reuse_cache(app, tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    project = project_store.open_project(target)
    audit = workers.AuditWorker(project, target)
    audited = []
    audit.succeeded.connect(audited.append)
    audit.start()
    assert _pump(app, audit)
    assert Path(audited[0]["workbook"]).is_file()

    def calculate():
        worker = workers.CalculateWorker(target, ("M0",))
        worker.project = project
        reports = []
        worker.succeeded.connect(reports.append)
        worker.start()
        assert _pump(app, worker)
        return reports[0]

    first = calculate()
    assert first["comparison"][0]["mode"] == "M0"
    assert (target / "output" / "M0" / "result_cache.json").is_file()
    assert calculate()["reused_modes"] == ["M0"]
    assert not list(target.glob(".lion-run-*"))


def test_stale_backup_without_pending_marker_cannot_replace_saved_output(tmp_path):
    target = tmp_path / "工程"
    project_store.create(target, target.name)
    output = _seed_output(target, "current saved result")
    backup = result_service.backup_dir(target)
    backup.mkdir()
    (backup / "mode_comparison.json").write_text("stale result", encoding="utf-8")
    result_service.restore_saved_results(target)
    assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "current saved result"


def test_prepare_unsaved_results_replaces_orphan_backup_with_current_result(tmp_path):
    target = tmp_path / "工程"
    project_store.create(target, target.name)
    output = _seed_output(target, "current")
    orphan = result_service.backup_dir(target)
    orphan.mkdir()
    (orphan / "mode_comparison.json").write_text("stale", encoding="utf-8")
    assert result_service.prepare_unsaved_results(target)
    assert result_service.pending_marker_path(target).is_file()
    _seed_output(target, "unsaved")
    assert result_service.prepare_unsaved_results(target)
    result_service.restore_saved_results(target)
    assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "current"


def test_save_completed_before_marker_cleanup_preserves_new_output(tmp_path):
    target = tmp_path / "工程"
    project = project_store.create(target, target.name)
    output = _seed_output(target, "saved")
    assert result_service.prepare_unsaved_results(target)
    _seed_output(target, "new valid result")
    # Simulate a crash after persisting project.json but before removing the marker.
    project["system"]["flow_model_alpha"] = .72
    project_store.save(project, target)
    result_service.restore_saved_results(target)
    assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "new valid result"
    assert not result_service.pending_marker_path(target).exists()
    assert not result_service.backup_dir(target).exists()


def test_prepare_unsaved_results_backup_failure_keeps_current_output(tmp_path, monkeypatch):
    target = tmp_path / "工程"
    project_store.create(target, target.name)
    output = _seed_output(target, "saved")
    def fail(*args, **kwargs):
        raise OSError("backup failed")
    monkeypatch.setattr(result_service.shutil, "copytree", fail)
    assert not result_service.prepare_unsaved_results(target)
    assert not result_service.pending_marker_path(target).exists()
    assert (output / "mode_comparison.json").read_text(encoding="utf-8") == "saved"


@pytest.mark.parametrize("has_previous", [True, False])
def test_save_as_transfers_latest_and_restores_original(app, tmp_path, monkeypatch, has_previous):
    source = tmp_path / "原工程"
    target = tmp_path / "新工程"
    project_store.create(source, source.name)
    window = MainWindow(str(source))
    window.recent_file = tmp_path / "recent.json"
    original = project_store.find_project_file(source).read_bytes()
    try:
        if has_previous:
            _seed_output(source, '{"version": "saved"}')
        assert result_service.prepare_unsaved_results(source)
        _seed_output(source, '{"version": "latest"}')
        cache = source / "output" / "M2" / "result_cache.json"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"latest-cache")
        window.project["system"]["design_peak_load_kw"] = 1234.0
        window.mark_dirty()
        monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                            lambda *a, **k: (str(target.parent), target.name))
        assert window.save_as()
        assert window.root == target and not window.dirty
        assert project_store.find_project_file(source).read_bytes() == original
        assert project_store.open_project(target)["system"]["design_peak_load_kw"] == 1234.0
        assert (target / "output" / "M2" / "result_cache.json").read_bytes() == b"latest-cache"
        assert (target / "output" / "mode_comparison.json").read_text(encoding="utf-8") == '{"version": "latest"}'
        if has_previous:
            assert (source / "output" / "mode_comparison.json").read_text(encoding="utf-8") == '{"version": "saved"}'
            assert not cache.exists()
        else:
            assert not (source / "output").exists()
        for directory in (source, target):
            assert not result_service.pending_marker_path(directory).exists()
            assert not result_service.backup_dir(directory).exists()
    finally:
        window.dirty = False
        window.close()
        app.processEvents()

def test_save_as_publish_failure_keeps_source_transaction(app, tmp_path, monkeypatch):
    source = tmp_path / "源工程"
    target = tmp_path / "新工程"
    project_store.create(source, source.name)
    window = MainWindow(str(source))
    try:
        _seed_output(source, '{"version": "saved"}')
        assert result_service.prepare_unsaved_results(source)
        _seed_output(source, '{"version": "latest"}')
        window.mark_dirty()
        monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                            lambda *a, **k: (str(target.parent), target.name))
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Ok)
        def fail_publish(*args):
            raise OSError("simulated publish failure")
        monkeypatch.setattr(project_store, "publish_saved_project", fail_publish)
        assert not window.save_as()
        assert window.root == source and window.dirty
        assert not target.exists()
        assert result_service.pending_marker_path(source).is_file()
        assert (result_service.backup_dir(source) / "mode_comparison.json").read_text(encoding="utf-8") == '{"version": "saved"}'
        assert (source / "output" / "mode_comparison.json").read_text(encoding="utf-8") == '{"version": "latest"}'
    finally:
        window.dirty = False
        window.close()
        app.processEvents()


def test_project_name_is_only_excluded_fingerprint_value(tmp_path):
    """仅系统基础参数的项目名称值不参与指纹，其他内容继续校验。"""
    from openpyxl import Workbook
    path = tmp_path / "audit.xlsx"
    book = Workbook()
    system = book.active
    system.title = "系统与运行参数"
    equipment = book.create_sheet("设备配置")
    system.append(("基础", "项目名称", "项目甲", "—", "填写实际项目名称"))
    system.append(("基础", "系统设计峰值冷负荷", 500))
    equipment.append(("基础", "项目名称", "设备名称不例外"))
    def digest():
        book.save(path)
        return engine_runner._config_digest(path)
    original = digest()
    system["C1"] = "项目乙"
    assert digest() == original
    system["C1"] = None
    assert digest() == original
    system["C2"] = 501
    assert digest() != original
    system["C2"] = 500
    equipment["C1"] = "设备变化"
    assert digest() != original
    equipment["C1"] = "设备名称不例外"
    system["D1"] = "变更单位"
    assert digest() != original
    system["D1"] = "—"
    system["A1"] = "其他类别"
    assert digest() != original
    book.close()

def test_renamed_save_as_preserves_all_actual_mode_results(app, tmp_path, monkeypatch):
    from app.domain.modes import MODE_ORDER

    source = tmp_path / "原工程"
    target = tmp_path / "改名工程"
    shutil.copytree(EXAMPLE, source, ignore=shutil.ignore_patterns("output", "runs", "models"))
    project = project_store.open_project(source)
    project["project"]["name"] = source.name
    project["devices"] = [d for d in project["devices"]
                          if d["id"] in ("CH-01", "CHWP-01", "CWP-01", "CT-01", "LOAD-01")]
    project["system"]["design_peak_load_kw"] = 550.0  # matches the imported profile peak
    project["load"].update(source="import", file="two-hours.csv", active=True)
    (source / "input" / "Cooling Load" / "two-hours.csv").write_text(
        "时间,冷负荷,湿球温度,干球温度\n2026-07-01 08:00,500,25,32\n2026-07-01 09:00,550,25,32\n",
        encoding="utf-8-sig")
    project_store.save(project, source)
    audit_export.export(project, source)
    first = engine_adapter.calculate(source, MODE_ORDER)
    assert first["reused_modes"] == []
    assert all(r["valid_intervals"] == 2 for r in first["comparison"]), first["comparison"]
    original = {m: (source / "output" / m / "result_cache.json").read_bytes() for m in MODE_ORDER}
    window = MainWindow(str(source))
    window.recent_file = tmp_path / "recent.json"
    try:
        monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                            lambda *a, **k: (str(target.parent), target.name))
        assert window.save_as()
        assert window.root == target
    finally:
        window.dirty = False
        window.close()
        app.processEvents()
    copy = project_store.open_project(target)
    assert copy["project"]["name"] == target.name
    audit_export.export(copy, target)
    second = engine_adapter.calculate(target, MODE_ORDER)
    assert second["reused_modes"] == list(MODE_ORDER)
    assert {m: (target / "output" / m / "result_cache.json").read_bytes() for m in MODE_ORDER} == original
    assert {m: (source / "output" / m / "result_cache.json").read_bytes() for m in MODE_ORDER} == original
