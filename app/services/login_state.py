"""登录窗口“记住我”：用户名明文、密码经 Windows DPAPI 加密后保存在本机。"""

import base64
import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path

from app.runtime import base_dir

STATE_FILE = base_dir() / "login_state.json"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(raw):
    """把字节串包装成 DATA_BLOB，同时返回缓冲对象防止被回收。"""
    buffer = ctypes.create_string_buffer(raw, len(raw))
    return _DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _protect(text):
    """加密密码；非 Windows 环境退化为 Base64，仅用于测试运行。"""
    raw = text.encode("utf-8")
    if sys.platform != "win32":
        return base64.b64encode(raw).decode("ascii")
    source, _buffer = _blob(raw)
    output = _DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output)):
        return ""
    try:
        return base64.b64encode(ctypes.string_at(output.pbData, output.cbData)).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(output.pbData)


def _unprotect(text):
    if not text:
        return ""
    try:
        raw = base64.b64decode(text)
    except ValueError:
        return ""
    if sys.platform != "win32":
        return raw.decode("utf-8", "replace")
    source, _buffer = _blob(raw)
    output = _DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output)):
        return ""
    try:
        return ctypes.string_at(output.pbData, output.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(output.pbData)


def _path(path=None):
    return Path(path) if path is not None else Path(STATE_FILE)


def load_state(path=None):
    """读取记住的账号；未勾选、文件缺失或无法解密时返回空字典。"""
    try:
        data = json.loads(_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not data.get("remember"):
        return {}
    username = str(data.get("username") or "")
    password = _unprotect(str(data.get("password") or ""))
    return {"username": username, "password": password} if username else {}


def save_state(username, password, path=None):
    target = _path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"remember": True, "username": username,
                                  "password": _protect(password)},
                                 ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")


def clear_state(path=None):
    try:
        _path(path).unlink()
    except OSError:
        pass
