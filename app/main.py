"""桌面程序入口。"""

import sys
from pathlib import Path

from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QDialog

from app.ui.login_dialog import LoginDialog
from app.ui.main_window import MainWindow
from app.ui.qt_chinese import install_chinese as _install_chinese

# 窗口与任务栏图标：优先使用指定图标文件，缺失时退回随包资源。
ICON_FILE = Path(r"C:\Users\Administrator\Desktop\HepesHVAC.ico")
APP_USER_MODEL_ID = "HepesHVAC.ColdHeatSourcePrediction"

STYLE = """
QWidget { background: #ffffff; color: #1f2937; }
QMainWindow, QScrollArea { background: #f8fafc; }
QGroupBox { border: 1px solid #e5e7eb; border-radius: 6px; margin-top: 10px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #374151; }
QPushButton { background: #1f6f8b; color: #ffffff; border: none; border-radius: 4px; padding: 6px 12px; }
QPushButton:hover { background: #185a72; }
QPushButton:disabled { background: #cbd5e1; }
QComboBox, QLineEdit {
    border: 1px solid #d1d5db; border-radius: 4px; padding: 4px 6px; background: #ffffff;
}
QDoubleSpinBox:disabled, QComboBox:disabled, QLineEdit:disabled {
    background-color: #e5e7eb; color: #9ca3af;
}
QToolBar { background: #ffffff; border-bottom: 1px solid #e5e7eb; spacing: 6px; padding: 4px; }
QMenuBar { background: #ffffff; }
QTableWidget { border: 1px solid #e5e7eb; gridline-color: #eef2f7; }
QHeaderView::section { background: #f1f5f9; border: none; padding: 4px; }
"""


def _icon_path():
    """图标定位：优先使用指定路径，缺失时退回随包资源（源码运行/打包后各自定位）。"""
    if ICON_FILE.is_file():
        return ICON_FILE
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "resources" / "HepesHVAC.ico"
    return Path(__file__).resolve().parent / "ui" / "resources" / "HepesHVAC.ico"


def _set_windows_app_id():
    """Windows 任务栏按 AppUserModelID 归组，不设置会被并入 python.exe 并显示其图标。"""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def _run_tool(script_path):
    """打包后由本程序充当宿主运行工具箱脚本（脚本随包放在 exe 同级的 tools 目录）。"""
    import runpy

    script = Path(script_path).resolve()
    if not script.is_file():
        print(f"未找到工具脚本：{script}", file=sys.stderr)
        return 1
    sys.path.insert(0, str(script.parent))
    runpy.run_path(str(script), run_name="__main__")
    return 0


def main():
    if "--tool" in sys.argv[1:]:
        # 冻结后没有独立解释器，工具箱模块由本程序的该分支宿主运行。
        index = sys.argv.index("--tool")
        if index + 1 >= len(sys.argv):
            sys.exit(2)
        sys.exit(_run_tool(sys.argv[index + 1]))
    if "--file-task" in sys.argv[1:]:
        from app.services.file_task import main as file_task_main

        sys.exit(file_task_main(sys.argv[sys.argv.index("--file-task") + 1:]))
    if "--worker" in sys.argv[1:]:
        # 冻结后 sys.executable 是 GUI 程序本身，计算子进程经此分支进入。
        from app.services.engine_task import main as worker_main

        arguments = [argument for argument in sys.argv[1:] if argument != "--worker"]
        sys.exit(worker_main(arguments))
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("HepesHVAC 空调冷源能耗仿真")
    icon_file = _icon_path()
    if icon_file.is_file():
        app.setWindowIcon(QIcon(str(icon_file)))
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(STYLE)
    _install_chinese(app)
    # 先弹登录界面；取消登录则直接退出，登录成功后再打开主界面。
    login = LoginDialog()
    if login.exec() != QDialog.DialogCode.Accepted:
        return
    window = MainWindow(username=login.username)
    window.show()
    if len(sys.argv) > 1:
        window.open_project(Path(sys.argv[1]))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
