"""生成测试负荷的参数对话框。"""

from datetime import date
import tempfile
from pathlib import Path

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QDialog,
                               QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QVBoxLayout)

from app.ui.localization import chinese_message
from app.services import load_service
from app.ui.widgets import NumberBox
from app.ui.task_dialog import TaskFailed, run_file_task


class LoadGeneratorDialog(QDialog):
    def __init__(self, project, target_dir, parent=None):
        super().__init__(parent)
        self.target_dir = target_dir
        self.result = None
        self.setWindowTitle("生成测试负荷")
        self.setMinimumWidth(480)
        catalog = load_service.catalog()
        self.year = catalog["year"]
        self.provinces = catalog["provinces"]
        buildings = catalog["buildings"]

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"年份：{self.year}（生成后自动作为末端冷负荷生效）"))

        weather_box = QGroupBox("建筑与气象")
        weather_form = QFormLayout(weather_box)
        self.province = QComboBox()
        self.province.addItems(sorted(self.provinces))
        if "广西" in self.provinces:
            self.province.setCurrentText("广西")
        self.city = QComboBox()
        self.building = QComboBox()
        self.building.addItems(buildings)
        if "展览会场" in buildings:
            self.building.setCurrentText("展览会场")
        weather_form.addRow("省份", self.province)
        weather_form.addRow("城市", self.city)
        weather_form.addRow("建筑类型", self.building)
        layout.addWidget(weather_box)

        indoor_box = QGroupBox("室内设计参数")
        indoor_form = QFormLayout(indoor_box)
        self.indoor_t = NumberBox()
        self.indoor_t.setRange(15.0, 35.0)
        self.indoor_t.setDecimals(1)
        self.indoor_t.setValue(26.0)
        self.indoor_rh = NumberBox()
        self.indoor_rh.setRange(10.0, 90.0)
        self.indoor_rh.setDecimals(0)
        self.indoor_rh.setValue(50.0)
        indoor_form.addRow("室内温度（℃）", self.indoor_t)
        indoor_form.addRow("相对湿度（%）", self.indoor_rh)
        layout.addWidget(indoor_box)

        load_box = QGroupBox("负荷与时段")
        load_form = QFormLayout(load_box)
        self.peak = NumberBox()
        self.peak.setRange(0.1, 1e7)
        self.peak.setDecimals(1)
        peak = float(project["system"].get("design_peak_load_kw") or 0)
        self.peak.setValue(peak if peak > 0 else 1000.0)
        start, end = catalog["date_range"]
        self.start = QDateEdit(QDate(self.year, *start))
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("yyyy-MM-dd")
        self.end = QDateEdit(QDate(self.year, *end))
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("yyyy-MM-dd")
        for editor in (self.start, self.end):
            editor.setDateRange(QDate(self.year, 1, 1), QDate(self.year, 12, 31))
        self.all_day = QCheckBox("全天 24 h")
        on_hour, off_hour = catalog["operating_hours"]
        self.on_hour = NumberBox()
        self.on_hour.setRange(0, 23)
        self.on_hour.setDecimals(0)
        self.on_hour.setValue(on_hour)
        self.off_hour = NumberBox()
        self.off_hour.setRange(0, 23)
        self.off_hour.setDecimals(0)
        self.off_hour.setValue(off_hour)
        self.weekend_off = QCheckBox("周六、周日关机")
        self.weekend_off.setChecked(catalog["weekend_off"])
        self.all_day.toggled.connect(self._toggle_hours)
        load_form.addRow("峰值冷负荷（kW）", self.peak)
        load_form.addRow("起始日期", self.start)
        load_form.addRow("结束日期", self.end)
        load_form.addRow("", self.all_day)
        load_form.addRow("每日开机时刻", self.on_hour)
        load_form.addRow("每日关机时刻", self.off_hour)
        load_form.addRow("", self.weekend_off)
        layout.addWidget(load_box)

        self.province.currentTextChanged.connect(self._update_cities)
        self._update_cities(self.province.currentText())

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("生成")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_cities(self, province):
        names = self.provinces.get(province) or []
        self.city.clear()
        self.city.addItems(names)
        if "南宁" in names:
            self.city.setCurrentText("南宁")

    def _toggle_hours(self, enabled):
        if enabled:
            self.on_hour.setValue(0)
            self.off_hour.setValue(23)
        self.on_hour.setEnabled(not enabled)
        self.off_hour.setEnabled(not enabled)

    def accept(self):
        peak_kw = self.peak.value()
        if peak_kw <= 0:
            QMessageBox.warning(self, "参数无效", "峰值冷负荷必须大于 0")
            return
        start = date(self.start.date().year(), self.start.date().month(), self.start.date().day())
        end = date(self.end.date().year(), self.end.date().month(), self.end.date().day())
        if start > end:
            QMessageBox.warning(self, "参数无效", "起始日期不得晚于结束日期")
            return
        operating_start = None if self.all_day.isChecked() else int(self.on_hour.value())
        operating_end = None if self.all_day.isChecked() else int(self.off_hour.value())
        try:
            with tempfile.TemporaryDirectory(prefix=".lion-generate-", dir=self.target_dir) as directory:
                result = run_file_task(
                    self, "生成测试负荷", "generate_load", directory,
                    directory=directory, province=self.province.currentText(),
                    city=self.city.currentText(), building=self.building.currentText(),
                    indoor_t=self.indoor_t.value(), indoor_rh=self.indoor_rh.value(),
                    peak_kw=peak_kw, start_date=start.isoformat(), end_date=end.isoformat(),
                    operating_start=operating_start, operating_end=operating_end,
                    weekend_off=self.weekend_off.isChecked())
                if result is None:
                    return
                path = Path(result["path"])
                result["path"] = path.replace(Path(self.target_dir) / path.name)
        except (OSError, TaskFailed) as exc:
            QMessageBox.critical(self, "生成失败", chinese_message(exc))
            return
        self.result = result
        super().accept()


