"""V0.22.102：自动峰值、工程 JSON 落盘及失败保护回归。"""

import csv
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QGroupBox, QMessageBox, QPushButton

from app.services import project_store, load_service
from app.ui.main_window import MainWindow

EXAMPLE = Path(__file__).resolve().parents[1] / "projects" / "示例工程"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def project_copy(tmp_path):
    root = tmp_path / "回归工程"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("output", "runs"))
    return root


def write_load(path, peak_kw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(load_service.HEADERS)
        for hour in range(24):
            writer.writerow([1, 1, hour, peak_kw if hour == 12 else 100.0,
                             "", 30.0, 25.0])


def test_open_legacy_auto_peak_persists_to_json(app, tmp_path):
    root = project_copy(tmp_path)
    path = root / "input" / "Cooling Load" / "峰值回归.csv"
    write_load(path, 2023.0)
    project = project_store.open_project(root)
    project["load"] = {"source": "import", "file": path.name, "active": True}
    project["system"]["design_peak_load_kw"] = 1000.0
    project["system"]["design_peak_source"] = "auto"
    project_store.save(project, root)
    window = MainWindow(str(root))
    try:
        saved = project_store.open_project(root)
        assert saved["system"]["design_peak_load_kw"] == pytest.approx(2023.0)
        assert saved["system"]["design_peak_source"] == "auto"
        assert not window.dirty
    finally:
        window.dirty = False
        window.close()


def test_manual_peak_is_not_overwritten(app, tmp_path):
    root = project_copy(tmp_path)
    path = root / "input" / "Cooling Load" / "手工峰值回归.csv"
    write_load(path, 2200.0)
    project = project_store.open_project(root)
    project["load"] = {"source": "import", "file": path.name, "active": True}
    project["system"]["design_peak_load_kw"] = 900.0
    project["system"]["design_peak_source"] = "manual"
    project_store.save(project, root)
    window = MainWindow(str(root))
    try:
        saved = project_store.open_project(root)
        assert saved["system"]["design_peak_load_kw"] == pytest.approx(900.0)
        assert saved["system"]["design_peak_source"] == "manual"
    finally:
        window.dirty = False
        window.close()


def test_import_load_waits_for_manual_save(app, tmp_path, monkeypatch):
    root = project_copy(tmp_path)
    external = tmp_path / "待导入.csv"
    write_load(external, 1860.0)
    window = MainWindow(str(root))
    try:
        saved_before = project_store.open_project(root)
        monkeypatch.setattr(QFileDialog, "getOpenFileName",
                            lambda *_args, **_kwargs: (str(external), ""))
        monkeypatch.setattr(QMessageBox, "information",
                            lambda *_args, **_kwargs: None)
        window._import_load()
        assert window.dirty
        assert window.project["load"]["file"] == "待导入.xlsx"
        assert window.project["system"]["design_peak_load_kw"] == pytest.approx(1860.0)
        assert project_store.open_project(root)["load"] == saved_before["load"]
        assert window.save()
        saved = project_store.open_project(root)
        assert saved["load"]["file"] == "待导入.xlsx"
        assert saved["system"]["design_peak_source"] == "auto"
        assert saved["system"]["design_peak_load_kw"] == pytest.approx(1860.0)
        assert not window.dirty
    finally:
        window.dirty = False
        window.close()


def test_save_failure_keeps_confirm_available(app, tmp_path, monkeypatch):
    root = project_copy(tmp_path)
    window = MainWindow(str(root))
    try:
        monkeypatch.setattr(window, "_persist_confirmed", lambda: False)
        window.system_widgets["design_peak_load_kw"].setValue(1588.0)
        design = next(x for x in window.system_form_host.findChildren(QGroupBox)
                      if x.title() == "设计")
        button = next(x for x in design.findChildren(QPushButton)
                      if x.text() == "确定")
        button.click()
        assert button.isEnabled()
    finally:
        window.dirty = False
        window.close()
