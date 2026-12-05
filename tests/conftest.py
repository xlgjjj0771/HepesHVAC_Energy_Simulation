"""测试公共夹具。"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

sys.path.insert(0, str(BASE / "tests"))

from app.services import engine_adapter  # noqa: E402,F401


@pytest.fixture(autouse=True, scope="session")
def isolated_recent_projects(tmp_path_factory):
    """最近打开记录写入临时目录，避免测试污染仓库根目录。"""
    from app.ui import main_window

    target = tmp_path_factory.mktemp("recent") / "recent_projects.json"
    original = main_window.RECENT_PROJECTS_FILE
    main_window.RECENT_PROJECTS_FILE = target
    yield
    main_window.RECENT_PROJECTS_FILE = original


@pytest.fixture(autouse=True, scope="session")
def isolated_login_state(tmp_path_factory):
    """“记住我”状态写入临时目录，避免测试读取/污染本机登录记录。"""
    from app.services import login_state

    target = tmp_path_factory.mktemp("login_state") / "login_state.json"
    original = login_state.STATE_FILE
    login_state.STATE_FILE = target
    yield
    login_state.STATE_FILE = original


@pytest.fixture(autouse=True, scope="session")
def silenced_modal_message_boxes():
    """全局屏蔽模态消息框：warning/information/critical 直接返回 Ok，
    防止未被用例 mock 的模态弹窗在 offscreen 下 exec() 永久等待导致 pytest 挂死。
    需要断言弹窗行为的用例仍可用 monkeypatch 覆盖同名方法。"""
    from PySide6.QtWidgets import QMessageBox

    names = ("warning", "information", "critical")
    originals = {name: getattr(QMessageBox, name) for name in names}

    def _ok(*args, **kwargs):
        return QMessageBox.Ok

    for name in names:
        setattr(QMessageBox, name, _ok)
    yield
    for name, method in originals.items():
        setattr(QMessageBox, name, method)