class LoadResultDialog(QDialog):
    """生成完成后的出口：导出、确认采用、或取消放弃本次数据。"""

    def __init__(self, path, summary, stats, parent=None, on_export=None):
        super().__init__(parent)
        self.path = path
        self.on_export = on_export
        self.setWindowTitle("测试负荷已生成")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        peak = summary.get("含开机增项的区间峰值(kW)")
        text = (f"文件：{path.name}\n"
                f"记录数：{stats['rows']} h；零负荷：{stats['zero_rows']} h；"
                f"时间断点：{stats['gaps']} 处\n"
                f"含开机增项的区间峰值：{float(peak):.2f} kW")
        message = QLabel(text)
        message.setWordWrap(True)
        layout.addWidget(message)
        note = QLabel("“确认”使该负荷生效并显示在主界面预览；"
                      "“取消”放弃本次生成的数据，工程负荷保持不变。")
        note.setWordWrap(True)
        note.setStyleSheet("color:#6b7280;")
        layout.addWidget(note)

        buttons = QHBoxLayout()
        export = QPushButton("导出测试负荷")
        confirm = QPushButton("确认")
        cancel = QPushButton("取消")
        export.clicked.connect(self._export)
        confirm.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(export)
        buttons.addWidget(confirm)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def _export(self):
        """导出到本地并停留在本窗口，便于继续确认或取消。"""
        if self.on_export:
            self.on_export(self.path)


class TerminalActionsDialog(QDialog):
    """末端负荷双击后的入口选择。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("末端负荷")
        self.setMinimumWidth(280)
        self.action = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("选择末端冷负荷数据入口："))
        for command, label in (("generate_load", "生成测试负荷"),
                               ("download_load_template", "下载负荷模板"),
                               ("import_load", "导入建筑负荷")):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, c=command: self._choose(c))
            layout.addWidget(button)
        close_box = QDialogButtonBox(QDialogButtonBox.Close)
        close_box.button(QDialogButtonBox.Close).setText("关闭")
        close_box.rejected.connect(self.reject)
        layout.addWidget(close_box)

    def _choose(self, command):
        self.action = command
        self.accept()
