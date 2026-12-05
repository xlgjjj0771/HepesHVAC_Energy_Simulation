"""方案展示页面：按月统计结果的图形化展示。

布局按已确认的规划图分区（内容画布约 1352 × 1028，放入纵向滚动区）：
- 顶部：控制模式选择区（单选）＋ 选择月份区（1~12 月彩色卡片）
- 中部：当月能效日历 ＋ 当日设备能耗曲线组
- 下一行：当月分项能耗饼图 ＋ 当月机房累计 SCOP 图 ＋ 当月多参数运行趋势图
- 底部：当月时段明细展示区

已接入按月聚合数据（日制冷量、日耗电量、日 SCOP、月累计 SCOP 与分项能耗占比）；
当日设备能耗曲线组由日历选中日驱动的 24h 逐时曲线；趋势图（Apache ECharts +
QWebEngineView）按“当月时段明细”的逐时段时点绘制 9 项参数，每条曲线独立 Y 轴
自适应缩放（刻度隐藏），功率与冷负荷以渐变面积填充。
"""

import json
import sys
from calendar import monthrange
from datetime import date, datetime, time
from pathlib import Path

from PySide6.QtCharts import QChart, QChartView, QPieSeries
from PySide6.QtCore import QDate, QMargins, QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFrame,
                               QGraphicsDropShadowEffect, QGridLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QScrollArea, QSizePolicy, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)
# WebEngine 要求共享 OpenGL 上下文，且必须在 QApplication 实例化之前设置；
# 本模块经 main_window 在创建 QApplication 前被导入，时机满足。
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
from PySide6.QtWebEngineWidgets import QWebEngineView  # noqa: E402

from app.services import result_service
from app.ui.result_dialog import _CurveChart
from app.ui.run_dialog import MODES

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
EMPTY_VALUE = "—"
DAILY_EMPTY_TEXT = "当日无逐时数据"
MONTH_EMPTY_TEXT = "当月无逐时数据"
DEFAULT_DAY = 15
DETAIL_VISIBLE_ROWS = 6
DAY_FIELDS = (("cooling", "制冷量"), ("energy", "耗电量"), ("scop", "SCOP"))
# 顶部统计卡：键、标题、单位、图标文件名（干球温度/相对湿度已按需求移除）。
STAT_ITEMS = (("chiller_cop", "累积主机COP", "", "累积主机COP.svg"),
              ("system_cop", "累积系统SCOP", "", "累积系统SCOP.svg"))


