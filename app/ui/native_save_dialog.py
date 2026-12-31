"""Windows Explorer native Save As, with the file-name label renamed to 工程名称.

The dialog chooses a project directory name, not a file to write. Intercept its
own Save command so an existing folder of that name is returned for the app's
explicit overwrite confirmation rather than opened by the Windows file picker.
The thread-local hook exists only while this dialog is shown.
"""
from pathlib import Path
import ctypes as c
from ctypes import wintypes as w
import uuid


def choose_project_location(parent, start, default_name):
    """Return (parent directory, project name), or None on cancel. Windows only."""
    ole = c.OleDLL("ole32")
    shell = c.OleDLL("shell32")
    ole.CoTaskMemFree.restype = None
    ole.OleUninitialize.restype = None
    user = c.WinDLL("user32", use_last_error=True)
    kernel = c.WinDLL("kernel32")
    controls = c.WinDLL("comctl32")
    guid_type = c.c_byte * 16
    def guid(value):
        return guid_type.from_buffer_copy(uuid.UUID(value).bytes_le)
    # CLSID_FileSaveDialog, IID_IFileSaveDialog, IID_IShellItem.
    clsid = guid("C0B4E2F3-BA21-4773-8DBA-335EC946EB8B")
    iid = guid("84BCCD23-5FDE-4CDB-AEA4-AF64B83D78AB")
    shell_iid = guid("43826D1E-E718-42EE-BC55-A1E261C37BFE")

    def com_call(obj, index, restype, types, *args):
        table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
        return c.WINFUNCTYPE(restype, c.c_void_p, *types)(table[index])(obj, *args)

    def checked(obj, index, types, *args):
        result = com_call(obj, index, c.c_long, types, *args)
        if result < 0:
            raise OSError(f"Windows 保存窗口 HRESULT 0x{result & 0xffffffff:08x}")
        return result

    def release(obj):
        if obj:
            com_call(obj, 2, w.ULONG, [])

    def string_result(obj, index, types=(), *args):
        raw = c.c_void_p()
        checked(obj, index, [*types, c.POINTER(c.c_void_p)], *args, c.byref(raw))
        try:
            return c.wstring_at(raw) if raw else ""
        finally:
            ole.CoTaskMemFree(raw)

    def folder_path(dialog, method):
        item = c.c_void_p()
        checked(dialog, method, [c.POINTER(c.c_void_p)], c.byref(item))
        try:
            # IShellItem::GetDisplayName(SIGDN_FILESYSPATH)
            return string_result(item, 5, [w.DWORD], 0x80058000)
        finally:
            release(item)

    hook_type = c.WINFUNCTYPE(c.c_ssize_t, c.c_int, w.WPARAM, w.LPARAM)
    subclass_type = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM,
                                c.c_size_t, c.c_size_t)
    user.SetWindowsHookExW.argtypes = [c.c_int, hook_type, w.HINSTANCE, w.DWORD]
    user.SetWindowsHookExW.restype = w.HANDLE
    user.CallNextHookEx.argtypes = [w.HANDLE, c.c_int, w.WPARAM, w.LPARAM]
    user.CallNextHookEx.restype = c.c_ssize_t
    user.UnhookWindowsHookEx.argtypes = [w.HANDLE]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
    user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    controls.SetWindowSubclass.argtypes = [w.HWND, subclass_type, c.c_size_t, c.c_size_t]
    controls.SetWindowSubclass.restype = w.BOOL
    controls.DefSubclassProc.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    controls.DefSubclassProc.restype = c.c_ssize_t
    controls.RemoveWindowSubclass.argtypes = [w.HWND, subclass_type, c.c_size_t]
    title = "另存为工程"
    dialog = c.c_void_p()
    hook_handle = None
    location = None
    callback_error = None
    # A native Save dialog owned by the main Qt window; only this thread and
    # this exact dialog title are observed by the temporary CBT hook.
    @subclass_type
    def window_proc(hwnd, msg, wp, lp, ident, data):
        nonlocal location, callback_error
        if msg == 0x0111 and wp & 0xffff == 1:  # WM_COMMAND, IDOK (Save)
            try:
                name = string_result(dialog, 16).strip()  # IFileDialog::GetFileName
                if name:
                    location = (folder_path(dialog, 13), name)  # GetFolder
                    user.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE, no file creation
                    return 0
            except Exception as exc:
                callback_error = exc
                user.PostMessageW(hwnd, 0x0010, 0, 0)
                return 0
        if msg == 0x0082:  # WM_NCDESTROY
            controls.RemoveWindowSubclass(hwnd, window_proc, 1)
        return controls.DefSubclassProc(hwnd, msg, wp, lp)

    @hook_type
    def activate_hook(code, wp, lp):
        nonlocal callback_error
        if code == 5:  # HCBT_ACTIVATE
            caption = c.create_unicode_buffer(256)
            user.GetWindowTextW(wp, caption, len(caption))
            if caption.value == title and not controls.SetWindowSubclass(wp, window_proc, 1, 0):
                callback_error = OSError("Windows 原生保存窗口未完成初始化")
                user.PostMessageW(wp, 0x0010, 0, 0)
        return user.CallNextHookEx(None, code, wp, lp)

    class FilterSpec(c.Structure):
        _fields_ = [("name", c.c_wchar_p), ("pattern", c.c_wchar_p)]

    # OleInitialize is balanced even if Qt already initialized this STA.
    ole.OleInitialize(None)
    try:
        ole.CoCreateInstance(c.byref(clsid), None, 1, c.byref(iid), c.byref(dialog))
        folder = c.c_void_p()
        shell.SHCreateItemFromParsingName(c.c_wchar_p(str(start)), None,
                                          c.byref(shell_iid), c.byref(folder))
        try:
            checked(dialog, 12, [c.c_void_p], folder)  # SetFolder
        finally:
            release(folder)
        options = w.DWORD()
        checked(dialog, 10, [c.POINTER(w.DWORD)], c.byref(options))
        # No OS overwrite prompt or file creation test; app validates the project.
        checked(dialog, 9, [w.DWORD], (options.value | 0x10000 | 0x40 | 0x02000000) & ~2)
        filters = (FilterSpec * 1)(FilterSpec("工程", "*"))
        checked(dialog, 4, [w.UINT, c.POINTER(FilterSpec)], 1, filters)
        checked(dialog, 15, [c.c_wchar_p], str(default_name or ""))
        checked(dialog, 17, [c.c_wchar_p], title)
        checked(dialog, 18, [c.c_wchar_p], "保存")
        checked(dialog, 19, [c.c_wchar_p], "工程名称")
        hook_handle = user.SetWindowsHookExW(5, activate_hook, None, kernel.GetCurrentThreadId())
        if not hook_handle:
            raise c.WinError(c.get_last_error())
        result = com_call(dialog, 3, c.c_long, [w.HWND], int(parent.winId()) if parent else None)
        if callback_error is not None:
            raise OSError(str(callback_error)) from callback_error
        if location is not None:
            return location
        if result == -2147023673:  # HRESULT_FROM_WIN32(ERROR_CANCELLED)
            return None
        if result < 0:
            raise OSError(f"Windows 保存窗口 HRESULT 0x{result & 0xffffffff:08x}")
        # File double-click can complete natively without the Save command.
        selected = Path(folder_path(dialog, 20))  # GetResult
        return str(selected.parent), selected.name
    finally:
        if hook_handle:
            user.UnhookWindowsHookEx(hook_handle)
        release(dialog)
        ole.OleUninitialize()
