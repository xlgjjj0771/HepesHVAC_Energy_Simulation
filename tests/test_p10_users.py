"""用户注册、登录校验与用户工程目录测试。"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from app.services import login_state, project_store, user_service  # noqa: E402
from app.ui import main_window as module  # noqa: E402
from app.ui.login_dialog import LoginDialog  # noqa: E402


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def users_file(tmp_path, monkeypatch):
    target = tmp_path / "users.json"
    monkeypatch.setattr(user_service, "USERS_FILE", target)
    return target


@pytest.fixture()
def state_file(tmp_path, monkeypatch):
    target = tmp_path / "login_state.json"
    monkeypatch.setattr(login_state, "STATE_FILE", target)
    return target


@pytest.fixture()
def credential_codec(monkeypatch):
    """测试业务往返，不依赖沙箱账户是否可调用 Windows DPAPI。"""
    monkeypatch.setattr(login_state, "_protect", lambda text: text[::-1])
    monkeypatch.setattr(login_state, "_unprotect", lambda text: text[::-1])


def test_admin_builtin_credentials(users_file):
    assert user_service.authenticate("hongtaoliu", "984943019")
    assert not user_service.authenticate("hongtaoliu", "wrong")
    assert not user_service.authenticate("hongtaoliu", "")
    assert user_service.is_admin("hongtaoliu")
    assert user_service.list_users()[0]["admin"] is True
    assert not users_file.exists()


def test_settings_auth_dialog_verifies_credentials(app, users_file):
    from PySide6.QtWidgets import QLabel, QLineEdit

    from app.ui.run_dialog import SettingsAuthDialog

    user_service.register("alice", "secret123")
    dialog = SettingsAuthDialog("alice", "冷却塔性能系数设置")
    assert dialog.username_edit.text() == "alice"
    assert dialog.password_edit.echoMode() == QLineEdit.Password
    assert any("冷却塔性能系数设置" in label.text() for label in dialog.findChildren(QLabel))

    dialog.password_edit.setText("wrong")
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted      # 密码错误不放行
    assert dialog.password_edit.text() == ""

    dialog.password_edit.setText("secret123")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    dialog.close()


def test_register_and_authenticate(users_file):
    user_service.register("alice", "secret123")
    assert user_service.authenticate("alice", "secret123")
    assert not user_service.authenticate("alice", "bad")
    assert not user_service.authenticate("alice", "secret1234")
    stored = users_file.read_text(encoding="utf-8")
    assert "secret123" not in stored
    assert [item["username"] for item in user_service.list_users()] == ["hongtaoliu", "alice"]


def test_register_rejects_invalid_input(users_file):
    with pytest.raises(user_service.UserError):
        user_service.register("hongtaoliu", "secret123")
    with pytest.raises(user_service.UserError):
        user_service.register("bob", "123")
    with pytest.raises(user_service.UserError):
        user_service.register("a/b", "secret123")
    with pytest.raises(user_service.UserError):
        user_service.register("x", "secret123")
    user_service.register("bob", "secret123")
    with pytest.raises(user_service.UserError):
        user_service.register("bob", "another123")


def test_reset_and_delete_user(users_file):
    user_service.register("carol", "secret123")
    user_service.reset_password("carol", "newpass456")
    assert user_service.authenticate("carol", "newpass456")
    assert not user_service.authenticate("carol", "secret123")

    user_service.delete_user("carol")
    assert not user_service.authenticate("carol", "newpass456")
    assert user_service.exists("hongtaoliu")
    assert not user_service.exists("carol")

    with pytest.raises(user_service.UserError):
        user_service.delete_user("hongtaoliu")
    with pytest.raises(user_service.UserError):
        user_service.reset_password("hongtaoliu", "newpass456")


def test_login_dialog_accepts_registered_user(app, users_file, monkeypatch):
    user_service.register("dave", "secret123")
    dialog = LoginDialog()
    try:
        dialog.username_edit.setText("dave")
        dialog.password_edit.setText("secret123")
        dialog._login()
        assert dialog.username == "dave"
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *args, **kwargs: QMessageBox.Ok))
    rejected = LoginDialog()
    try:
        rejected.username_edit.setText("dave")
        rejected.password_edit.setText("wrong")
        rejected._login()
        assert rejected.username is None
        assert rejected.result() != QDialog.DialogCode.Accepted
    finally:
        rejected.close()


def test_remember_state_roundtrip(state_file, credential_codec):
    login_state.save_state("alice", "secret123")
    assert login_state.load_state() == {"username": "alice", "password": "secret123"}
    assert "secret123" not in state_file.read_text(encoding="utf-8")
    login_state.clear_state()
    assert login_state.load_state() == {}
    assert not state_file.exists()


def test_login_dialog_remembers_credentials(app, users_file, state_file, credential_codec):
    dialog = LoginDialog()
    try:
        assert not dialog.remember_box.isChecked()
        dialog.username_edit.setText("hongtaoliu")
        dialog.password_edit.setText("984943019")
        dialog.remember_box.setChecked(True)
        dialog._login()
        assert dialog.username == "hongtaoliu"
        assert state_file.is_file()
    finally:
        dialog.close()
    assert login_state.load_state() == {"username": "hongtaoliu", "password": "984943019"}

    again = LoginDialog()
    try:
        assert again.username_edit.text() == "hongtaoliu"
        assert again.password_edit.text() == "984943019"
        assert again.remember_box.isChecked()
        again.remember_box.setChecked(False)
        again._login()
        assert not state_file.exists()
    finally:
        again.close()


def test_new_project_goes_to_user_folder(app, users_file, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    monkeypatch.setattr(module, "PROJECTS_DIR", library)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")
    monkeypatch.setattr(module.QInputDialog, "getText",
                        staticmethod(lambda *args, **kwargs: ("我的工程", True)))

    def _forbidden(*args, **kwargs):
        raise AssertionError("登录用户新建工程不应弹出目录选择框")

    monkeypatch.setattr(module.QFileDialog, "getExistingDirectory", staticmethod(_forbidden))

    window = module.MainWindow(username="alice")
    try:
        window.new_project()
        target = library / "alice" / "我的工程"
        assert (target / "我的工程project.json").is_file()
        assert Path(window.root).resolve() == target.resolve()
        assert window.username == "alice"
        assert (library / "alice" / "recent_projects.json").is_file()
    finally:
        window.dirty = False
        window.close()


def test_save_as_rejects_nonempty_external_folder(app, users_file, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    monkeypatch.setattr(module, "PROJECTS_DIR", library)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")
    source = library / "alice" / "源工程"
    project_store.create(source, "源工程")
    destination = tmp_path / "外部目录"
    destination.mkdir()
    existing = destination / "原有文件.txt"
    existing.write_text("原有内容", encoding="utf-8")
    monkeypatch.setattr(module.QInputDialog, "getText", lambda *a, **k: (destination.name, True))
    monkeypatch.setattr(module.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *args, **kwargs: str(destination.parent)))
    warnings = []
    monkeypatch.setattr(module.QMessageBox, "warning",
                        staticmethod(lambda *args, **kwargs: warnings.append(args[2])))

    window = module.MainWindow(str(source), username="alice")
    try:
        assert window.save_as() is False
        assert warnings and "同名" in warnings[-1]
        assert existing.read_text(encoding="utf-8") == "原有内容"
        assert not list(destination.glob("*project.json"))
    finally:
        window.dirty = False
        window.close()


def test_shared_dirs_only_top_level_projects(app, users_file, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    project_store.create(library / "示例工程", "示例工程")
    project_store.create(library / "alice" / "工程A", "工程A")
    monkeypatch.setattr(module, "PROJECTS_DIR", library)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")

    window = module.MainWindow(username="bob")
    try:
        assert [path.name for path in window._shared_project_dirs()] == ["示例工程"]
    finally:
        window.dirty = False
        window.close()


def test_login_dialog_has_logo(app, users_file):
    dialog = LoginDialog()
    try:
        pixmap = dialog.logo_label.pixmap()
        assert not pixmap.isNull()
        assert pixmap.width() == 64
    finally:
        dialog.close()


def test_set_user_after_startup(app, users_file, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    monkeypatch.setattr(module, "PROJECTS_DIR", library)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")

    window = module.MainWindow()
    try:
        assert window.username is None
        assert window.user_root.resolve() == library.resolve()
        window.set_user("alice")
        assert window.username == "alice"
        assert window.user_root.resolve() == (library / "alice").resolve()
        assert (library / "alice").is_dir()
        assert "alice" in window.windowTitle()
        assert not window.users_action.isVisible()

        window.set_user("hongtaoliu")
        assert window.users_action.isVisible()
        assert "hongtaoliu" in window.windowTitle()
    finally:
        window.dirty = False
        window.close()


def test_dialog_delete_limited_to_user_root(app, tmp_path, monkeypatch):
    from app.ui.project_dialog import ProjectListDialog

    library = tmp_path / "projects"
    library.mkdir()
    shared = library / "示例工程"
    project_store.create(shared, "示例工程")
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *args, **kwargs: QMessageBox.Ok))

    dialog = ProjectListDialog(library / "alice", tmp_path / "recent.json",
                               extra_dirs=[shared], delete_roots=[library / "alice"])
    try:
        row = next(index for index, entry in enumerate(dialog.entries)
                   if entry["name"] == "示例工程")
        dialog.table.selectRow(row)
        dialog._delete_selected()
        assert shared.is_dir()
    finally:
        dialog.close()


def test_admin_menu_has_user_management(app, users_file, tmp_path, monkeypatch):
    library = tmp_path / "projects"
    library.mkdir()
    monkeypatch.setattr(module, "PROJECTS_DIR", library)
    monkeypatch.setattr(module, "RECENT_PROJECTS_FILE", tmp_path / "recent.json")

    window = module.MainWindow(username="hongtaoliu")
    try:
        texts = [action.text() for action in window.file_menu.actions()]
        assert "用户管理…" in texts
        assert window.users_action.isVisible()
        assert window.user_root.resolve() == (library / "hongtaoliu").resolve()
    finally:
        window.dirty = False
        window.close()

    normal = module.MainWindow(username="alice")
    try:
        assert not normal.users_action.isVisible()
    finally:
        normal.dirty = False
        normal.close()