def _icon_path(name):
    """图标定位：源码运行取 app/ui/resources，冻结后取可执行文件同级 resources。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "resources" / name
    return Path(__file__).resolve().parent / "resources" / name


def _sum_kw(*values):
    """功率合计：全 None 返回 None（空载时段），其余 None 按 0 计。"""
    if all(value is None for value in values):
        return None
    return sum(value or 0.0 for value in values)


PIE_ITEMS = tuple((key, label) for key, _column, label in result_service.BREAKDOWN_ITEMS) + \
            (("startup", "其他"),)
# 当日设备能耗曲线：控件属性名、曲线名、颜色、daily_series 数据键。
DEVICE_CURVE_ITEMS = (("chiller_chart", "主机能耗", "#1b6f85", "chiller"),
                      ("chw_pump_chart", "冷冻泵能耗", "#5aa2b5", "chw_pump"),
                      ("cw_pump_chart", "冷却泵能耗", "#d08a24", "cw_pump"),
                      ("tower_chart", "冷却塔能耗", "#2f7d4f", "tower_fan"))


class _DayCard(QFrame):
    """日历中的单日卡片：日制冷量 / 日耗电量 / 日 SCOP，可点击选中。"""

    clicked = Signal(object)

    def __init__(self, date, parent=None):
        super().__init__(parent)
        self.date = date
        self._selected = False
        self.setObjectName("DayCard")
        self.setFrameShape(QFrame.StyledPanel)
        self.setMinimumSize(96, 98)
        self.setCursor(Qt.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)
        title = QLabel(f"{date.day()} 日")
        title.setStyleSheet("font-weight:600;")
        layout.addWidget(title)
        self.value_labels = {}
        for key, caption in DAY_FIELDS:
            label = QLabel(f"{caption} {EMPTY_VALUE}")
            label.setStyleSheet("color:#6b7280;")
            layout.addWidget(label)
            self.value_labels[key] = label
        layout.addStretch(1)
        self.set_selected(False)

    def set_values(self, cooling=None, energy=None, scop=None):
        """写入日制冷量、日耗电量与日 SCOP；None 显示占位符。"""
        for (key, caption), value in zip(DAY_FIELDS, (cooling, energy, scop)):
            self.value_labels[key].setText(
                f"{caption} {EMPTY_VALUE if value is None else value}")

    def set_selected(self, selected):
        self._selected = selected
        border = "#1f6f8b" if selected else "#e5e7eb"
        background = "#f0f8fb" if selected else "#ffffff"
        self.setStyleSheet(
            f"#DayCard {{ border:1px solid {border}; border-radius:6px; background:{background}; }}"
            "#DayCard QLabel { border:none; background:transparent; }")
        if selected:
            glow = QGraphicsDropShadowEffect(self)
            glow.setBlurRadius(28)
            glow.setOffset(0, 0)
            glow.setColor(QColor(31, 111, 139, 200))
            self.setGraphicsEffect(glow)
            # 选中卡片连同内容抬到最上层，光晕不被相邻卡片遮挡。
            self.raise_()
        else:
            self.setGraphicsEffect(None)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.date)
        super().mousePressEvent(event)


class _MonthCard(QFrame):
    """月份选择卡：单击即切换到对应月份。"""

    clicked = Signal(int)

    def __init__(self, month, color, parent=None):
        super().__init__(parent)
        self.month = month
        self._selected = False
        self._color = color
        self.setObjectName("MonthCard")
        self.setFrameShape(QFrame.StyledPanel)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(36, 34)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(0)
        self.title_label = QLabel(f"{month}月")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setStyleSheet("font-weight:600;")
        layout.addWidget(self.title_label)
        self.set_selected(False)

    def set_selected(self, selected):
        self._selected = selected
        color = QColor(self._color)
        fill = color.darker(105).name() if selected else color.lighter(165).name()
        border = color.darker(145).name() if selected else "#d1d5db"
        border_width = 4 if selected else 1
        text = "#ffffff" if selected else "#1f2937"
        self.setStyleSheet(
            f"#MonthCard {{ border:{border_width}px solid {border}; border-radius:8px; background:{fill}; }}"
            f"#MonthCard QLabel {{ border:none; background:transparent; color:{text}; }}")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.month)
        super().mousePressEvent(event)


class _StatCard(QFrame):
    """带图标的单值统计卡：图标 + 标题 + 大号数值 + 说明文字。"""

    def __init__(self, key, title, unit, icon_name=None, parent=None):
        super().__init__(parent)
        self.key = key
        self.unit = unit
        self.setObjectName("StatCard")
        self.setFrameShape(QFrame.StyledPanel)
        self.setMinimumWidth(190)
        self.setMinimumHeight(92)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)
        icon_label = QLabel()
        icon_label.setFixedSize(40, 40)
        if icon_name:
            icon_path = _icon_path(icon_name)
            if icon_path.exists():
                icon_label.setPixmap(QIcon(str(icon_path)).pixmap(40, 40))
        layout.addWidget(icon_label)
        text = QVBoxLayout()
        text.setSpacing(2)
        heading = QLabel(title)
        heading.setStyleSheet("font-weight:600;color:#374151;")
        text.addWidget(heading)
        self.value_label = QLabel(EMPTY_VALUE)
        self.value_label.setStyleSheet("font-weight:700;font-size:30px;color:#1f2937;")
        text.addWidget(self.value_label)
        self.note_label = QLabel("")
        self.note_label.setStyleSheet("color:#6b7280;font-size:11px;")
        text.addWidget(self.note_label)
        layout.addLayout(text, 1)
        self.setStyleSheet(
            "#StatCard { border:1px solid #dbe4ea; border-radius:8px; background:#f6fafc; }"
            "#StatCard QLabel { border:none; background:transparent; }")

    def set_value(self, value, note=""):
        text = EMPTY_VALUE if value is None else f"{result_service.format_value(value)}{self.unit}"
        self.value_label.setText(text)
        self.note_label.setText(note)


class _MonthCardSelector(QWidget):
    """12 张彩色月份卡片，保留 date()/setDate()/dateChanged 接口。"""

    dateChanged = Signal(QDate)
    COLORS = ("#ef4444", "#f97316", "#f59e0b", "#eab308", "#84cc16", "#22c55e",
              "#14b8a6", "#06b6d4", "#0ea5e9", "#3b82f6", "#6366f1", "#8b5cf6")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._date = QDate.currentDate()
        self.month_cards = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(0)
        for index, color in enumerate(self.COLORS, start=1):
            card = _MonthCard(index, color)
            card.clicked.connect(self._on_month_clicked)
            grid.addWidget(card, 0, index - 1)
            grid.setColumnStretch(index - 1, 1)
            self.month_cards[index] = card
        layout.addLayout(grid)
        self._sync_selected()

    def date(self):
        return QDate(self._date)

    def setDate(self, value):
        date = QDate(value)
        if not date.isValid():
            return
        changed = date != self._date
        self._date = date
        self._sync_selected()
        if changed and not self.signalsBlocked():
            self.dateChanged.emit(QDate(self._date))

    def _sync_selected(self):
        month = self._date.month()
        for value, card in self.month_cards.items():
            card.set_selected(value == month)

    def _on_month_clicked(self, month):
        self.setDate(QDate(self._date.year(), month, 1))


class _ChartPlaceholder(QFrame):
    """图表占位框：标题＋提示，数据接入后替换为实际图表。"""

    def __init__(self, title, hint="", parent=None):
        super().__init__(parent)
        self.setObjectName("ChartPlaceholder")
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet(
            "#ChartPlaceholder { border:1px dashed #cbd5e1; border-radius:6px; background:#fafbfc; }"
            "#ChartPlaceholder QLabel { border:none; background:transparent; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        heading = QLabel(title)
        heading.setStyleSheet("font-weight:600;color:#374151;")
        layout.addWidget(heading)
        self.hint_label = QLabel(hint or "暂无数据")
        self.hint_label.setWordWrap(True)
        self.hint_label.setAlignment(Qt.AlignCenter)
        self.hint_label.setStyleSheet("color:#94a3b8;")
        layout.addWidget(self.hint_label, 1)


class _PieChart(QChartView):
    """当月分项能耗饼图；无数据时显示占位标题。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRenderHint(QPainter.Antialiasing)
        self.setMinimumHeight(120)
        self.render([])

    def render(self, items):
        previous = self.chart()
        chart = QChart()
        chart.setAnimationOptions(QChart.NoAnimation)
        chart.legend().setVisible(False)
        chart.setMargins(QMargins(4, 4, 4, 4))
        self.setChart(chart)
        if previous is not None:
            previous.deleteLater()
        total = sum(value for _label, value in items if value > 0)
        if total <= 0:
            chart.setTitle("暂无当月能耗数据")
            return
        series = QPieSeries()
        series.setHoleSize(0.35)
        for label, value in items:
            if value <= 0:
                continue
            # 小扇区的外置标签会在紧凑的图框中互相覆盖；完整信息改由右侧图例承载。
            series.append(f"{label} {value / total:.0%}", value).setLabelVisible(False)
        chart.addSeries(series)
        chart.legend().setAlignment(Qt.AlignRight)
        chart.legend().setVisible(True)


