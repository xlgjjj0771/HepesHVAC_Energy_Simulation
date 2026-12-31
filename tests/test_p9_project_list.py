"""工程列表（打开工程）测试。"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox  # noqa: E402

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


def test_save_as_dialog_has_directory_and_default_project_name(app, tmp_path):
    from app.ui.project_dialog import SaveAsDialog

    dialog = SaveAsDialog(None, tmp_path, "当前工程")
    try:
        dialog.show()
        app.processEvents()
        assert dialog.name_edit.isVisible()
        assert dialog.name_edit.text() == "当前工程"
        assert dialog.name_edit.objectName() == "fileNameEdit"
        assert dialog.labelText(QFileDialog.FileName) == "工程名称"
        assert dialog.acceptMode() == QFileDialog.AcceptSave
        assert Path(dialog.directory().absolutePath()) == tmp_path
        (tmp_path / "当前工程").mkdir()
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.location == (tmp_path.as_posix(), "当前工程")
    finally:
        dialog.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 原生对话框")
def test_save_as_uses_windows_native_picker_with_project_name(app, tmp_path, monkeypatch):
    from app.ui import native_save_dialog, project_dialog

    calls = []
    monkeypatch.setattr(project_dialog.QGuiApplication, "platformName", lambda: "windows")
    def select(parent, start, default_name):
        calls.append((start, default_name))
        return str(start), default_name
    monkeypatch.setattr(native_save_dialog, "choose_project_location", select)
    assert project_dialog._choose_save_as_location(None, tmp_path, "原工程") == (str(tmp_path), "原工程")
    assert calls == [(tmp_path, "原工程")]
    monkeypatch.setattr(native_save_dialog, "choose_project_location", lambda *a: None)
    assert project_dialog._choose_save_as_location(None, tmp_path, "原工程") is None


def test_save_as_browses_directory_and_keeps_default_name(app, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QListView
    from app.ui.project_dialog import SaveAsDialog

    folder = tmp_path / "其他目录"
    folder.mkdir()
    dialog = SaveAsDialog(None, tmp_path, "当前工程")
    try:
        dialog.show()
        view = dialog.findChild(QListView, "listView")
        index = None
        for _ in range(20):
            QTest.qWait(100)
            index = next((view.model().index(i, 0, view.rootIndex())
                          for i in range(view.model().rowCount(view.rootIndex()))
                          if view.model().index(i, 0, view.rootIndex()).data() == folder.name), None)
            if index is not None:
                break
        assert index is not None
        pos = view.visualRect(index).center()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=pos)
        QTest.qWait(100)
        assert Path(dialog.directory().absolutePath()) == folder
        assert dialog.isVisible() and dialog.location is None
        assert dialog.name_edit.text() == "当前工程"
        dialog.name_edit.setText("新工程")
        dialog.accept()
        assert dialog.location == (folder.as_posix(), "新工程")
    finally:
        dialog.close()


@pytest.mark.parametrize("name,accepted,existing,accept_overwrite,expected", [
    ("取消", False, None, False, None),
    ("", True, None, False, None),
    ("../越界", True, None, False, None),
    ("CON", True, None, False, None),
    ("工程.", True, None, False, None),
    ("已有", True, "directory", True, None),
    ("已有", True, "file", True, None),
    ("损坏工程", True, "invalid_project", True, None),
    ("已有工程", True, "project", False, None),
    ("已有工程", True, "project", True, True),
    ("新工程", True, None, False, False),
])
def test_save_as_target_dialog(app, tmp_path, monkeypatch, name, accepted,
                               existing, accept_overwrite, expected):
    from app.ui.project_dialog import select_save_as_target

    if existing == "directory":
        (tmp_path / name).mkdir()
    elif existing == "file":
        (tmp_path / name).write_text("original", encoding="utf-8")
    elif existing == "project":
        project_store.create(tmp_path / name, name)
    elif existing == "invalid_project":
        (tmp_path / name).mkdir()
        (tmp_path / name / (name + "project.json")).write_text("not-json", encoding="utf-8")
    questions = []
    monkeypatch.setattr("app.ui.project_dialog._choose_save_as_location",
                        lambda *a, **k: (str(tmp_path), name) if accepted else None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Ok)
    def question(*args):
        questions.append(args)
        assert args[-1] == QMessageBox.No
        return QMessageBox.Yes if accept_overwrite else QMessageBox.No
    monkeypatch.setattr(QMessageBox, "question", question)
    before = set(tmp_path.iterdir())
    result = select_save_as_target(None, tmp_path, "当前工程")
    assert result == (None if expected is None else (tmp_path / name, expected))
    assert set(tmp_path.iterdir()) == before
    assert len(questions) == (1 if existing == "project" else 0)
    if existing == "file":
        assert (tmp_path / name).read_text(encoding="utf-8") == "original"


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
