"""后台任务：审核表生成与引擎预检、独立子进程计算。"""

import copy
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Lock

from PySide6.QtCore import QThread, Signal

from app.domain.modes import mode_label
from app.domain.schema import DEFAULT_OPTIMIZER
from app.runtime import base_dir
from app.services import task_files

BASE = base_dir()


def build_command(root, modes, optimizer):
    """计算子进程命令行；独立成函数便于测试替换。

    冻结后 `sys.executable` 是 GUI 程序本身，`-m` 不再可用，改由主程序
    识别 `--worker` 子命令进入子进程入口。
    """
    arguments = ["--root", str(root), "--modes", ",".join(modes),
                 "--optimizer", optimizer]
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker"] + arguments
    return [sys.executable, "-m", "app.services.engine_task"] + arguments


class CalculateWorker(QThread):
    """在独立子进程中审核并计算；取消即终止子进程。

    子进程按行输出 JSON 事件；C 级门禁需要确认时由主线程弹窗，
    再把决定经 stdin 回传给子进程（"2" 确认降B，其余中止）。
    """

    log = Signal(str)
    stage = Signal(str)
    audited = Signal(object)
    decision_required = Signal(object)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, root, modes, optimizer=DEFAULT_OPTIMIZER, parent=None):
        super().__init__(parent)
        self.root = Path(root).resolve()
        self.modes = tuple(modes)
        self.optimizer = optimizer
        self._process = None
        self._cancel_requested = False
        self._declined = False
        self._report = None
        self._lock = Lock()
        self._complete = False
        self.project = None
        self.audit_only = False
        self._error = None

    @property
    def cancel_requested(self):
        return self._cancel_requested

    @property
    def can_cancel(self):
        return not self._complete

    def run(self):
        try:
            # 工程同盘暂存，子进程退出后才将成果发布到原目录。
            with tempfile.TemporaryDirectory(prefix=".lion-run-", dir=self.root) as directory:
                workspace = Path(directory)
                self._run_process(workspace)
                with self._lock:
                    cancelled = self._cancel_requested or self._declined
                    self._complete = True
                if not cancelled and self._report is not None and self._error is None:
                    staged = workspace / "project"
                    if staged.is_dir():
                        task_files.publish_engine(staged, self.root)
            if cancelled:
                self.cancelled.emit()
            elif self._report is not None and self._error is None:
                self.succeeded.emit(self._report)
            else:
                self.failed.emit(self._error or "计算进程已退出，但未返回计算结果")
        except (OSError, ValueError) as exc:
            with self._lock:
                self._complete = True
            if self._cancel_requested:
                self.cancelled.emit()
            else:
                self.failed.emit(str(exc))

    def _run_process(self, workspace):
        if self._cancel_requested:
            return
        command = build_command(self.root, self.modes, self.optimizer)
        command += ["--workspace", str(workspace)]
        if self.project is not None:
            (workspace / "project.json").write_text(
                json.dumps(self.project, ensure_ascii=False), encoding="utf-8")
        if self.audit_only:
            command.append("--audit-only")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "TMP": str(workspace),
               "TEMP": str(workspace), "TMPDIR": str(workspace)}
        try:
            self._process = subprocess.Popen(
                command, cwd=str(BASE), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        except OSError as exc:
            self._error = f"无法启动计算进程：{exc}"
            return
        try:
            if self._cancel_requested:
                self._kill_process()
            for line in self._process.stdout:
                if self._cancel_requested:
                    break
                self._handle_line(line.strip())
            code = self._process.wait()
            if code and self._error is None:
                self._error = f"计算进程异常退出（代码 {code}）"
        finally:
            self._close_stdin()
            self._process.stdout.close()

    def _handle_line(self, line):
        if not line:
            return
        try:
            payload = json.loads(line)
        except ValueError:
            self.log.emit(line)
            return
        if not isinstance(payload, dict):
            self.log.emit(line)
            return
        event = payload.get("event")
        if event == "audit":
            self.audited.emit(payload.get("summary") or {})
        elif event == "decision_required":
            self.decision_required.emit(payload.get("reasons") or {})
        elif event == "progress":
            self.stage.emit(f"计算中：{'、'.join(f'{mode} {mode_label(mode)}' for mode in self.modes)}")
        elif event == "done":
            try:
                self._report = json.loads(Path(payload["result"]).read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError) as exc:
                self._error = f"读取计算结果失败：{exc}"
        elif event == "cancelled":
            self._declined = True
        elif event == "error":
            self._error = payload.get("message") or "计算失败"

    def decide(self, accepted):
        """C级降B答复：明确确认传"2"，拒绝传"1"。"""
        process = self._process
        if process is None or process.stdin is None:
            return
        try:
            process.stdin.write("2\n" if accepted else "1\n")
            process.stdin.flush()
        except (OSError, ValueError):
            pass

    def cancel(self):
        with self._lock:
            if self._complete or self._cancel_requested:
                return False
            self._cancel_requested = True
        self._kill_process()
        return True

    def _kill_process(self):
        process = self._process
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
            except ProcessLookupError:
                pass

    def _close_stdin(self):
        process = self._process
        if process is not None and process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                pass


class AuditWorker(CalculateWorker):
    """与计算共用可终止的进程和暂存工程。"""

    def __init__(self, project, root, parent=None):
        super().__init__(root, (), parent=parent)
        self.project = copy.deepcopy(project)
        self.audit_only = True
