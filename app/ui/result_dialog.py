"""结果分析窗口：KPI 卡片、时序曲线、逐时段明细与模式对比。"""

import bisect
import json
from pathlib import Path

from PySide6.QtCharts import (QAreaSeries, QChart, QChartView, QDateTimeAxis, QLineSeries,
                              QSplineSeries, QValueAxis)
from PySide6.QtCore import (QDate, QDateTime, QMargins, QPointF, QSortFilterProxyModel,
                            QTimer, Qt)
from PySide6.QtGui import QColor, QFont, QPainter, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit, QDialog, QFileDialog,
                               QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton, QTabWidget,
                               QTableView, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from app.ui.localization import chinese_message
from app.domain.modes import MODE_TABLE
from app.services import report_export, result_service
from app.services.load_service import _lttb
from app.ui.chart_smoothing import smooth_points
from app.ui.task_dialog import TaskFailed, export_file_task

CHART_POINTS = 1500
MODE_COLORS = {
    "M0": "#7f8c8d", "M1": "#1b6f85", "M2": "#d08a24",
    "M3": "#2f7d4f", "M4": "#b03a2e",
}
DETAIL_HEADERS = [f"{label}\n{key}" for key, label in result_service.DETAIL_COLUMNS]
# COP 预览：表值为空（缺失或 None）时坐标值置 0，与冷负荷/功率预览图规则一致。
def _series_zeroed(series, key, count):
    values = series.get(key, [])
    return [0.0 if value is None else value for value in values] or [0.0] * count
KPI_CARDS = (
    ("total", "总电耗", "kWh"), ("cooling", "总冷负荷", "kWh"), ("scop", "SCOP", ""),
    ("saving", "相对 M0 节能率", "%"), ("intervals", "有效 / 排除时段", ""),
    ("chiller", "主机", "kWh"), ("chwp", "冷冻泵", "kWh"),
    ("cwp", "冷却泵", "kWh"), ("tower", "塔风机", "kWh"), ("startup", "其他电耗", "kWh"),
)


