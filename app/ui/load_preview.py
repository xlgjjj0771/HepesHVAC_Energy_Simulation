"""主界面负荷与干湿球温度预览面板。"""

import bisect
import math

from PySide6.QtCharts import (QAreaSeries, QChart, QChartView, QDateTimeAxis, QLineSeries,
                              QSplineSeries, QValueAxis)
from PySide6.QtCore import QDateTime, QMargins, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel

LOAD_COLOR = "#1b6f85"
WET_COLOR = "#d08a24"
DRY_COLOR = "#b03a2e"
FULL_YEAR_HOURS = 8760
MIN_SPAN_MS = 2 * 3600 * 1000   # 时间轴最小可视跨度（2 小时）
EMPTY_TEXT = "尚未设置负荷：可生成测试负荷或导入建筑负荷"
SOURCE_LABELS = {"generated": "测试负荷生成", "import": "建筑负荷导入"}
CURVES = (("cooling", "冷负荷（kW）", LOAD_COLOR),
          ("wet", "湿球温度（℃）", WET_COLOR),
          ("dry", "干球温度（℃）", DRY_COLOR))


def _format(value):
    """按项目约定格式化：|x|≥1 保留 2 位小数，0<|x|<1 保留 2 位有效数字。"""
    if value == 0:
        return "0"
    return f"{value:.2f}" if abs(value) >= 1 else f"{value:.2g}"


def _msecs(stamp):
    return QDateTime.fromString(stamp.strftime("%Y-%m-%dT%H:%M:%S"),
                                Qt.ISODate).toMSecsSinceEpoch()


class _PreviewChartView(QChartView):
    """带悬停提示的图表视图：光标所在时刻显示冷负荷、干球与湿球温度。"""

    def __init__(self, panel):
        super().__init__()
        self._panel = panel
        self.setMouseTracking(True)
        # 自绘悬浮提示窗：QToolTip 由 Qt 应用层管理会在鼠标移动时提前消失，
        # 改用 Qt.ToolTip 浮窗由我们控制显隐，满足"停留 3 秒"。
        self._tip = QLabel(None, Qt.ToolTip)
        self._tip.setStyleSheet(
            "background:#ffffff;color:#1f2937;border:1px solid #cbd5e1;"
            "border-radius:4px;padding:4px 6px;")
        self._tip.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._tip.setAttribute(Qt.WA_ShowWithoutActivating)
        self._tip.hide()
        # 移出后停留 3 秒再隐藏的定时器；悬停期间 stop、移出后 start。
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(3000)
        self._hide_timer.timeout.connect(self._tip.hide)

    def mouseMoveEvent(self, event):
        panel = self._panel
        chart = self.chart()
        if chart is None:
            super().mouseMoveEvent(event)
            return
        plot = chart.plotArea()
        if not plot.contains(event.position()):
            # 光标不在绘图区内（如落在坐标轴、标题、空白处）时不显示悬停提示；
            # 必须直接返回，否则下方按位置插值的显示分支会重新把浮窗弹出来。
            self._hide_timer.stop()
            self._tip.hide()
            super().mouseMoveEvent(event)
            return
        if panel._time_axis is not None and panel._hover_points and plot.width() > 0:
            # mapToValue 依赖系列自身的轴映射，而面积曲线的边界系列不持有轴，
            # 会恒返回 (0,0)；这里改按绘图区横向位置在时间轴上线性插值。
            axis = panel._time_axis
            t0 = axis.min().toMSecsSinceEpoch()
            t1 = axis.max().toMSecsSinceEpoch()
            ratio = (event.position().x() - plot.left()) / plot.width()
            ms = t0 + ratio * (t1 - t0)
            points = panel._hover_points
            index = bisect.bisect_left(points, (ms,))
            if index >= len(points):
                index = len(points) - 1
            elif index > 0 and abs(ms - points[index][0]) > abs(ms - points[index - 1][0]):
                index -= 1
            ms, cooling, wet, dry = points[index]
            stamp = QDateTime.fromMSecsSinceEpoch(int(ms)).toString("yyyy-MM-dd HH:mm")
            lines = [f"{stamp}\n冷负荷：{_format(cooling)} kW"]
            if dry is not None:
                lines.append(f"干球温度：{_format(dry)} ℃")
            if wet is not None:
                lines.append(f"湿球温度：{_format(wet)} ℃")
            self._show_tip(event.globalPosition().toPoint(), "\n".join(lines))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        # 鼠标移出后 tooltip 继续停留 3 秒，便于阅读。
        self._hide_timer.start()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        """滚轮缩放时间轴：以光标所在时刻为锚点放大/缩小，不改变纵轴量程。"""
        panel = self._panel
        chart = self.chart()
        axis = panel._time_axis
        if chart is None or axis is None or panel._full_range is None:
            super().wheelEvent(event)
            return
        plot = chart.plotArea()
        if not plot.contains(event.position()) or plot.width() <= 0:
            super().wheelEvent(event)
            return
        full_start, full_end = panel._full_range
        full_span = full_end - full_start
        if full_span <= 0:
            super().wheelEvent(event)
            return
        start = axis.min().toMSecsSinceEpoch()
        span = axis.max().toMSecsSinceEpoch() - start
        # 上滚放大（跨度 ×0.8）、下滚缩小（×1.25），限制在 [最小跨度, 全量程]。
        factor = 0.8 if event.angleDelta().y() > 0 else 1.25
        new_span = min(full_span, max(MIN_SPAN_MS, span * factor))
        ratio = min(1.0, max(0.0, (event.position().x() - plot.left()) / plot.width()))
        anchor = start + span * ratio
        new_start = anchor - new_span * ratio
        new_start = max(full_start, min(full_end - new_span, new_start))
        axis.setRange(QDateTime.fromMSecsSinceEpoch(int(new_start)),
                      QDateTime.fromMSecsSinceEpoch(int(new_start + new_span)))
        axis.setFormat(self._time_format(new_span))
        self._hide_timer.stop()
        self._tip.hide()
        event.accept()

    @staticmethod
    def _time_format(span_ms):
        """按可视跨度选择时间轴刻度格式，避免缩放到小时间尺度后标签重复。"""
        hours = span_ms / 3600000.0
        if hours <= 6:
            return "HH:mm"
        if hours <= 48:
            return "MM-dd HH:mm"
        return "MM-dd"

    def hideEvent(self, event):
        self._tip.hide()
        super().hideEvent(event)

    def _show_tip(self, global_pos, text):
        self._hide_timer.stop()
        self._tip.setText(text)
        self._tip.adjustSize()
        self._tip.move(global_pos.x() + 12, global_pos.y() + 16)
        self._tip.show()


