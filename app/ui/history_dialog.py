"""任务历史窗口：查看历史运行并打开输出目录。"""

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from app.ui.localization import chinese_message
from app.domain.modes import mode_label
from app.services import result_service, run_history
from app.ui.result_dialog import ResultDialog

STATUS_LABELS = result_service.STATUS_LABELS

HEADERS = ("开始时间", "模式", "优化器", "状态", "总电耗（kWh）", "SCOP", "耗时（s）")


def _mode_lines(values):
    if not isinstance(values, dict) or not values:
        return "—"
    lines = []
    for mode, value in values.items():
        if value is None:
            lines.append(f"{mode} —")
        elif abs(value) >= 1:
            lines.append(f"{mode} {value:.2f}")
        else:
            lines.append(f"{mode} {value:.2g}")
    return "；".join(lines)


class HistoryDialog(QDialog):
    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.setWindowTitle("任务历史")
        self.resize(860, 420)
        self.records = list(reversed(run_history.load(self.root)))

        layout = QVBoxLayout(self)
        self.table = QTableWidget(len(self.records), len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, record in enumerate(self.records):
            values = (record.get("started_at") or "—",
                      "、".join(mode_label(mode) for mode in (record.get("modes") or [])) or "—",
                      record.get("optimizer") or "—",
                      STATUS_LABELS.get(record.get("status"), record.get("status") or "—"),
                      _mode_lines(record.get("total_energy_kwh")),
                      _mode_lines(record.get("scop")),
                      f"{float(record.get('duration_s') or 0):.2f}")
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        self.table.doubleClicked.connect(self._open_selected)
        layout.addWidget(self.table)

        buttons = QHBoxLayout()
        view_button = QPushButton("查看结果")
        view_button.clicked.connect(self._view_selected)
        open_button = QPushButton("打开输出目录")
        open_button.clicked.connect(self._open_selected)
        buttons.addWidget(view_button)
        buttons.addWidget(open_button)
        buttons.addStretch(1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("关闭")
        close.rejected.connect(self.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _folder(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.records):
            return None
        folder = self.records[row].get("output_dir")
        if not folder or not Path(folder).is_dir():
            QMessageBox.information(self, "输出目录不存在",
                                    "该次运行没有可打开的输出目录")
            return None
        return Path(folder)

    def _open_selected(self, *_args):
        folder = self._folder()
        if folder is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _view_selected(self, *_args):
        folder = self._folder()
        if folder is None:
            return
        try:
            dialog = ResultDialog(folder.parent, self)
        except result_service.ResultError as exc:
            QMessageBox.information(
                self, "无法查看结果",
                f"{chinese_message(exc)}\n\n注意：output/ 会被后续运行覆盖，历史记录只保存数值与目录。")
            return
        dialog.exec()