class _CurveChart(QChartView):
    """时间轴折线/堆叠面积图；点数过多时用 LTTB 抽样，仅影响绘图。

    悬停提示与主界面“负荷与干湿球温度预览”同逻辑：光标按时间轴位置取最近点，
    显示时间戳与各曲线数值；移出绘图区立即隐藏，离开图表后停留 3 秒再隐藏。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRenderHint(QPainter.Antialiasing)
        self.setMinimumHeight(260)
        self.setMouseTracking(True)
        self._series = []
        # 悬停提示查找表：[(毫秒时间戳, [(名称, 值, 单位), ...])]，按时间升序。
        self._hover_points = []
        # 悬停映射依赖的时间轴与左右轴单位（每次 render 时更新）。
        self._time_axis = None
        self._unit_left = ""
        self._unit_right = ""
        # 自绘悬浮提示窗：QToolTip 由 Qt 应用层管理会在鼠标移动时提前消失，
        # 改用 Qt.ToolTip 浮窗由我们控制显隐，满足“停留 3 秒”。
        self._tip = QLabel(None, Qt.ToolTip)
        self._tip.setStyleSheet(
            "background:#ffffff;color:#1f2937;border:1px solid #cbd5e1;"
            "border-radius:4px;padding:4px 6px;")
        self._tip.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._tip.setAttribute(Qt.WA_ShowWithoutActivating)
        self._tip.hide()
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(3000)
        self._hide_timer.timeout.connect(self._tip.hide)

    def mouseMoveEvent(self, event):
        chart = self.chart()
        if chart is None:
            super().mouseMoveEvent(event)
            return
        plot = chart.plotArea()
        if not plot.contains(event.position()):
            # 光标不在绘图区内（如落在坐标轴、标题、空白处）时不显示悬停提示；
            # 必须直接返回并立即隐藏，否则下方插值分支会重新把浮窗弹出来。
            self._hide_timer.stop()
            self._tip.hide()
            super().mouseMoveEvent(event)
            return
        if self._time_axis is not None and self._hover_points and plot.width() > 0:
            # 按绘图区横向位置在时间轴上线性插值，再取最近数据点。
            axis = self._time_axis
            t0 = axis.min().toMSecsSinceEpoch()
            t1 = axis.max().toMSecsSinceEpoch()
            ratio = (event.position().x() - plot.left()) / plot.width()
            ms = t0 + ratio * (t1 - t0)
            points = self._hover_points
            index = bisect.bisect_left(points, (ms,))
            if index >= len(points):
                index = len(points) - 1
            elif index > 0 and abs(ms - points[index][0]) > abs(ms - points[index - 1][0]):
                index -= 1
            stamp = QDateTime.fromMSecsSinceEpoch(
                int(points[index][0])).toString("yyyy-MM-dd HH:mm")
            lines = [stamp]
            for name, value, unit in points[index][1]:
                if value is None:
                    continue
                text = f"{name}：{result_service.format_value(value)}"
                if unit:
                    text += f" {unit}"
                lines.append(text)
            if len(lines) > 1:
                self._show_tip(event.globalPosition().toPoint(), "\n".join(lines))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        # 鼠标移出后 tooltip 继续停留 3 秒，便于阅读。
        self._hide_timer.start()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._tip.hide()
        super().hideEvent(event)

    def _show_tip(self, global_pos, text):
        self._hide_timer.stop()
        self._tip.setText(text)
        self._tip.adjustSize()
        self._tip.move(global_pos.x() + 12, global_pos.y() + 16)
        self._tip.show()

    @staticmethod
    def _axis_unit(title):
        """从轴标题括号提取单位，如“冷负荷（kW）”→ kW，“COP”→ 空。"""
        start = title.find("（")
        end = title.find("）")
        if start != -1 and end != -1:
            return title[start + 1:end]
        return ""

    def render(self, times, curves, left_title, right_title=None,
               stacked=False, from_zero=False, empty_text="无逐时段明细",
               time_format="MM-dd", smooth=False, line_width_scale=None,
               show_legend=True, zero_drop_scale=None):
        previous = self.chart()
        chart = QChart()
        chart.setAnimationOptions(QChart.NoAnimation)
        chart.legend().setAlignment(Qt.AlignBottom)
        chart.legend().setVisible(show_legend)
        chart.setMargins(QMargins(4, 2, 4, 2))
        self.setChart(chart)
        if previous is not None:
            previous.deleteLater()
        if not times or not curves:
            chart.setTitle(empty_text)
            self._hover_points = []
            self._time_axis = None
            return

        index = list(range(len(times)))
        if len(times) > CHART_POINTS:
            base = next((curve["values"] for curve in curves
                         if any(value is not None for value in curve["values"])),
                        [0.0] * len(times))
            index = _lttb([0.0 if value is None else value for value in base], CHART_POINTS)

        axis_time = QDateTimeAxis()
        axis_time.setFormat(time_format)
        axis_time.setTickCount(10)
        chart.addAxis(axis_time, Qt.AlignBottom)
        axis_left = QValueAxis()
        axis_left.setTitleText(left_title)
        axis_left.setLabelFormat("%.1f")
        chart.addAxis(axis_left, Qt.AlignLeft)
        axis_right = None
        if right_title:
            axis_right = QValueAxis()
            axis_right.setTitleText(right_title)
            axis_right.setLabelFormat("%.1f")
            chart.addAxis(axis_right, Qt.AlignRight)

        if stacked:
            totals = [0.0] * len(times)
            for curve in curves:
                values = [0.0 if value is None else float(value) for value in curve["values"]]
                upper = [totals[i] + values[i] for i in range(len(times))]
                upper_line = self._line(times, upper, index)
                lower_line = self._line(times, totals, index)
                # QAreaSeries 不持有边界曲线的所有权，必须自行保活。
                self._series += [upper_line, lower_line]
                area = QAreaSeries(upper_line, lower_line)
                color = QColor(curve["color"])
                fill = QColor(color)
                fill.setAlpha(150)
                area.setName(curve["name"])
                area.setColor(fill)
                area.setBorderColor(color)
                chart.addSeries(area)
                area.attachAxis(axis_time)
                area.attachAxis(axis_left)
                self._series.append(area)
                totals = upper
            plotted = totals
        else:
            plotted = []
            thick = []
            for curve in curves:
                line = self._line(times, curve["values"], index, smooth)
                line.setName(curve["name"])
                line.setColor(QColor(curve["color"]))
                chart.addSeries(line)
                if line_width_scale is not None:
                    # 主题在 addSeries 时写入默认线宽，必须在加入图表后再放大。
                    pen = line.pen()
                    pen.setWidthF(pen.widthF() * line_width_scale)
                    line.setPen(pen)
                line.attachAxis(axis_time)
                on_right = curve.get("axis") == "right" and axis_right is not None
                line.attachAxis(axis_right if on_right else axis_left)
                self._series.append(line)
                if not on_right:
                    plotted += [value for value in curve["values"] if value is not None]
                if zero_drop_scale:
                    # 非零连续段单独加粗；从数值落到 0 的过渡段仍由细线绘制。
                    for run in self._nonzero_runs(curve["values"], index):
                        wide = self._line(times, curve["values"], run)
                        wide.setName(curve["name"])
                        wide.setColor(QColor(curve["color"]))
                        chart.addSeries(wide)
                        pen = line.pen()
                        pen.setWidthF(pen.widthF() * zero_drop_scale)
                        wide.setPen(pen)
                        wide.attachAxis(axis_time)
                        wide.attachAxis(axis_right if on_right else axis_left)
                        self._series.append(wide)
                        thick.append(wide)
            for marker in chart.legend().markers():
                if marker.series() in thick:
                    marker.setVisible(False)

        stamps = [stamp for stamp in times if stamp is not None]
        if stamps:
            axis_time.setRange(
                QDateTime.fromMSecsSinceEpoch(int(stamps[0].timestamp() * 1000)),
                QDateTime.fromMSecsSinceEpoch(int(stamps[-1].timestamp() * 1000)))
        values = [float(value) for value in plotted if value is not None]
        if values:
            low, high = min(values), max(values)
            if from_zero:
                low = 0.0
            if high == low:
                high = low + 1.0
            padding = (high - low) * 0.06
            axis_left.setRange(low - (0 if from_zero else padding), high + padding)
        if axis_right is not None:
            right_values = [float(value) for curve in curves if curve.get("axis") == "right"
                            for value in curve["values"] if value is not None]
            if right_values:
                right_low, right_high = min(right_values), max(right_values)
                if right_high == right_low:
                    right_high = right_low + 1.0
                pad = (right_high - right_low) * 0.06
                axis_right.setRange(right_low - pad, right_high + pad)

        # 悬停查找表按全量时间点构建（不随 LTTB 抽样），供鼠标按时间轴位置取最近点；
        # 复用逻辑与主界面负荷预览一致。单位从轴标题括号中提取。
        self._time_axis = axis_time
        self._unit_left = self._axis_unit(left_title)
        self._unit_right = self._axis_unit(right_title) if right_title else ""
        self._hover_points = [
            (int(times[i].timestamp() * 1000),
             [(curve["name"],
               ("—" if curve.get("show_empty") and
                (i >= len(curve["values"]) or curve["values"][i] is None)
                else curve["values"][i] if i < len(curve["values"]) else None),
               self._unit_right if curve.get("axis") == "right" else self._unit_left)
              for curve in curves])
            for i in range(len(times)) if times[i] is not None
        ]

    @staticmethod
    def _nonzero_runs(values, index):
        """连续非零点的索引段（长度≥2）：只用于加粗曲线主体，不含落到 0 的过渡段。"""
        runs, run = [], []
        for i in index:
            value = values[i] if i < len(values) else None
            if value is not None and abs(float(value)) > 1e-12:
                run.append(i)
            else:
                if len(run) > 1:
                    runs.append(run)
                run = []
        if len(run) > 1:
            runs.append(run)
        return runs

    @staticmethod
    def _line(times, values, index, smooth=False):
        series = QSplineSeries() if smooth is True else QLineSeries()
        points = [QPointF(times[i].timestamp() * 1000, float(values[i]))
                  for i in index
                  if times[i] is not None and i < len(values) and values[i] is not None]
        if points:
            series.append(smooth_points(points, smooth) if isinstance(smooth, float) else points)
        return series


class _DetailFilter(QSortFilterProxyModel):
    """按日期区间过滤明细行；时间存在首列 UserRole 的 QDate 中。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.start = None
        self.end = None

    def set_range(self, start, end):
        self.start = start
        self.end = end
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        if self.start is None or self.end is None:
            return True
        item = self.sourceModel().item(source_row, 0)
        if item is None:
            return True
        date = item.data(Qt.UserRole)
        if not isinstance(date, QDate):
            return True
        return self.start <= date <= self.end


