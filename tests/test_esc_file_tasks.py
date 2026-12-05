"""文件任务可以从聚焦控件取消，取消时保留既有成果。"""

import os
import sys
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from app.ui import task_dialog

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_escape_stops_active_file_task_and_preserves_previous_export(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    target = tmp_path / "报告.xlsx"
    target.write_bytes(b"old")
    script = tmp_path / "slow_task.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "workspace = Path(sys.argv[1])\n"
        "request = json.loads((workspace / 'request.json').read_text(encoding='utf-8'))\n"
        "Path(request['arguments']['target']).write_bytes(b'partial')\n"
        "time.sleep(60)\n", encoding="utf-8")

    start = task_dialog.QProcess.start

    def start_slow(process, _program, arguments):
        start(process, sys.executable, [str(script), arguments[-1]])

    monkeypatch.setattr(task_dialog.QProcess, "start", start_slow)
    parent = QDialog()
    end = time.monotonic() + 5
    pressed = []

    def press_escape():
        dialog = app.activeModalWidget()
        if isinstance(dialog, task_dialog._TaskDialog):
            if (dialog.workspace / target.name).is_file():
                pressed.append(True)
                QTest.keyClick(dialog.stop, Qt.Key.Key_Escape)
                return
            if time.monotonic() >= end:
                dialog.reject()
                return
        QTimer.singleShot(10, press_escape)

    QTimer.singleShot(0, press_escape)
    assert task_dialog.export_file_task(parent, "导出报告", "excel", target) is None
    assert pressed == [True]
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob(".lion-export-*"))
