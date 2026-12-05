"""将程序诊断转换为中文提示，保留文件名与技术缩写。"""

import errno
import logging
import re
from zipfile import BadZipFile


_LOG = logging.getLogger(__name__)
_CHINESE = re.compile(r"[\u3400-\u9fff]")
_ENGLISH = re.compile(r"\b[A-Za-z][a-z]{2,}\b")
_TECHNICAL = {"Excel", "Python", "openpyxl", "sqlite", "kWh", "kPa", "json"}
_FILE = re.compile(r"[^\s：:，；（）()<>]+\.(?:xlsx|xls|csv|json|db|pdf|exe|py)\b", re.I)
_NAMED_FILE = re.compile(r"(?<=[\u3400-\u9fff]) +[A-Za-z0-9_. /\\-]+\.(?:xlsx|xls|csv|json|db|pdf)(?=：)", re.I)
_VALIDATION_LABELS = {"validation_after_calibration": "校准后验证", "validation": "验证集", "test": "测试集"}
_TRANSLATIONS = {
    "File is not a zip file": "文件不是有效的压缩格式，可能已损坏",
    "Permission denied": "访问被拒绝，请检查权限或文件是否已被占用",
    "No such file or directory": "找不到文件或目录",
    "database is locked": "数据库正在被占用",
    "file is not a database": "文件不是有效的数据库",
    "unable to open database file": "无法打开数据库文件",
    "Expecting value": "缺少有效数据",
    "could not convert string to float: ": "输入值无法转换为数字：",
    "Design flows must be positive finite numbers": "设计流量必须为大于零的有限数值",
    "Design head must be at least the fixed/static head; check m versus kPa":
        "设计扬程不得低于固定扬程或静扬程，请检查单位 m 和 kPa",
    "Design peak cooling load must be positive": "设计峰值冷负荷必须大于零",
    "There are no timed load intervals": "没有包含时间信息的负荷时段",
    "At least two source times are needed": "负荷表至少需要两个时间点",
    "Load time is repeated or reversed": "负荷时间重复或倒序",
    "Cooling load table is empty": "冷负荷表没有数据",
    "Minimum on/off hours must be finite and nonnegative": "最短启停时间必须为非负有限数值",
    "Active chillers, cooling-water pumps and towers must exist":
        "工程须配置可运行的冷水机组、冷却水泵和冷却塔",
    "Equipment configuration has missing column headers": "设备配置表缺少列标题",
    "Duplicate/reversed time at row ": "负荷时间重复或倒序，行号 ",
    "Interval shorter than minimum at row ": "负荷时段短于最小时间步长，行号 ",
    "Invalid equipment connection mode: ": "设备连接方式无效：",
    "Invalid standby flag: ": "设备备用标记无效：",
    "Duplicate control strategy: ": "控制策略重复：",
    "Invalid rated capacity: ": "额定制冷量无效：",
    "Invalid pump frequency limits: ": "水泵频率范围无效：",
    "Invalid tower frequency limits: ": "冷却塔风机频率范围无效：",
    "chw_delta_c": "冷冻水温差", "cw_delta_c": "冷却水温差",
}
_FILE_ERRORS = {
    errno.ENOENT: "找不到文件或目录",
    errno.EACCES: "访问被拒绝，请检查权限或文件是否已被占用",
    errno.EPERM: "当前没有执行此文件操作的权限",
    errno.EEXIST: "文件或目录已存在",
    errno.ENOSPC: "磁盘剩余空间不足",
    errno.ENOTDIR: "指定的路径不是目录",
    errno.EISDIR: "指定的路径是目录，请选择文件",
}


def chinese_message(message):
    """给界面返回中文说明，未知的外部诊断记录到日志。"""
    if isinstance(message, UnicodeError):
        return "文件文字编码无法读取，请检查文件编码。"
    if isinstance(message, BadZipFile):
        return "文件格式无效或已损坏，请检查原文件。"
    if isinstance(message, OSError) and message.errno in _FILE_ERRORS:
        text = _FILE_ERRORS[message.errno]
        return f"{text}。\n路径：{message.filename}" if message.filename else f"{text}。"
    original = text = str(message).strip()
    for source, translated in _TRANSLATIONS.items():
        text = text.replace(source, translated)
    text = re.sub(r"\b(validation_after_calibration|validation|test)(?= (?:COP |缺少验收指标))",
                  lambda match: _VALIDATION_LABELS[match[0]], text)

    def is_chinese(line):
        checked = _FILE.sub("", _NAMED_FILE.sub("", line))
        return _CHINESE.search(line) and all(
            word in _TECHNICAL for word in _ENGLISH.findall(checked))

    if _CHINESE.search(text) and all(
            is_chinese(line) or _FILE.fullmatch(line.strip())
            for line in text.splitlines() if line.strip()):
        return text
    _LOG.warning("界面收到未本地化的诊断：%s", original)
    # 外部库异常有时跟在本项目的中文说明之后，保留可读的说明。
    heading, separator, _ = text.partition("：")
    if separator and is_chinese(heading):
        return f"{heading}。请检查相关输入或文件后重试。"
    return "操作未能完成，请检查相关输入或文件后重试。"


def tk_notice(parent, title, message, *, confirm=None):
    """Tk 的程序内提示，按钮不依赖操作系统的显示语言。"""
    import tkinter as tk
    from tkinter import ttk

    window = tk.Toplevel(parent)
    window.withdraw()
    window.title(title)
    if parent.winfo_viewable():
        window.transient(parent)
    frame = ttk.Frame(window, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=message, wraplength=440, justify="left").pack(fill="x")
    accepted = False

    def accept():
        nonlocal accepted
        accepted = True
        window.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(pady=(12, 0))
    button = ttk.Button(buttons, text=confirm or "确定", command=accept)
    button.pack(side="left")
    default = button
    if confirm:
        default = ttk.Button(buttons, text="取消", command=window.destroy)
        default.pack(side="left", padx=(8, 0))
    window.bind("<Return>", lambda _event: default.invoke())
    window.bind("<Escape>", lambda _event: window.destroy())
    window.update_idletasks()
    x = (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2
    y = (window.winfo_screenheight() - window.winfo_reqheight()) // 2
    window.geometry(f"+{x}+{y}")
    previous_grab = parent.grab_current()
    window.deiconify()
    window.wait_visibility()
    window.grab_set()
    default.focus_set()
    window.wait_window()
    if previous_grab is not None and previous_grab.winfo_exists():
        previous_grab.grab_set()
    return accepted