class _SortItem(QTableWidgetItem):
    def __init__(self, text, value=None):
        super().__init__(text)
        self.value = value
        self.setFlags(self.flags() & ~Qt.ItemIsEditable)

    def __lt__(self, other):
        if isinstance(other, _SortItem):
            if isinstance(self.value, (int, float)) and isinstance(other.value, (int, float)):
                return self.value < other.value
            return self.text() < other.text()
        return self.text() < other.text()


class ResultView(QWidget):
    """结果分析视图（可内嵌进页面，也可作为对话框内容）；root 为工程根目录，读取 `<root>/output/`。"""

    def __init__(self, root, parent=None, embedded=False):
        super().__init__(parent)
        self.embedded = embedded
        self.bundle = result_service.load_bundle(root)
        self.root = Path(root)
        self._detail_table = None

        layout = QVBoxLayout(self)
        layout.addLayout(self._build_header())
        layout.addWidget(self._build_kpi_box())

        self.tabs = QTabWidget()
        self.load_chart = _CurveChart()
        self.scop_chart = _CurveChart()
        self.cop_chart = _CurveChart()
        self.temp_chart = _CurveChart()
        for title, widget in (("负荷与温湿度", self.load_chart), ("全年 SCOP", self.scop_chart),
                              ("主机组合 COP", self.cop_chart), ("水温", self.temp_chart)):
            page = QWidget()
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 0, 0, 0)
            page_layout.addWidget(widget)
            self.tabs.addTab(page, title)
        self.tabs.addTab(self._build_detail_page(), "时段明细")
        self.tabs.addTab(self._build_comparison_page(), "模式对比")
        layout.addWidget(self.tabs, 1)
        self.status_label = QLabel()
        self.status_label.setStyleSheet("color:#6b7280;")
        layout.addWidget(self.status_label)

        self._mode_changed()

    # ---------- 界面 ----------
    def _build_header(self):
        row = QHBoxLayout()
        title = QLabel("运行结果分析")
        title.setFont(QFont("Microsoft YaHei UI", 13, QFont.Bold))
        row.addWidget(title)
        row.addWidget(QLabel("模式"))
        self.mode_combo = QComboBox()
        available = set(self.bundle.modes)
        first_available = None
        for mode, label in MODE_TABLE:
            self.mode_combo.addItem(label, mode)
            index = self.mode_combo.count() - 1
            enabled = mode in available
            item = self.mode_combo.model().item(index)
            item.setEnabled(enabled)
            item.setForeground(QColor("#1f2937" if enabled else "#9ca3af"))
            if enabled and first_available is None:
                first_available = index
        if first_available is not None:
            self.mode_combo.setCurrentIndex(first_available)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        row.addWidget(self.mode_combo)
        row.addStretch(1)
        for label, kind in (("导出Excel运行分析详表", "excel"),
                            ("导出PDF运行分析报告", "pdf")):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, kind=kind: self._export(kind))
            row.addWidget(button)
        if not self.embedded:
            for label, handler in (("导出明细…", self._export_detail),
                                   ("打开输出目录", self._open_output)):
                button = QPushButton(label)
                button.clicked.connect(handler)
                row.addWidget(button)
            close = QPushButton("关闭")
            close.clicked.connect(self._on_close_requested)
            row.addWidget(close)
        return row

    def _on_close_requested(self):
        dlg = self.window()
        if isinstance(dlg, QDialog):
            dlg.accept()

    def _build_kpi_box(self):
        box = QFrame()
        box.setObjectName("kpiBox")
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        self.kpi_labels = {}
        for index, (key, title, unit) in enumerate(KPI_CARDS):
            card = QFrame()
            card.setObjectName("kpiCard")
            card.setStyleSheet(
                "#kpiCard{background:#f8fafc;border:1px solid #e5e7eb;border-radius:6px;}"
                "QLabel{background:transparent;border:none;}")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 6, 10, 6)
            caption = QLabel(title + (f"（{unit}）" if unit else ""))
            caption.setStyleSheet("color:#6b7280;")
            value = QLabel("—")
            value.setFont(QFont("Microsoft YaHei UI", 14, QFont.Bold))
            value.setStyleSheet("color:#1f2937;")
            card_layout.addWidget(caption)
            card_layout.addWidget(value)
            self.kpi_labels[key] = value
            grid.addWidget(card, index // 5, index % 5)
        return box

    def _build_detail_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        tools = QHBoxLayout()
        tools.addWidget(QLabel("起始日期"))
        self.start_date = QDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        tools.addWidget(self.start_date)
        tools.addWidget(QLabel("结束日期"))
        self.end_date = QDateEdit()
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("yyyy-MM-dd")
        tools.addWidget(self.end_date)
        apply_button = QPushButton("筛选")
        apply_button.clicked.connect(self._apply_filter)
        reset_button = QPushButton("重置")
        reset_button.clicked.connect(self._reset_filter)
        tools.addWidget(apply_button)
        tools.addWidget(reset_button)
        tools.addStretch(1)
        self.detail_count = QLabel("0 / 0 行")
        self.detail_count.setStyleSheet("color:#6b7280;")
        tools.addWidget(self.detail_count)
        layout.addLayout(tools)

        self.detail_model = QStandardItemModel(0, len(result_service.DETAIL_COLUMNS), self)
        self.detail_model.setHorizontalHeaderLabels(DETAIL_HEADERS)
        self.detail_proxy = _DetailFilter(self)
        self.detail_proxy.setSourceModel(self.detail_model)
        self.detail_proxy.setSortRole(Qt.UserRole)
        self.detail_view = QTableView()
        self.detail_view.setModel(self.detail_proxy)
        self.detail_view.setSortingEnabled(True)
        self.detail_view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.detail_view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.detail_view.verticalHeader().setVisible(False)
        self.detail_view.horizontalHeader().setStretchLastSection(True)
        self.detail_view.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.detail_view.doubleClicked.connect(self._show_detail)
        layout.addWidget(self.detail_view, 1)
        hint = QLabel("双击任意行查看该时段的全部字段（含内嵌 JSON）。筛选只影响本页与“导出明细”。")
        hint.setStyleSheet("color:#6b7280;")
        layout.addWidget(hint)
        return page

    def _build_comparison_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        columns = list(result_service.COMPARISON_COLUMNS)
        self.comparison_table = QTableWidget(len(self.bundle.comparison), len(columns))
        self.comparison_table.setHorizontalHeaderLabels([label for _key, label in columns])
        self.comparison_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.comparison_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.comparison_table.setSortingEnabled(False)
        self.comparison_table.verticalHeader().setVisible(False)
        self.comparison_table.horizontalHeader().setStretchLastSection(True)
        rows = self.bundle.comparison
        best = min((record.get("total_energy_kwh") for record in rows
                    if isinstance(record.get("total_energy_kwh"), (int, float))), default=None)
        for row, record in enumerate(rows):
            for column, (key, _label) in enumerate(columns):
                value = record.get(key)
                if key == "status":
                    text = result_service.STATUS_LABELS.get(value, value or "—")
                    item = _SortItem(text)
                elif key in result_service.COMPARISON_NUMERIC:
                    item = _SortItem(result_service.format_value(value), value)
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                else:
                    item = _SortItem(str(value) if value not in (None, "") else "—")
                if best is not None and record.get("total_energy_kwh") == best:
                    item.setBackground(QColor("#eaf4ec"))
                self.comparison_table.setItem(row, column, item)
        self.comparison_table.setSortingEnabled(True)
        self.comparison_table.resizeColumnsToContents()
        layout.addWidget(self.comparison_table, 1)
        note = QLabel("数值直接取自 mode_comparison.json；绿色行为本次总电耗最低模式。")
        note.setStyleSheet("color:#6b7280;")
        layout.addWidget(note)
        return page

    # ---------- 数据联动 ----------
    def _mode_changed(self, *_args):
        mode = self.mode_combo.currentData()
        if not mode:
            return
        result = self.bundle.result(mode)
        self._update_kpi(result)
        self._render_charts(result)
        self._fill_detail(result)
        kpi = result.kpi
        self.status_label.setText(
            f"状态：{result.status_label}｜有效 {result_service.format_count(kpi.get('valid_intervals'))}"
            f" / 排除 {result_service.format_count(kpi.get('excluded_intervals'))}"
            f"｜告警 {result_service.format_count(kpi.get('warning_count'))}"
            f"｜超载告警 {result_service.format_count(kpi.get('capacity_alert_count'))}"
            f"｜耗时 {result_service.format_value(kpi.get('calculation_time_s'))} s"
            f"｜输出：{result_service.output_dir(self.root)}")

    def _update_kpi(self, result):
        kpi = result.kpi
        values = {
            "total": result_service.format_value(kpi.get("total_energy_kwh")),
            "cooling": result_service.format_value(kpi.get("served_cooling_kwh")),
            "scop": result_service.format_value(kpi.get("scop")),
            "saving": (result_service.format_value(kpi.get("saving_vs_baseline_pct")) + "%"
                       if kpi.get("saving_vs_baseline_pct") is not None else "—"),
            "intervals": (f"{result_service.format_count(kpi.get('valid_intervals'))}"
                          f" / {result_service.format_count(kpi.get('excluded_intervals'))}"),
            "chiller": result_service.format_value(kpi.get("chiller_energy_kwh")),
            "chwp": result_service.format_value(kpi.get("chw_pump_energy_kwh")),
            "cwp": result_service.format_value(kpi.get("cw_pump_energy_kwh")),
            "tower": result_service.format_value(kpi.get("tower_fan_energy_kwh")),
            "startup": result_service.format_value(kpi.get("startup_energy_kwh")),
        }
        for key, label in self.kpi_labels.items():
            label.setText(values.get(key, "—"))

    def _render_charts(self, result):
        table = result.schedule
        if table is None:
            for chart in (self.load_chart, self.scop_chart, self.cop_chart, self.temp_chart):
                chart.render([], [], "", empty_text="未找到逐时段明细 CSV")
            return
        times = table.times()
        series = table.series()
        load_curves = [
            {"name": "冷负荷", "color": "#1b6f85", "values": series.get("load_kw", [])},
            {"name": "湿球温度", "color": "#d08a24", "values": series.get("wet_bulb_c", []),
             "axis": "right"},
        ]
        # 老结果文件没有干球温度列，此时不画该曲线。
        dry_bulb = series.get("dry_bulb_c") or []
        if any(value is not None for value in dry_bulb):
            load_curves.append({"name": "干球温度", "color": "#b03a2e",
                                "values": dry_bulb, "axis": "right"})
        self.load_chart.render(times, load_curves, "冷负荷（kW）", "温度（℃）")
        scop = series.get("system_cop", [])
        if any(value is not None for value in scop):
            self.scop_chart.render(times, [
                {"name": "系统 SCOP", "color": "#c2097d", "values": scop,
                 "show_empty": True},
            ], "系统 SCOP", from_zero=True, line_width_scale=2.0)
        else:
            self.scop_chart.render([], [], "系统 SCOP", empty_text="暂无有效SCOP数据")
        self.cop_chart.render(times, [
            {"name": "主机组合 COP", "color": "#2f7d4f",
             "values": _series_zeroed(series, "group_cop", len(times))},
        ], "主机组合 COP", from_zero=True)
        self.temp_chart.render(times, [
            {"name": "冷冻水供水", "color": "#1b6f85",
             "values": series.get("chw_supply_c", [])},
            {"name": "冷冻水回水", "color": "#5aa2b5",
             "values": series.get("chw_return_c", [])},
            {"name": "冷却水供水", "color": "#d08a24",
             "values": series.get("cw_supply_c", [])},
            {"name": "冷却水回水", "color": "#b03a2e",
             "values": series.get("cw_return_c", [])},
        ], "温度（℃）", line_width_scale=2.0)

    def _fill_detail(self, result):
        table = result.schedule
        self._detail_table = table
        model = QStandardItemModel(0, len(result_service.DETAIL_COLUMNS), self)
        model.setHorizontalHeaderLabels(DETAIL_HEADERS)
        if table is not None:
            for row in table.rows:
                items = []
                for column, (key, _label) in enumerate(result_service.DETAIL_COLUMNS):
                    raw = row.get(key) or ""
                    if column == 0:
                        date = result_service.parse_time(raw)
                        item = QStandardItem(raw or "—")
                        if date is not None:
                            item.setData(QDate(date.year, date.month, date.day), Qt.UserRole)
                        item.setData(raw, Qt.UserRole + 1)
                    elif key in result_service.DETAIL_NUMERIC:
                        value = result_service.numeric(raw)
                        item = QStandardItem(result_service.format_value(value))
                        item.setData(float("-inf") if value is None else value, Qt.UserRole)
                        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    else:
                        item = QStandardItem(raw or "—")
                        item.setData(raw, Qt.UserRole)
                    item.setEditable(False)
                    items.append(item)
                model.appendRow(items)
        self.detail_model = model
        self.detail_proxy.setSourceModel(model)
        self.detail_view.sortByColumn(0, Qt.AscendingOrder)
        self._set_date_bounds(table)
        self._apply_filter()

    def _set_date_bounds(self, table):
        dates = []
        if table is not None:
            dates = [stamp for stamp in table.times() if stamp is not None]
        if not dates:
            return
        first = QDate(dates[0].year, dates[0].month, dates[0].day)
        last = QDate(dates[-1].year, dates[-1].month, dates[-1].day)
        for editor in (self.start_date, self.end_date):
            editor.setDateRange(first, last)
        self.start_date.setDate(first)
        self.end_date.setDate(last)

    def _apply_filter(self):
        self.detail_proxy.set_range(self.start_date.date(), self.end_date.date())
        self._update_count()

    def _reset_filter(self):
        if self._detail_table is None:
            return
        dates = [stamp for stamp in self._detail_table.times() if stamp is not None]
        if not dates:
            return
        self.start_date.setDate(QDate(dates[0].year, dates[0].month, dates[0].day))
        self.end_date.setDate(QDate(dates[-1].year, dates[-1].month, dates[-1].day))
        self._apply_filter()

    def _update_count(self):
        self.detail_count.setText(
            f"{self.detail_proxy.rowCount()} / {len(self._detail_table.rows) if self._detail_table else 0} 行")

    def _show_detail(self, index):
        if self._detail_table is None:
            return
        source = self.detail_proxy.mapToSource(index)
        if not source.isValid() or source.row() >= len(self._detail_table.rows):
            return
        row = self._detail_table.rows[source.row()]
        lines = [f"{'中文/english':<40}值/value", "-" * 100]
        for cn, english in self._detail_table.labels:
            raw = row.get(english) or ""
            if str(raw).strip()[:1] in ("{", "["):
                try:
                    raw = json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
                except ValueError:
                    pass
            lines.append(f"{cn}/{english}\n{raw}\n")
        dialog = QDialog(self)
        dialog.setWindowTitle(f"时段详情 - {row.get('time', '')}")
        dialog.resize(760, 620)
        layout = QVBoxLayout(dialog)
        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setPlainText("\n".join(lines))
        layout.addWidget(viewer)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignRight)
        dialog.exec()

    # ---------- 导出 ----------
    def _export(self, kind):
        suffix = ".xlsx" if kind == "excel" else ".pdf"
        default = report_export.default_report_path(self.root, suffix)
        target, _ = QFileDialog.getSaveFileName(
            self, "导出报告", str(default), "Excel 工作簿 (*.xlsx)" if kind == "excel"
            else "PDF 文档 (*.pdf)")
        if not target:
            return
        try:
            if export_file_task(self, "导出报告", kind, target, root=str(self.root)) is None:
                return
        except (OSError, TaskFailed) as exc:
            QMessageBox.critical(self, "导出失败", chinese_message(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出到：\n{target}")

    def _export_detail(self):
        if self._detail_table is None:
            QMessageBox.information(self, "导出明细", "当前模式没有逐时段明细")
            return
        mode = self.mode_combo.currentData()
        target, _ = QFileDialog.getSaveFileName(
            self, "导出当前明细", str(result_service.report_dir(self.root) / f"明细_{mode}.csv"),
            "CSV 文件 (*.csv)")
        if not target:
            return
        indices = [self.detail_proxy.mapToSource(self.detail_proxy.index(row, 0)).row()
                   for row in range(self.detail_proxy.rowCount())]
        try:
            if export_file_task(self, "导出明细", "detail_csv", target,
                                source=str(self._detail_table.path.resolve()), indices=indices) is None:
                return
        except (OSError, TaskFailed) as exc:
            QMessageBox.critical(self, "导出失败", chinese_message(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出 {len(indices)} 行：\n{target}")

    def _open_output(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(result_service.output_dir(self.root))))


class ResultDialog(QDialog):
    """结果分析对话框：以弹窗方式包装 ResultView（菜单“结果分析…”等既有入口）。"""

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"结果分析 - {Path(root).name}")
        self.resize(1320, 880)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = ResultView(root, self)
        layout.addWidget(self.view)

    def __getattr__(self, name):
        # 属性/方法代理到内嵌视图，保持既有调用（tabs/kpi_labels/_apply_filter 等）不变。
        view = object.__getattribute__(self, "view")
        return getattr(view, name)