class LoadPreviewPanel(QGroupBox):
    """展示当前活动负荷与干湿球温度；测试负荷与导入负荷互斥，只显示生效的那一份。"""

    def __init__(self, parent=None):
        super().__init__("负荷与干湿球温度预览", parent)
        # QAreaSeries 不持有上下边界曲线的所有权，需自行保活。
        self._series = []
        # 悬停提示的查找表：每条为 (毫秒时间戳, 冷负荷, 湿球, 干球)，按时间升序。
        self._hover_points = []
        # 悬停映射依赖的时间轴（每次 set 时更新）。
        self._time_axis = None
        # 时间轴全量程（毫秒），滚轮缩放的边界；每次 set 时更新。
        self._full_range = None
        self.chart_view = _PreviewChartView(self)
        self.chart_view.setRenderHint(QPainter.Antialiasing)
        self.chart_view.setFixedHeight(200)
        self.summary_label = QLabel(EMPTY_TEXT)
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("color:#6b7280;")
        # 提示信息置于曲线右侧：给出宽度区间，避免长文本把曲线挤窄。
        self.summary_label.setMinimumWidth(360)
        self.summary_label.setMaximumWidth(460)
        layout = QHBoxLayout(self)
        layout.addWidget(self.chart_view, 1)
        layout.addWidget(self.summary_label, 0, Qt.AlignTop)
        self.clear()

    def clear(self, message=EMPTY_TEXT):
        """无活动负荷或文件不可读时的空态。"""
        self._hover_points = []
        self._time_axis = None
        self._full_range = None
        self._apply(QChart(), message)

    def set_profile(self, name, source, stats, profile):
        """按抽样曲线绘制预览，并更新文件事实与质量提示。"""
        self._apply(self._chart(profile), self._summary(name, source, stats, profile))

    def _apply(self, chart, text):
        # 面板标题已说明内容，图表内不再重复标题，把高度留给曲线。
        chart.legend().setAlignment(Qt.AlignBottom)
        chart.setAnimationOptions(QChart.NoAnimation)
        previous = self.chart_view.chart()
        self.chart_view.setChart(chart)
        if previous is not None:
            previous.deleteLater()
        self.summary_label.setText(text)

    def _chart(self, profile):
        chart = QChart()
        # 默认边距与底部轴标题会把图表最小高度撑到 145，收紧后高度才降得下来。
        chart.setMargins(QMargins(4, 2, 4, 2))
        axis_time = QDateTimeAxis()
        axis_time.setFormat("MM-dd")
        axis_time.setTickCount(13)
        axis_load = QValueAxis()
        axis_load.setTitleText("冷负荷（kW）")
        axis_load.setLabelFormat("%.0f")
        axis_temp = QValueAxis()
        axis_temp.setTitleText("温度（℃）")
        axis_temp.setLabelFormat("%.0f")
        chart.addAxis(axis_time, Qt.AlignBottom)
        chart.addAxis(axis_load, Qt.AlignLeft)
        chart.addAxis(axis_temp, Qt.AlignRight)

        curves = profile["curves"]
        series: list = []
        upper = self._spline(curves["cooling"])
        lower = self._baseline(curves["cooling"])
        series += [upper, lower]
        area = QAreaSeries(upper, lower)
        area.setName(CURVES[0][1])
        area.setColor(QColor(27, 111, 133, 31))
        area.setBorderColor(QColor(LOAD_COLOR))
        chart.addSeries(area)
        area.attachAxis(axis_time)
        area.attachAxis(axis_load)

        temperature = []
        for key, label, color in CURVES[1:]:
            if key not in curves:
                continue
            line = self._spline(curves[key])
            line.setName(label)
            line.setColor(QColor(color))
            chart.addSeries(line)
            line.attachAxis(axis_time)
            line.attachAxis(axis_temp)
            temperature += curves[key]["values"]
        self._series = series

        stamps = [time for curve in curves.values() for time in curve["time"]]
        self._full_range = (_msecs(min(stamps)), _msecs(max(stamps)))
        axis_time.setRange(QDateTime.fromMSecsSinceEpoch(self._full_range[0]),
                           QDateTime.fromMSecsSinceEpoch(self._full_range[1]))
        peak = max(curves["cooling"]["values"])
        axis_load.setRange(0, peak * 1.05 if peak > 0 else 1)
        axis_temp.setRange(math.floor(min(temperature)) - 2, math.ceil(max(temperature)) + 2)

        # 悬停查找表：三条曲线共用同一组抽样索引，按位置直接取冷负荷/湿球/干球。
        wet_values = curves["wet"]["values"]
        dry_values = curves.get("dry", {}).get("values")
        self._hover_points = [
            (_msecs(t), *((cooling, wet_values[i],
                           dry_values[i] if dry_values is not None else None)))
            for i, (t, cooling) in enumerate(zip(curves["cooling"]["time"],
                                                 curves["cooling"]["values"]))
        ]
        self._time_axis = axis_time
        return chart

    @staticmethod
    def _spline(curve):
        series = QSplineSeries()
        series.append([QPointF(_msecs(stamp), value)
                       for stamp, value in zip(curve["time"], curve["values"])])
        return series

    @staticmethod
    def _baseline(curve):
        """面积填充的零基线。"""
        series = QLineSeries()
        series.append(QPointF(_msecs(curve["time"][0]), 0.0))
        series.append(QPointF(_msecs(curve["time"][-1]), 0.0))
        return series

    @staticmethod
    def _summary(name, source, stats, profile):
        rows, drawn, curves = profile["rows"], profile["points"], profile["curves"]
        label = SOURCE_LABELS.get(source, "负荷文件")
        lines = [f"数据源：{label}｜{name}",
                 f"记录数：{rows} h；零负荷：{stats['zero_rows']} h；时间断点：{stats['gaps']} 处",
                 f"区间峰值：{_format(max(curves['cooling']['values']))} kW",
                 (f"图形抽样：{drawn} / {rows} 点（LTTB 保峰值，不重复、不丢整点）"
                  if drawn < rows else f"图形全量绘制：{rows} 点")]
        if rows != FULL_YEAR_HOURS:
            lines.append(f"记录不足 {FULL_YEAR_HOURS} h，按文件真实记录绘制，不做重复填充。")
        text = (f"湿球温度：{_format(min(curves['wet']['values']))}"
                f" ～ {_format(max(curves['wet']['values']))} ℃")
        if "dry" in curves:
            text += (f"；干球温度：{_format(min(curves['dry']['values']))}"
                     f" ～ {_format(max(curves['dry']['values']))} ℃")
        else:
            text += "；文件无干球温度列"
        lines.append(text)
        if profile["dry_violations"]:
            lines.append(f"警告：{profile['dry_violations']} 条记录的干球温度低于湿球温度，请复核。")
        return "\n".join(lines)
