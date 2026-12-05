"""工程列表（打开工程）测试。"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox  # noqa: E402

from app.services import project_store  # noqa: E402
from app.ui import main_window as module  # noqa: E402
from app.ui.project_dialog import (ProjectListDialog, forget_recent,  # noqa: E402
                                   load_recent, remember_recent)


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def _make_project(root, name):
    directory = Path(root) / name
    project_store.create(directory, name)
    return directory


def test_recent_roundtrip(app, tmp_path):
    recent = tmp_path / "recent.json"
    first = _make_project(tmp_path, "工程A")
    second = _make_project(tmp_path, "工程B")

    remember_recent(recent, first)
    remember_recent(recent, second)
    remember_recent(recent, first)               # 重复打开置顶且不重复

    assert [Path(item).name for item in load_recent(recent)] == ["工程A", "工程B"]
    forget_recent(recent, first)
    assert [Path(item).name for item in load_recent(recent)] == ["工程B"]


def test_dialog_lists_library_and_recent(app, tmp_path):
    library = tmp_path / "projects"
    library.mkdir()
    _make_project(library, "库内工程")
    outside = _make_project(tmp_path, "外部工程")
    recent = tmp_path / "recent.json"
    remember_recent(recent, outside)

    dialog = ProjectListDialog(library, recent)
    try:
        entries = {entry["name"]: entry["source"] for entry in dialog.entries}
        assert entries == {"库内工程": "工程库", "外部工程": "最近打开"}
        assert dialog.table.rowCount() == 2
    finally:
        dialog.close()


def test_dialog_open_returns_selected_directory(app, tmp_path):
    library = tmp_path / "projects"
    library.mkdir()
    target = _make_project(library, "待打开工程")

    dialog = ProjectListDialog(library, tmp_path / "recent.json")
    try:
        dialog.table.selectRow(0)
        dialog._open_selected()
        assert Path(dialog.selected).resolve() == target.resolve()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_management_dialog_new_project_button(app, tmp_path):
    dialog = ProjectListDialog(tmp_path / "projects", tmp_path / "recent.json",
                               management=True)
    try:
        assert dialog.windowTitle() == "工程管理"
        assert dialog.table.horizontalHeaderItem(0).text() == "工程名称"
        assert dialog.new_button.isVisible() is False  # 尚未显示对话框
        dialog.show()
        assert dialog.new_button.isVisible()
        assert not dialog.refresh_button.isVisible()
        dialog.new_button.click()
        assert dialog.new_requested
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_dialog_open_other_location(app, tmp_path, monkeypatch):
    """“其他工程…”可选择其他文件夹中的“工程名project.json”；选错文件提示且不关闭对话框。"""
    outside = _make_project(tmp_path, "外部工程")
    empty = tmp_path / "空文件夹"
    empty.mkdir()

    dialog = ProjectListDialog(tmp_path / "projects", tmp_path / "recent.json")
    try:
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName",
            staticmethod(lambda *args, **kwargs: (str(outside / "外部工程project.json"), "")))
        dialog._open_other()
        assert Path(dialog.selected).resolve() == outside.resolve()
        assert dialog.result() == QDialog.DialogCode.Accepted

        rejected = ProjectListDialog(tmp_path / "projects", tmp_path / "recent.json")
        try:
            monkeypatch.setattr(QMessageBox, "information",
                                staticmethod(lambda *args, **kwargs: QMessageBox.Ok))
            monkeypatch.setattr(
                QFileDialog, "getOpenFileName",
                staticmethod(lambda *args, **kwargs: (str(empty / "其他.txt"), "")))
            rejected._open_other()
            assert rejected.selected is None
            assert rejected.result() == QDialog.DialogCode.Rejected
        finally:
            rejected.close()
    finally:
        dialog.close()


def test_delete_blocks_current_project(app, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    target = _make_project(library, "当前工程")
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *args, **kwargs: QMessageBox.Ok))

    dialog = ProjectListDialog(library, tmp_path / "recent.json", current_root=target)
    try:
        dialog.table.selectRow(0)
        dialog._delete_selected()
        assert target.is_dir()
    finally:
        dialog.close()


def test_main_window_open_uses_project_list(app, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    target = _make_project(library, "待打开工程")
    recent = tmp_path / "recent.json"
    monkeypatch.setattr(module, "PROJECTS_DIR", library)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", recent)

    class _FakeDialog:
        def __init__(self, *args, **kwargs):
            self.selected = target

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(module, "ProjectListDialog", _FakeDialog)
    window = module.MainWindow()
    try:
        window.open_dialog()
        assert window.root is not None
        assert Path(window.root).resolve() == target.resolve()
        assert [Path(item).name for item in load_recent(recent)] == ["待打开工程"]
    finally:
        window.dirty = False
        window.close()


def test_file_menu_management_opens_new_project_flow(app, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")
    called = []

    class _FakeDialog:
        new_requested = True
        selected = None

        def __init__(self, *args, **kwargs):
            assert kwargs["management"] is True

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(module, "ProjectListDialog", _FakeDialog)
    window = module.MainWindow()
    try:
        monkeypatch.setattr(window, "new_project", lambda: called.append("new"))
        window.manage_projects_action.trigger()
        assert called == ["new"]
        assert "工程管理" in [action.text() for action in window.file_menu.actions()]
    finally:
        window.dirty = False
        window.close()