class _TrendChart(QWebEngineView):
    """当月多参数运行趋势图：每条曲线独立 Y 轴自适应缩放（隐藏刻度）+ 渐变面积。

    数据行为逐时段 dict：t（毫秒时间戳）与 9 项参数值；None 由 ECharts 断线、
    tooltip 显示“—”。各曲线量纲与数量级差异大，为可读性给每条曲线单独一条 Y 轴，
    Y 轴刻度与轴线全部隐藏，曲线按自身取值范围铺满绘图区；真实数值与单位由 tooltip
    给出。冷机/冷冻泵/冷却泵/冷却塔、系统总功率与冷负荷用渐变面积填充。
    """

    # 数据键、显示名、颜色、单位、小数位、堆叠组、是否渐变面积。
    SERIES = (
        ("chiller", "冷水机组功率", "#1b6f85", "kW", 1, "device", True),
        ("chw_pump", "冷冻水泵功率", "#58b3c4", "kW", 1, "device", True),
        ("cw_pump", "冷却水泵功率", "#c98a2b", "kW", 1, "device", True),
        ("tower", "冷却塔功率", "#6b9e4f", "kW", 1, "device", True),
        ("total", "系统总功率", "#b03a2e", "kW", 1, "", True),
        ("load", "冷负荷", "#4b5563", "kW", 1, "", True),
        ("chw_supply", "冷冻水供水温度", "#1890ff", "℃", 1, "", False),
        ("cw_return", "冷却水回水温度", "#722ed1", "℃", 1, "", False),
        ("scop", "SCOP", "#c2097d", "", 2, "", False),
    )

    _HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<style>html,body{margin:0;padding:0;height:100%;background:#ffffff;}
#chart{width:100%;height:100%;}</style>
<script src="echarts.min.js"></script></head><body><div id="chart"></div><script>
var META = __META__;
var ROWS = __ROWS__;
function rgba(hex, alpha) {
  var v = hex.replace('#', '');
  return 'rgba(' + parseInt(v.substring(0, 2), 16) + ',' + parseInt(v.substring(2, 4), 16) +
         ',' + parseInt(v.substring(4, 6), 16) + ',' + alpha + ')';
}
function tipFormatter(params) {
  var p = params && params[0];
  if (!p) { return ""; }
  var row = null;
  for (var i = 0; i < ROWS.length; i++) { if (ROWS[i].t === p.value[0]) { row = ROWS[i]; break; } }
  if (!row) { return ""; }
  var d = new Date(p.value[0]);
  var pad = function (n) { return (n < 10 ? "0" : "") + n; };
  var lines = [pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " +
               pad(d.getHours()) + ":" + pad(d.getMinutes())];
  for (var i = 0; i < META.length; i++) {
    var m = META[i];
    var v = row[m.key];
    lines.push('<span style="display:inline-block;width:8px;height:8px;border-radius:4px;background:' +
      m.color + ';margin-right:4px;"></span>' + m.name + '：' +
      (v == null ? '—' : Number(v).toFixed(m.digits)) + (m.unit ? ' ' + m.unit : ''));
  }
  return lines.join('<br/>');
}
function buildSeries() {
  var list = [];
  for (var i = 0; i < META.length; i++) {
    var m = META[i];
    var data = [];
    for (var j = 0; j < ROWS.length; j++) { data.push([ROWS[j].t, ROWS[j][m.key]]); }
    var item = {
      name: m.name, type: 'line', yAxisIndex: i, showSymbol: false, symbol: 'circle',
      smooth: 0.4, smoothMonotone: 'x',
      data: data, itemStyle: {color: m.color},
      lineStyle: {width: m.area ? 1 : m.width, color: m.color},
      emphasis: {focus: 'series'}
    };
    if (m.stack) { item.stack = m.stack; }
    if (m.area) {
      item.areaStyle = {origin: 'start', color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
        {offset: 0, color: rgba(m.color, m.areaTop)},
        {offset: 1, color: rgba(m.color, 0.03)}])};
    }
    list.push(item);
  }
  return list;
}
// 每条曲线一条 Y 轴：按自身数值范围缩放，刻度与轴线全部隐藏，
// 只保留第一条轴的横向参考网格线。
function buildAxes() {
  var axes = [];
  for (var i = 0; i < META.length; i++) {
    axes.push({
      type: 'value', scale: true, show: true,
      axisLabel: {show: false}, axisTick: {show: false}, axisLine: {show: false},
      splitLine: i === 0 ? {lineStyle: {color: '#eef2f7'}} : {show: false}
    });
  }
  return axes;
}
var chart = echarts.init(document.getElementById('chart'));
chart.setOption({
  animation: false,
  textStyle: {fontSize: 11},
  legend: {type: 'scroll', top: 2, left: 8, right: 8, itemWidth: 14, itemHeight: 8,
           itemGap: 12, data: META.map(function (m) { return m.name; }),
           textStyle: {fontSize: 11, color: '#374151'}},
  tooltip: {trigger: 'axis', confine: true, padding: 8, borderColor: '#d1d5db',
            textStyle: {fontSize: 11, color: '#1f2937'}, formatter: tipFormatter,
            axisPointer: {type: 'line', lineStyle: {color: '#94a3b8', type: 'dashed'}}},
  grid: {left: 18, right: 18, top: 58, bottom: 40},
  dataZoom: [{type: 'inside', xAxisIndex: 0, filterMode: 'filter',
              zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false}],
  xAxis: {type: 'time', boundaryGap: false,
          axisLine: {lineStyle: {color: '#cbd5e1'}}, axisTick: {show: false},
          axisLabel: {fontSize: 10, color: '#6b7280', hideOverlap: true},
          splitLine: {show: false}},
  yAxis: buildAxes(),
  series: buildSeries()
});
window.addEventListener('resize', function () { chart.resize(); });
</script></body></html>"""

    def __init__(self, parent=None, colors=None):
        super().__init__(parent)
        # 可选配色覆盖：按数据键指定颜色，用于不同图表采用不同色系。
        self._colors = colors or {}
        self._rows = []
        self.render([])

    def render(self, rows, empty_text=MONTH_EMPTY_TEXT):
        """按“当月时段明细”的逐时段数据重建趋势图；rows 为空时显示占位文字。"""
        self._rows = list(rows)
        if not self._rows:
            self.page().setHtml(
                '<div style="display:flex;align-items:center;justify-content:center;'
                'height:100%;color:#94a3b8;font-size:13px;">' + empty_text + '</div>')
            return
        self.page().setHtml(self._build_html(),
                            QUrl.fromLocalFile(str(_icon_path("echarts.min.js"))))

    def _build_html(self):
        """组装页面数据：曲线元信息（含堆叠/面积标记）+ 逐时段数据行。"""
        meta = [{"key": key, "name": name, "color": self._colors.get(key, color),
                 "unit": unit, "digits": digits,
                 "stack": stack, "area": area,
                 "width": 2.2 if key == "total" else 1.6,
                 "areaTop": 0.45 if key == "load" else 0.78}
                for key, name, color, unit, digits, stack, area in self.SERIES]
        html = self._HTML.replace("__META__", json.dumps(meta, ensure_ascii=False))
        html = html.replace("__ROWS__", json.dumps(self._rows, ensure_ascii=False))
        return html


class _ScopGauge(QFrame):
    """当月累计 SCOP 评价条：彩色分段 + 指针 + 月累计摘要。"""

    # 评价条按当前项目常用机房 SCOP 区间给出视觉分段；指针超界时仅钳位位置。
    SCALE_MIN = 2.0
    SCALE_MAX = 7.0
    TICKS = (2.9, 3.2, 3.5, 3.9, 4.4, 5.0, 5.9, 7.0)
    SEGMENTS = (
        (2.0, 3.5, "#a61b3c", "急需改善"),
        (3.5, 3.9, "#d38a08", "一般"),
        (3.9, 5.0, "#1e9f84", "良好"),
        (5.0, 7.0, "#1976d2", "优秀"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(160)
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet("background:#ffffff;border:1px solid #e5e7eb;border-radius:6px;")
        self.current_scop = None
        self.cooling_kwh = None
        self.energy_kwh = None
        self.month_text = ""
        self.status_text = "暂无计算结果"

    def set_values(self, cooling, energy, scop, month_text):
        self.cooling_kwh = cooling
        self.energy_kwh = energy
        self.current_scop = scop
        self.month_text = month_text
        if cooling is None or energy is None or scop is None:
            self.status_text = "暂无计算结果"
        else:
            self.status_text = (f"月制冷量 {result_service.format_value(cooling)} kWh | "
                                f"月耗电量 {result_service.format_value(energy)} kWh | "
                                f"累计 SCOP {result_service.format_value(scop)}")
        self.update()

    def _x_at(self, value, left, width):
        ratio = (value - self.SCALE_MIN) / (self.SCALE_MAX - self.SCALE_MIN)
        ratio = max(0.0, min(1.0, ratio))
        return left + ratio * width

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(10, 8, -10, -8)

        painter.setPen(QColor("#1f2937"))
        title_font = painter.font()
        title_font.setPointSize(10)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.drawText(QRectF(rect.left(), rect.top(), rect.width() * 0.6, 24),
                         Qt.AlignLeft | Qt.AlignVCenter, "当月能效评价（SCOP）")

        painter.setPen(QColor("#6b7280"))
        painter.drawText(QRectF(rect.right() - 120, rect.top(), 120, 24),
                         Qt.AlignRight | Qt.AlignVCenter, self.month_text)

        box = QRectF(rect.left(), rect.top() + 28, 126, 30)
        painter.setPen(QPen(QColor("#cbd5e1")))
        painter.setBrush(QColor("#f8fafc"))
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor("#1f2937"))
        value = EMPTY_VALUE if self.current_scop is None else result_service.format_value(self.current_scop)
        painter.drawText(box.adjusted(8, 0, -8, 0), Qt.AlignLeft | Qt.AlignVCenter, f"当前：{value}")

        bar_left = rect.left() + 8
        bar_top = rect.top() + 78
        bar_width = rect.width() - 16
        bar_height = 26
        for start, end, color, label in self.SEGMENTS:
            x0 = self._x_at(start, bar_left, bar_width)
            x1 = self._x_at(end, bar_left, bar_width)
            segment = QRectF(x0, bar_top, max(1.0, x1 - x0), bar_height)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRect(segment)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(segment, Qt.AlignCenter, label)

        pointer_x = self._x_at(self.current_scop or self.SCALE_MIN, bar_left, bar_width)
        painter.setPen(QPen(QColor("#94a3b8"), 1, Qt.DotLine))
        painter.drawLine(QPointF(pointer_x, box.bottom() + 4), QPointF(pointer_x, bar_top))
        painter.setPen(QPen(QColor("#2563eb"), 1.5))
        painter.setBrush(QColor("#dbeafe"))
        pointer = QPolygonF([QPointF(pointer_x - 9, bar_top - 16),
                             QPointF(pointer_x + 9, bar_top - 16),
                             QPointF(pointer_x, bar_top - 2)])
        painter.drawPolygon(pointer)

        axis_y = bar_top + bar_height + 16
        painter.setPen(QColor("#94a3b8"))
        painter.drawLine(QPointF(bar_left, axis_y), QPointF(bar_left + bar_width, axis_y))
        for tick in self.TICKS:
            x = self._x_at(tick, bar_left, bar_width)
            painter.drawLine(QPointF(x, axis_y - 5), QPointF(x, axis_y + 5))
            painter.setPen(QColor("#475569"))
            painter.drawText(QRectF(x - 18, axis_y + 6, 36, 16), Qt.AlignHCenter | Qt.AlignTop, f"{tick:.1f}")
            painter.setPen(QColor("#94a3b8"))

        painter.setPen(QColor("#475569"))
        painter.drawText(QRectF(rect.left(), rect.bottom() - 20, rect.width(), 20),
                         Qt.AlignLeft | Qt.AlignVCenter, self.status_text)


class SolutionShowPage(QWidget):
    """方案展示页面：按月统计结果的展示骨架。"""

    def __init__(self, main_window, parent=None):
        super().__init__(parent)
        self.window = main_window
        self.project = main_window.project or {}
        self.root = main_window.root
        self.bundle = None
        self.day_cards = {}
        self.selected_day = None
        self.daily_totals = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)

        # 第一行：控制模式选择区（单选）＋ 累积能效卡 ＋ 选择月份区
        row1 = QHBoxLayout()
        row1.setSpacing(12)
        row1.addWidget(self._build_mode_box(), 560)
        row1.addWidget(self._build_stat_box(), 400)
        row1.addWidget(self._build_month_box(), 224)
        layout.addLayout(row1)

        # 第二行：当月能效日历 ＋ 当日设备能耗曲线组
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        row2.addWidget(self._build_calendar_box(), 760)
        row2.addWidget(self._build_daily_charts_box(), 576)
        layout.addLayout(row2)

        # 第三行：分项能耗饼图 ＋ 月累计 SCOP ＋ 当日系统曲线
        row3 = QHBoxLayout()
        row3.setSpacing(12)
        row3.addWidget(self._build_pie_box(), 260)
        row3.addWidget(self._build_scop_box(), 260)
        row3.addWidget(self._build_system_chart_box(), 800)
        layout.addLayout(row3)

        # 第四行：当月时段明细
        layout.addWidget(self._build_detail_box())

        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.reload()

    # ---------- 布局 ----------

    def _build_mode_box(self):
        box = QGroupBox("控制模式选择区")
        box.setMinimumHeight(72)
        body = QHBoxLayout(box)
        body.addWidget(QLabel("控制模式"))
        self.mode_combo = QComboBox()
        for mode, label in MODES:
            self.mode_combo.addItem(label, mode)
        self.mode_combo.setMinimumWidth(220)
        body.addWidget(self.mode_combo)
        tip = QLabel("只能单选一个控制模式的计算结果")
        tip.setStyleSheet("color:#6b7280;")
        body.addWidget(tip)
        body.addStretch(1)
        self.mode_combo.currentIndexChanged.connect(self.reload)
        return box

    def _build_stat_box(self):
        box = QGroupBox("累积能效")
        box.setMinimumHeight(104)
        body = QHBoxLayout(box)
        body.setContentsMargins(8, 6, 8, 6)
        body.setSpacing(8)
        self.stat_cards = {}
        for key, title, unit, icon_name in STAT_ITEMS:
            card = _StatCard(key, title, unit, icon_name)
            self.stat_cards[key] = card
            body.addWidget(card, 1)
        return box

    def _build_month_box(self):
        box = QGroupBox("选择月份区")
        box.setMinimumHeight(84)
        body = QVBoxLayout(box)
        self.month_edit = self._month_edit()
        body.addWidget(self.month_edit)
        self.month_edit.dateChanged.connect(self._on_month_changed)
        return box

    @staticmethod
    def _month_edit():
        edit = _MonthCardSelector()
        # 默认选中 7 月（沿用当前年份），仅用于初始展示。
        edit.setDate(QDate(QDate.currentDate().year(), 7, 1))
        return edit

    def _build_calendar_box(self):
        box = QGroupBox("当月能效日历")
        box.setMinimumHeight(332)
        body = QVBoxLayout(box)
        hint = QLabel("每日展示：日制冷量 / 日耗电量 / 日 SCOP；点击任意一日联动当日曲线")
        hint.setStyleSheet("color:#6b7280;")
        body.addWidget(hint)
        self.calendar_grid = QGridLayout()
        self.calendar_grid.setHorizontalSpacing(6)
        self.calendar_grid.setVerticalSpacing(6)
        for column, name in enumerate(WEEKDAYS):
            header = QLabel(name)
            header.setAlignment(Qt.AlignCenter)
            header.setStyleSheet("font-weight:600;color:#374151;")
            self.calendar_grid.addWidget(header, 0, column)
        for column in range(len(WEEKDAYS)):
            self.calendar_grid.setColumnStretch(column, 1)
        body.addLayout(self.calendar_grid, 1)
        return box

    def _build_daily_charts_box(self):
        box = QGroupBox("当日设备能耗曲线组（由日历选中日驱动）")
        box.setMinimumHeight(332)
        body = QVBoxLayout(box)
        self.daily_hint = QLabel("横轴 0~24 h；点击日历中的日期后刷新")
        self.daily_hint.setStyleSheet("color:#6b7280;")
        body.addWidget(self.daily_hint)
        grid = QGridLayout()
        grid.setSpacing(8)
        titles = (("冷水机组能耗", "chiller_chart"), ("冷冻水泵能耗", "chw_pump_chart"),
                  ("冷却水泵能耗", "cw_pump_chart"), ("冷却塔能耗", "tower_chart"))
        for index, (title, attribute) in enumerate(titles):
            panel, chart = self._curve_panel(title, 100)
            setattr(self, attribute, chart)
            grid.addWidget(panel, index // 2, index % 2)
        for column in range(2):
            grid.setColumnStretch(column, 1)
        body.addLayout(grid, 1)
        return box

    def _build_pie_box(self):
        box = QGroupBox("当月分项能耗饼图")
        box.setMinimumHeight(188)
        body = QVBoxLayout(box)
        self.pie_chart = _PieChart()
        body.addWidget(self.pie_chart)
        return box

    def _build_scop_box(self):
        box = QGroupBox("当月机房累计 SCOP 图")
        box.setMinimumHeight(188)
        body = QVBoxLayout(box)
        self.scop_chart = _ScopGauge()
        body.addWidget(self.scop_chart)
        return box

    def _build_system_chart_box(self):
        box = QGroupBox("当月多参数运行趋势图")
        box.setMinimumHeight(340)
        body = QVBoxLayout(box)
        panel, self.system_chart = self._curve_panel(
            "当月运行趋势（功率 / 温度 / SCOP）", 300, _TrendChart)
        body.addWidget(panel)
        return box

    @staticmethod
    def _curve_panel(title, height, chart_factory=_CurveChart):
        """带标题的曲线面板：标题标签 + 曲线视图（chart_factory 决定曲线控件类型）。"""
        panel = QFrame()
        panel.setObjectName("CurvePanel")
        panel.setFrameShape(QFrame.StyledPanel)
        panel.setStyleSheet(
            "#CurvePanel { border:1px solid #e5e7eb; border-radius:6px; background:#ffffff; }"
            "#CurvePanel QLabel { border:none; background:transparent; }")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(2)
        heading = QLabel(title)
        heading.setStyleSheet("font-weight:600;color:#374151;")
        layout.addWidget(heading)
        chart = chart_factory()
        chart.setMinimumHeight(height)
        layout.addWidget(chart, 1)
        return panel, chart

    def _build_detail_box(self):
        # 模板列：方案展示界面明细表修改261104.csv
        columns = result_service.SHOW_DETAIL_COLUMNS
        box = QGroupBox("当月时段明细展示区")
        body = QVBoxLayout(box)
        self.detail_table = QTableWidget(0, len(columns))
        self.detail_table.setHorizontalHeaderLabels([label for _key, label in columns])
        self.detail_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.detail_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.detail_table.verticalHeader().setVisible(False)
        self.detail_table.horizontalHeader().setStretchLastSection(True)
        self.detail_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        table_height = (self.detail_table.verticalHeader().defaultSectionSize() * DETAIL_VISIBLE_ROWS
                        + self.detail_table.horizontalHeader().sizeHint().height()
                        + 2 * self.detail_table.frameWidth()
                        + self.detail_table.horizontalScrollBar().sizeHint().height())
        self.detail_table.setFixedHeight(table_height)
        body.addWidget(self.detail_table)
        hint = QLabel("展示该月全部时段的运行数据、能耗统计与 SCOP")
        hint.setStyleSheet("color:#6b7280;")
        body.addWidget(hint)
        box.setMinimumHeight(table_height + 64)
        box.setSizePolicy(box.sizePolicy().horizontalPolicy(), QSizePolicy.Maximum)
        return box

    # ---------- 交互 ----------

    def current_mode(self):
        return self.mode_combo.currentData()

    def _on_month_changed(self, _date):
        self.rebuild_calendar()

    def reload(self, *_args):
        """重新读取结果并刷新日历、月统计与明细。"""
        self._load_bundle()
        self.rebuild_calendar()

    def _load_bundle(self):
        self.bundle = None
        if self.root is not None and result_service.has_results(self.root):
            try:
                self.bundle = result_service.load_bundle(self.root)
            except result_service.ResultError:
                self.bundle = None
        self._sync_mode_items()

    def _sync_mode_items(self):
        """下拉菜单：固定显示全部模式，系统内无计算数据的模式置灰且不可选。"""
        available = set(self.bundle.modes) if self.bundle is not None else set()
        model = self.mode_combo.model()
        for index in range(self.mode_combo.count()):
            enabled = self.mode_combo.itemData(index) in available
            item = model.item(index)
            item.setEnabled(enabled)
            item.setForeground(QColor("#1f2937" if enabled else "#9ca3af"))
        if available and self.current_mode() not in available:
            index = self.mode_combo.findData(self.bundle.modes[0])
            if index >= 0:
                self.mode_combo.blockSignals(True)
                self.mode_combo.setCurrentIndex(index)
                self.mode_combo.blockSignals(False)

    def _current_result(self):
        """当前选中模式的结果；该模式无结果时回退到首个可用模式。"""
        if self.bundle is None:
            return None
        mode = self.current_mode()
        if mode not in self.bundle.modes:
            mode = self.bundle.modes[0]
            index = self.mode_combo.findData(mode)
            if index >= 0:
                self.mode_combo.blockSignals(True)
                self.mode_combo.setCurrentIndex(index)
                self.mode_combo.blockSignals(False)
        return self.bundle.result(mode)

    def rebuild_calendar(self):
        """按所选月份重建 7×6 日历卡片，并回填当日聚合数据。"""
        for card in self.day_cards.values():
            card.setParent(None)
            card.deleteLater()
        self.day_cards = {}
        self.selected_day = None
        self._clear_daily_curves()
        month_date = self.month_edit.date()
        year, month = month_date.year(), month_date.month()
        first_weekday, days = monthrange(year, month)
        for index in range(days):
            day = index + 1
            position = first_weekday + index
            card = _DayCard(QDate(year, month, day))
            card.clicked.connect(self.select_day)
            self.calendar_grid.addWidget(card, position // 7 + 1, position % 7)
            self.day_cards[day] = card
        self._apply_month_data(year, month)
        self.select_day(QDate(year, month, DEFAULT_DAY))

    def _apply_month_data(self, year, month):
        """回填日历与月统计：缺测日期按 0 处理。"""
        result = self._current_result()
        table = result.schedule if result is not None else None
        self.daily_totals = result_service.daily_totals(table) if table is not None else {}
        for day, card in self.day_cards.items():
            item = self.daily_totals.get(date(year, month, day))
            if item is None:
                zero = result_service.format_value(0.0)
                card.set_values(zero, zero, zero)
                continue
            card.set_values(result_service.format_value(item["cooling_kwh"]),
                            result_service.format_value(item["energy_kwh"]),
                            result_service.format_value(item["scop"]))
        self._fill_detail(table, year, month)
        self._fill_month_summary(table, year, month)

    def _fill_detail(self, table, year, month):
        self.detail_table.setRowCount(0)
        if table is None:
            return
        rows = self._month_rows(table, year, month)
        self.detail_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, (key, _label) in enumerate(result_service.SHOW_DETAIL_COLUMNS):
                value = result_service.detail_cells(row).get(key)
                if isinstance(value, str):
                    text = value or EMPTY_VALUE
                    numeric = False
                else:
                    text = EMPTY_VALUE if value is None else result_service.format_value(value)
                    numeric = True
                item = QTableWidgetItem(text)
                if numeric:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.detail_table.setItem(index, column, item)

    def _fill_month_summary(self, table, year, month):
        if table is None:
            self.pie_chart.render([])
            self.scop_chart.set_values(None, None, None, f"{year}年{month}月")
            self.system_chart.render([], empty_text=MONTH_EMPTY_TEXT)
            return
        breakdown = result_service.month_breakdown(table, year, month)
        self.pie_chart.render([(label, breakdown[key]) for key, label in PIE_ITEMS])
        month_items = [item for item in (self.daily_totals.get(date(year, month, day))
                                         for day in self.day_cards) if item is not None]
        cooling = sum(item["cooling_kwh"] for item in month_items)
        energy = sum(item["energy_kwh"] for item in month_items)
        scop = cooling / energy if energy else 0.0
        self.scop_chart.set_values(cooling, energy, scop, f"{year}年{month}月")
        self._render_month_curves(year, month)

    def _month_rows(self, table, year, month):
        """当月全部时段行：曲线与“当月时段明细”共用同一批时间点。"""
        if table is None:
            return []
        rows = []
        for row in table.rows:
            stamp = result_service.parse_time(row.get("time"))
            if stamp is not None and stamp.year == year and stamp.month == month:
                rows.append(row)
        return rows

    def _render_month_curves(self, year, month):
        """当月多参数运行趋势图：按“当月时段明细”的逐时段时点绘制 8 项参数。"""
        result = self._current_result()
        table = result.schedule if result is not None else None
        rows = []
        for row in self._month_rows(table, year, month):
            stamp = result_service.parse_time(row.get("time"))
            cells = result_service.detail_cells(row)
            rows.append({
                "t": int(stamp.timestamp() * 1000),
                "chiller": cells["chiller_kw"],
                "chw_pump": cells["chw_pump_kw"],
                "cw_pump": cells["cw_pump_kw"],
                "tower": cells["tower_fan_kw"],
                "total": _sum_kw(cells["chiller_kw"], cells["chw_pump_kw"],
                                 cells["cw_pump_kw"], cells["tower_fan_kw"]),
                "load": cells["load_kw"],
                "chw_supply": cells["chw_supply_c"],
                "cw_return": cells["cw_return_c"],
                "scop": cells["system_cop"],
            })
        self.system_chart.render(rows, empty_text=MONTH_EMPTY_TEXT)

    def select_day(self, value):
        """选中指定日期：高亮日卡并更新当日曲线区提示。"""
        day = value.day()
        for card_day, card in self.day_cards.items():
            card.set_selected(card_day == day)
        # 未选中卡片自下而上层叠：越靠下的行越靠上层，最上面一行沉到最底层。
        for card_day in sorted(self.day_cards):
            if card_day != day:
                self.day_cards[card_day].raise_()
        selected_card = self.day_cards.get(day)
        if selected_card is not None:
            selected_card.raise_()
        self.selected_day = value
        key = date(value.year(), value.month(), value.day())
        item = self.daily_totals.get(key)
        if item is None:
            summary = "无该日数据（按 0 计）"
        else:
            summary = (f"制冷量 {result_service.format_value(item['cooling_kwh'])} kWh｜"
                       f"耗电量 {result_service.format_value(item['energy_kwh'])} kWh｜"
                       f"SCOP {result_service.format_value(item['scop'])}")
        self.daily_hint.setText(
            f"选中日期：{value.toString('yyyy-MM-dd')}｜{summary}｜横轴 0~24 h")
        self._render_daily_curves(key)
        self._update_stat_cards()

    def _update_stat_cards(self):
        """顶部统计卡：全年 1 月 1 日至选中日的累积主机/系统 COP。"""
        result = self._current_result()
        table = result.schedule if result is not None else None
        if table is None or self.selected_day is None:
            for key, _title, _unit, _icon in STAT_ITEMS:
                self.stat_cards[key].set_value(None)
            return
        day = self.selected_day
        accum = result_service.cumulative_to(table, day.year(), day.month(), day.day())
        till = (f"1月1日—{day.month()}月{day.day()}日 冷负荷÷主机电耗"
                if accum else "全年暂无数据")
        self.stat_cards["chiller_cop"].set_value(
            None if accum is None else accum["chiller_cop"], till)
        till = (f"1月1日—{day.month()}月{day.day()}日 冷负荷÷系统电耗"
                if accum else "全年暂无数据")
        self.stat_cards["system_cop"].set_value(
            None if accum is None else accum["system_cop"], till)

    def _render_daily_curves(self, day):
        """按选中日期渲染当日 24h 曲线；该日无数据时显示占位标题。"""
        result = self._current_result()
        table = result.schedule if result is not None else None
        series = result_service.daily_series(table, day) if table is not None else None
        if series is None:
            self._clear_daily_curves()
            return
        times = [datetime.combine(day, time(int(round(hour * 60)) // 60,
                                            int(round(hour * 60)) % 60))
                 for hour in series["hours"]]
        for attribute, name, color, key in DEVICE_CURVE_ITEMS:
            getattr(self, attribute).render(
                times, [{"name": name, "color": color, "values": series[key]}],
                "能耗（kWh）", from_zero=True, time_format="HH:00",
                empty_text=DAILY_EMPTY_TEXT, show_legend=False, smooth=0.4)

    def _clear_daily_curves(self):
        """未选中日期时，当日曲线全部回到占位提示。"""
        for attribute, *_rest in DEVICE_CURVE_ITEMS:
            getattr(self, attribute).render([], [], "", empty_text=DAILY_EMPTY_TEXT)

    # ---------- 工程联动 ----------

    def on_project_changed(self, project):
        """工程加载/切换后刷新页面上下文。"""
        self.project = project or {}
        self.root = self.window.root
        self.reload()
