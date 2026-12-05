"""子进程入口：在独立进程中执行引擎审核与计算，父进程可强制终止。

事件以单行 JSON 写入 stdout，父进程逐行读取：
    {"event": "audit", "summary": {...}}
    {"event": "decision_required", "reasons": {...}}
    {"event": "progress", "stage": "calculate"}
    {"event": "done", "result": "<报告文件路径>"}
    {"event": "cancelled"}
    {"event": "error", "message": "..."}

C级四种方法均失败时等待父进程确认："2"表示确认降B重建，其他值中止。
"""

import argparse
import json
import sys
from pathlib import Path

from app.domain.schema import DEFAULT_OPTIMIZER


def _emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _review_reasons(inspection):
    """挑出需要用户确认的 C 级机组原因，供主线程弹窗展示。"""
    report = {}
    quality = inspection.get("model_quality") or {}
    for device_id, item in (quality.get("chillers") or {}).items():
        reasons = item.get("reasons") or []
        if reasons:
            report[device_id] = {"source_file": item.get("source_file"),
                                 "reasons": list(reasons),
                                 "downgrade_available": bool(quality.get("downgrade_available"))}
    return report


def _configure_pipes():
    # PyInstaller 的 Windows 窗口模式可能将 Python 标准流设为 None，
    # 父进程传入的 Win32 管道仍可通过标准句柄访问。
    if sys.platform == "win32" and any(stream is None for stream in (sys.stdin, sys.stdout, sys.stderr)):
        import ctypes
        import msvcrt
        import os
        from ctypes import wintypes

        get_handle = ctypes.WinDLL("kernel32", use_last_error=True).GetStdHandle
        get_handle.argtypes = [wintypes.DWORD]
        get_handle.restype = wintypes.HANDLE
        for name, identifier, flags, mode in (
                ("stdin", -10, os.O_RDONLY, "r"), ("stdout", -11, os.O_WRONLY, "w"),
                ("stderr", -12, os.O_WRONLY, "w")):
            if getattr(sys, name) is None:
                handle = get_handle(identifier)
                if handle not in (None, ctypes.c_void_p(-1).value):
                    fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
                    setattr(sys, name, os.fdopen(fd, mode, encoding="utf-8", closefd=False))
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main(argv=None):
    _configure_pipes()
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--modes", required=True)
    parser.add_argument("--optimizer", default=DEFAULT_OPTIMIZER)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--audit-only", action="store_true")
    args = parser.parse_args(argv)

    if args.audit_only and args.workspace is None:
        parser.error("--audit-only requires --workspace")
    root = Path(args.root)
    modes = tuple(mode.strip() for mode in args.modes.split(",") if mode.strip())
    try:
        from app.services import engine_adapter

        if args.workspace is not None:
            from app.services import audit_export, boundary_audit, task_files

            root = task_files.stage_engine(root, args.workspace, modes)
            config = args.workspace / "project.json"
            if args.audit_only or config.is_file():
                workbook = audit_export.export(json.loads(config.read_text(encoding="utf-8")), root)
        inspection = engine_adapter.audit(root)
        boundary_warnings = []
        if args.audit_only:
            boundary_warnings = boundary_audit.audit(
                json.loads((args.workspace / "project.json").read_text(encoding="utf-8")), root)
        if args.audit_only:
            report_path = args.workspace / "audit.json"
            report_path.write_text(json.dumps({
                "workbook": str(Path(args.root) / workbook.relative_to(root)),
                "inspection": inspection,
                "summary": engine_adapter.summarize(inspection),
                "boundary_warnings": boundary_warnings,
            }, ensure_ascii=False, default=str), encoding="utf-8")
            _emit({"event": "done", "result": str(report_path)})
            return 0
        _emit({"event": "audit", "summary": engine_adapter.summarize(inspection)})
        decision = None
        if engine_adapter.requires_model_decision(inspection):
            if not (inspection.get("model_quality") or {}).get("downgrade_available"):
                raise ValueError("C级模型需复核，已停止调度；四种方法尚未全部失败，不能确认降B。" +
                                 str(_review_reasons(inspection)))
            _emit({"event": "decision_required", "reasons": _review_reasons(inspection)})
            answer = sys.stdin.readline().strip()
            if answer != "2":
                _emit({"event": "cancelled"})
                return 0
            decision = "downgrade_to_b"
        _emit({"event": "progress", "stage": "calculate"})
        engine_adapter.calculate(root, modes, optimizer=args.optimizer,
                                 model_decision=decision)
        report_path = root / "output" / "mode_comparison.json"
        if not report_path.is_file():
            raise FileNotFoundError(f"引擎未生成模式对比结果：{report_path}")
        _emit({"event": "done", "result": str(report_path)})
        return 0
    except Exception as exc:  # 引擎会抛出多种 ValueError/OSError
        _emit({"event": "error", "message": str(exc)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
