"""Qt 标准对话框中文翻译。"""

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator


class _DialogTranslator(QTranslator):
    _BUTTONS = {
        "OK": "确定", "Cancel": "取消", "Yes": "是", "No": "否",
        "Save": "保存", "Save All": "全部保存", "Discard": "不保存", "Close": "关闭",
        "Open": "打开", "Retry": "重试", "Ignore": "忽略", "Abort": "中止",
        "Apply": "应用", "Reset": "重置", "Restore Defaults": "恢复默认值",
        "Help": "帮助", "Yes to All": "全部选择是", "No to All": "全部选择否",
    }
    _DETAILS = {"Show Details...": "显示详情…", "Hide Details...": "隐藏详情…"}
    _FILE = {
        "Open": "打开", "Save": "保存", "Select": "选择", "Choose": "选取",
        "Look in:": "查找范围：", "File name:": "文件名：", "Files of type:": "文件类型：",
        "All Files (*)": "所有文件 (*)", "New Folder": "新建文件夹",
        "Create New Folder": "新建文件夹", "Parent Directory": "上级目录",
        "Back": "后退", "Forward": "前进", "List View": "列表视图",
        "Detail View": "详细视图", "Files": "文件", "Sidebar": "侧栏",
        "Rename": "重命名", "Delete": "删除", "Show hidden files": "显示隐藏文件",
        "Go back": "后退", "Go forward": "前进",
        "Go to the parent directory": "转到上级目录", "Create a New Folder": "新建文件夹",
        "Change to list view mode": "切换为列表视图",
        "Change to detail view mode": "切换为详细视图",
        "List of places and bookmarks": "位置和书签列表",
        "%1 already exists.\nDo you want to replace it?": "%1 已存在。\n是否覆盖？",
        "%1\nFile not found.\nPlease verify the correct file name was given.":
            "%1\n找不到文件。\n请检查文件名。",
        "%1\nDirectory not found.\nPlease verify the correct directory name was given.":
            "%1\n找不到目录。\n请检查目录名。",
    }
    _COLUMNS = {"Name": "名称", "Size": "大小", "Type": "类型",
                "Date Modified": "修改日期", "Computer": "计算机"}

    def isEmpty(self):
        return False

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        entries = {"QPlatformTheme": self._BUTTONS, "QDialogButtonBox": self._BUTTONS,
                   "QMessageBox": self._DETAILS, "QFileDialog": self._FILE,
                   "QFileSystemModel": self._COLUMNS}.get(context, {})
        return entries.get(sourceText.replace("&", ""))


def install_chinese(app):
    QLocale.setDefault(QLocale("zh_CN"))
    app.installTranslator(_DialogTranslator(app))
    path = QLibraryInfo.path(QLibraryInfo.TranslationsPath)
    for name in ("qtbase_zh_CN", "qt_zh_CN"):
        translator = QTranslator(app)
        if translator.load(name, path):
            app.installTranslator(translator)
