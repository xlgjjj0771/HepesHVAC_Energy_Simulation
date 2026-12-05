"""在可取消的进度窗口中运行文件任务，子进程只写暂存文件。"""

import json
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QProcess, QProcessEnvironment, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout

from app.runtime import base_dir


class TaskFailed(ValueError):
    pass


class _TaskDialog(QDialog):
    def __init__(self, title, parent, workspace):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(320)
        self.setModal(True)
        self.workspace = workspace
        self.cancelled = False
        self.failure = None
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(base_dir()))
        env = QProcessEnvironment.systemEnvironment()
        for name in ("TEMP", "TMP", "TMPDIR"):
            env.insert(name, str(workspace))
        self.process.setProcessEnvironment(env)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)
        layout = QVBoxLayout(self)
        self.label = QLabel(f"{title}中，按 Esc 取消")
        layout.addWidget(self.label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        layout.addWidget(bar)
        self.stop = QPushButton("取消")
        self.stop.clicked.connect(self.reject)
        layout.addWidget(self.stop)

    def run(self):
        arguments = (["--file-task"] if getattr(sys, "frozen", False)
                     else ["-m", "app.services.file_task"])
        app = QApplication.instance()
        app.installEventFilter(self)
        try:
            self.process.start(sys.executable, arguments + [str(self.workspace)])
            if self.failure is None:
                self.exec()
        finally:
            app.removeEventFilter(self)
        if self.failure:
            raise TaskFailed(self.failure)
        if self.cancelled:
            return None
        try:
            result = json.loads((self.workspace / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TaskFailed("任务进程退出时未返回结果") from exc
        if "error" in result:
            raise TaskFailed(result["error"])
        return result["value"]

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and event.key() == Qt.Key.Key_Escape):
            if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
                self.reject()
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def reject(self):
        if self.cancelled:
            return
        self.cancelled = True
        self.label.setText("正在取消…")
        self.stop.setEnabled(False)
        if self.process.state() == QProcess.ProcessState.NotRunning:
            super().reject()
        else:
            self.process.kill()

    def _finished(self, code, _status):
        if self.cancelled:
            super().reject()
        elif code != 0:
            self.failure = f"任务进程异常退出（代码 {code}）"
            super().reject()
        else:
            self.accept()

    def _error(self, error):
        if error != QProcess.ProcessError.FailedToStart:
            return
        if not self.cancelled:
            self.failure = "无法启动任务进程"
        super().reject()


def run_file_task(parent, title, operation, workspace, **arguments):
    """返回子进程结果，取消时返回 None。暂存目录的生命周期由调用者管理。"""
    workspace = Path(workspace).resolve()
    (workspace / "request.json").write_text(json.dumps(
        {"operation": operation, "arguments": arguments}, ensure_ascii=False), encoding="utf-8")
    dialog = _TaskDialog(title, parent, workspace)
    try:
        return dialog.run()
    finally:
        dialog.deleteLater()


def export_file_task(parent, title, operation, target, **arguments):
    target = Path(target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".lion-export-", dir=target.parent) as directory:
        staged = Path(directory) / target.name
        result = run_file_task(parent, title, operation, directory, target=str(staged), **arguments)
        if result is not None:
            os.replace(staged, target)
        return result
