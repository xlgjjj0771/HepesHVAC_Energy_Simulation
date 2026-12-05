"""独立 Tk 工具的可取消文件任务进度窗。"""

import json
import os
import subprocess
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from app.runtime import base_dir


def export_file_task(parent, title, operation, target, **arguments):
    target = Path(target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".lion-export-", dir=target.parent) as directory:
        workspace = Path(directory)
        staged = workspace / target.name
        (workspace / "request.json").write_text(json.dumps(
            {"operation": operation, "arguments": {**arguments, "target": str(staged)}},
            ensure_ascii=False), encoding="utf-8")
        command = ([sys.executable, "--file-task"] if getattr(sys, "frozen", False)
                   else [sys.executable, "-m", "app.services.file_task"])
        dialog = tk.Toplevel(parent)
        dialog.title(title)
        dialog.resizable(False, False)
        message = ttk.Label(dialog, text=f"{title}中，按 Esc 取消", padding=12)
        message.pack()
        cancelled = False
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = {**os.environ, "TMP": directory, "TEMP": directory, "TMPDIR": directory}
        try:
            process = subprocess.Popen([*command, directory], cwd=base_dir(),
                                       creationflags=flags, env=env)
        except OSError:
            dialog.destroy()
            raise

        def stop(_event=None):
            nonlocal cancelled
            cancelled = True
            message.configure(text="正在取消…")
            if process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            return "break"

        def poll():
            if process.poll() is None:
                dialog.after(20, poll)
            else:
                dialog.destroy()

        ttk.Button(dialog, text="取消", command=stop).pack(pady=(0, 10))
        dialog.bind("<Escape>", stop)
        dialog.protocol("WM_DELETE_WINDOW", stop)
        dialog.grab_set()
        dialog.focus_set()
        dialog.after(0, poll)
        try:
            parent.wait_window(dialog)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if cancelled:
            return None
        if process.returncode:
            raise ValueError(f"任务进程异常退出（代码 {process.returncode}）")
        result = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
        if "error" in result:
            raise ValueError(result["error"])
        staged.replace(target)
        return result["value"]
