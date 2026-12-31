"""工程列表对话框：从工程库与最近打开记录中选择要打开的工程。"""

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from app.ui.localization import chinese_message
from app.services.project_store import PROJECT_SUFFIX, find_project_file, is_project

RECENT_LIMIT = 10


def load_recent(path):
    """读取最近打开记录；文件缺失或损坏时返回空列表。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in data if isinstance(item, str)]


def _write_recent(path, entries):
    try:
        Path(path).write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
    except OSError:
        # 最近记录写入失败不影响工程打开
        pass


def remember_recent(path, directory):
    """把工程目录置顶写入最近记录，保留仍存在的历史工程。"""
    target = Path(directory).resolve()
    entries = [str(target)]
    for item in load_recent(path):
        try:
            resolved = Path(item).resolve()
        except OSError:
            continue
        if resolved != target and is_project(resolved):
            entries.append(str(resolved))
    _write_recent(path, entries[:RECENT_LIMIT])


def forget_recent(path, directory):
    """从最近记录中移除指定工程。"""
    target = Path(directory).resolve()
    entries = []
    for item in load_recent(path):
        try:
            resolved = Path(item).resolve()
        except OSError:
            continue
        if resolved != target:
            entries.append(str(resolved))
    _write_recent(path, entries)


def _within(directory, roots):
    """判断目录是否位于给定根目录之下。"""
    target = Path(directory).resolve()
    for root in roots:
        try:
            target.relative_to(root)
        except ValueError:
            continue
        return True
    return False


def select_save_as_target(parent, start):
    """先确定工程名，再选择父目录；不占用或覆盖已有目录。"""
    name, ok = QInputDialog.getText(parent, "另存为", "工程名称")
    if not ok:
        return None
    name = name.strip()
    if (not name or name.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", name.split(".")[0])):
        QMessageBox.warning(parent, "另存为", "请输入有效的工程名称，不能包含路径分隔符、非法字符或系统保留名称。")
        return None
    directory = QFileDialog.getExistingDirectory(parent, "选择工程存放地址", str(start))
    if not directory:
        return None
    try:
        target = Path(directory).resolve() / name
        if target.exists() or target.is_symlink():
            QMessageBox.warning(parent, "另存为", f"同名文件或文件夹已存在：{target}。请选择其他位置或名称。")
            return None
    except OSError as exc:
        QMessageBox.warning(parent, "另存为失败", chinese_message(exc))
        return None
    return target


class ProjectListDialog(QDialog):
    """列出工程库与最近打开的工程；打开返回所选目录，删除移除整个工程目录。"""

    HEADERS = ("工程名称", "位置", "最后修改", "来源")

    def __init__(self, projects_dir, recent_file, current_root=None, parent=None,
                 extra_dirs=(), delete_roots=None, management=False):
        super().__init__(parent)
        self.setWindowTitle("工程管理" if management else "打开工程")
        self.setMinimumSize(880, 420)
        self.projects_dirs = [Path(projects_dir), *(Path(item) for item in extra_dirs)]
        self.recent_file = Path(recent_file)
        self.current_root = Path(current_root).resolve() if current_root else None
        self.delete_roots = ([Path(item).resolve() for item in delete_roots]
                             if delete_roots is not None else None)
        self.selected = None
        self.new_requested = False
        self.entries = []

        layout = QVBoxLayout(self)
        hint = QLabel(f"工程库：{'；'.join(str(item) for item in self.projects_dirs)}"
                      "｜双击行或点击“打开”进入工程")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#6b7280;")
        if not management:
            layout.addWidget(hint)

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(list(self.HEADERS))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemDoubleClicked.connect(lambda *_: self._open_selected())
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.open_button = QPushButton("打开")
        self.delete_button = QPushButton("删除")
        self.refresh_button = QPushButton("刷新")
        self.other_button = QPushButton("其他工程…")
        self.new_button = QPushButton("新建工程…")
        row.addWidget(self.open_button)
        row.addWidget(self.delete_button)
        if management:
            row.addWidget(self.new_button)
        else:
            row.addWidget(self.refresh_button)
            row.addWidget(self.other_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.open_button.clicked.connect(self._open_selected)
        self.delete_button.clicked.connect(self._delete_selected)
        self.new_button.clicked.connect(self._new_project)
        self.refresh_button.clicked.connect(self.reload)
        self.other_button.clicked.connect(self._open_other)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.reload()

    # ---------- 列表 ----------

    def reload(self):
        """重新扫描工程库与最近记录，按最后修改时间倒序显示。"""
        found = {}
        for projects_dir in self.projects_dirs:
            if not projects_dir.is_dir():
                continue
            for project_file in projects_dir.rglob(f"*{PROJECT_SUFFIX}"):
                directory = project_file.parent
                try:
                    found[directory.resolve()] = (directory, "工程库")
                except OSError:
                    continue
        for item in load_recent(self.recent_file):
            directory = Path(item)
            if not is_project(directory):
                continue
            try:
                found.setdefault(directory.resolve(), (directory, "最近打开"))
            except OSError:
                continue

        entries = []
        for directory, source in found.values():
            name, note = directory.name, ""
            modified = 0.0
            try:
                project_file = find_project_file(directory)
                data = json.loads(project_file.read_text(encoding="utf-8"))
                name = ((data.get("project") or {}).get("name") or name).strip() or name
                modified = project_file.stat().st_mtime
            except (OSError, ValueError, AttributeError):
                note = "（无法读取工程文件）"
            entries.append({"directory": directory, "name": name,
                            "source": source + note, "modified": modified})
        entries.sort(key=lambda item: item["modified"], reverse=True)
        self.entries = entries
        self._fill_table()

    def _fill_table(self):
        self.table.setRowCount(len(self.entries))
        for index, entry in enumerate(self.entries):
            name = QTableWidgetItem(entry["name"])
            name.setData(Qt.UserRole, str(entry["directory"]))
            location = QTableWidgetItem(str(entry["directory"]))
            location.setToolTip(str(entry["directory"]))
            stamp = ("—" if not entry["modified"] else
                     datetime.fromtimestamp(entry["modified"]).strftime("%Y-%m-%d %H:%M:%S"))
            self.table.setItem(index, 0, name)
            self.table.setItem(index, 1, location)
            self.table.setItem(index, 2, QTableWidgetItem(stamp))
            self.table.setItem(index, 3, QTableWidgetItem(entry["source"]))
        if self.entries:
            self.table.selectRow(0)
        self.open_button.setEnabled(bool(self.entries))
        self.delete_button.setEnabled(bool(self.entries))

    def _selected_directory(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.entries):
            return None
        return self.entries[row]["directory"]

    # ---------- 操作 ----------

    def _open_selected(self):
        directory = self._selected_directory()
        if directory is None:
            return
        self.selected = directory
        self.accept()

    def _new_project(self):
        self.new_requested = True
        self.accept()

    def _open_other(self):
        """选择其他文件夹中的“工程名project.json”文件，打开该工程。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择其他工程的工程文件（工程名project.json）", "",
            "工程文件 (*project.json);;所有文件 (*)")
        if not path:
            return
        if not Path(path).name.lower().endswith(PROJECT_SUFFIX):
            QMessageBox.information(
                self, "打开工程",
                "所选文件不是工程文件，请选择工程目录中的“工程名project.json”文件。")
            return
        self.selected = Path(path).parent
        self.accept()

    def _delete_selected(self):
        directory = self._selected_directory()
        if directory is None:
            return
        if self.current_root is not None and Path(directory).resolve() == self.current_root:
            QMessageBox.information(self, "删除工程", "当前打开的工程不能删除，请先打开其他工程。")
            return
        if self.delete_roots is not None and not _within(directory, self.delete_roots):
            QMessageBox.information(self, "删除工程", "只能删除当前用户目录下的工程。")
            return
        answer = QMessageBox.question(
            self, "删除工程",
            f"将删除整个工程目录（含输入、模型与结果），不可恢复：\n{directory}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            QMessageBox.warning(self, "删除失败", chinese_message(exc))
            return
        forget_recent(self.recent_file, directory)
        self.reload()
