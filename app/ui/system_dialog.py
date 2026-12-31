"""系统与运行参数对话框。"""

from pathlib import Path
from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from app.domain import schema
from app.services import load_service
from app.ui.widgets import NumberBox, ReadOnlyValue, highlight_input

RANGES = {
    "design_peak_load_kw": (0.0, 1e9, 2),
    "chw_design_head_m": (0.0, 1e5, 3),
    "chw_pressure_setpoint_kpa": (0.0, 1e5, 2),
    "chw_supply_min_c": (-20.0, 100.0, 2),
    "chw_supply_max_c": (-20.0, 100.0, 2),
    "chw_delta_min_c": (0.0, 50.0, 2),
    "chw_delta_max_c": (0.0, 50.0, 2),
    "cw_design_head_m": (0.1, 1e5, 3),
    "cw_static_head_m": (0.0, 1e5, 3),
    "cw_inlet_min_c": (-20.0, 100.0, 2),
    "cw_inlet_max_c": (-20.0, 100.0, 2),
    "cw_delta_min_c": (0.0, 50.0, 2),
    "cw_delta_max_c": (0.0, 50.0, 2),
}

FIELDS = (
    ("设计", (
        ("name", "项目名称", "", "text"),
        ("design_peak_load_kw", "全年峰值负荷", "kW", "number"),
        ("design_valley_load_kw", "全年谷值负荷", "kW", "optional_number"),
        ("_capacity", "运行设备的总制冷量", "kW", "auto"),
    )),
    ("冷冻水系统", (
        ("chw_design_flow_m3h", "额定冷冻水流量", "m³/h", "auto"),
        ("chw_design_head_m", "水系统水阻", "m", "auto"),
        ("chw_pressure_setpoint_kpa", "设定压差", "kPa", "auto"),
        ("chw_supply_min_c", "供水温度下限", "℃", "number"),
        ("chw_supply_max_c", "供水温度上限", "℃", "number"),
        ("chw_delta_min_c", "冷冻水最小温差", "℃", "number"),
        ("chw_delta_max_c", "冷冻水最大温差", "℃", "number"),
    )),
    ("冷却水系统", (
        ("cw_design_flow_m3h", "额定冷却水流量", "m³/h", "auto"),
        ("cw_design_head_m", "设计扬程", "m", "number"),
        ("cw_static_head_m", "塔净水头", "m", "auto"),
        ("cw_inlet_min_c", "进主机温度下限", "℃", "number"),
        ("cw_inlet_max_c", "进主机温度上限", "℃", "number"),
        ("cw_delta_min_c", "冷却水最小温差", "℃", "number"),
        ("cw_delta_max_c", "冷却水最大温差", "℃", "number"),
    )),
)


WATER_TITLES = ("冷冻水系统", "冷却水系统")
# 带独立“确定/取消”的分栏：“设计”栏用于提交项目名称，另两栏提交各自水系统参数。
CONFIRM_TITLES = ("设计",) + WATER_TITLES
BOUND_PAIRS = (("chw_supply_min_c", "chw_supply_max_c", "冷冻水供水温度"),
               ("cw_inlet_min_c", "cw_inlet_max_c", "冷却水进主机温度"),
               ("chw_delta_min_c", "chw_delta_max_c", "冷冻水温差"),
               ("cw_delta_min_c", "cw_delta_max_c", "冷却水温差"))
# 各水系统栏内部校验的上下限配对。
GROUP_BOUNDS = {"冷冻水系统": (BOUND_PAIRS[0], BOUND_PAIRS[2]),
                "冷却水系统": (BOUND_PAIRS[1], BOUND_PAIRS[3])}


def _building_load_peak(project, root):
    """峰值负荷 = max{0, 建筑负荷最大冷负荷}；未配置负荷文件或无法解析时为 0。

    参数 root 为工程根目录，用于定位 input/Cooling Load 下的负荷文件；
    传 None（未打开工程目录）时返回 0。
    """
    name = (project.get("load") or {}).get("file")
    if not name or not root:
        return 0.0
    path = Path(root) / "input" / "Cooling Load" / name
    return load_service.building_load_peak(path)


def valley_placeholder(valley):
    return "自动" if valley is None else f"自动：{valley:.2f}"


def _valley_input(widget):
    text = widget.text().strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise ValueError("全年谷值负荷须为非负数；留空为自动") from None
    if not isfinite(value) or not 0 <= value <= 1e9:
        raise ValueError("全年谷值负荷须为0～1000000000 kW；留空为自动")
    return value


def _valley_text(project):
    value = project.get("system", {}).get("design_valley_load_kw")
    return "" if value is None else str(value)


class PeakNumberBox(NumberBox):
    """Zero is the persisted automatic/unset sentinel; show a blank field."""
    def __init__(self):
        super().__init__()
        self.setSpecialValueText(" ")
        self.setToolTip("留空自动获取建筑负荷表峰值；允许手动输入。有效峰值取两者较大值。")

    def validate(self, text, pos):
        if not text.strip():
            return QValidator.State.Acceptable, text, pos
        return super().validate(text, pos)

    def valueFromText(self, text):
        return 0. if not text.strip() else super().valueFromText(text)


def design_peak_is_manual(project):
    """峰值负荷是否为手工填写；否则随负荷表峰值自动更新。"""
    return ((project.get("system") or {}).get("design_peak_source") or "auto") == "manual"


def sync_design_peak_source(project, root):
    """按当前填写值判定峰值负荷来源：等于负荷表峰值记为自动，否则记为手工。"""
    peak = _building_load_peak(project, root)
    system = project["system"]
    value = float(system.get("design_peak_load_kw") or 0)
    if value == 0:
        system["design_peak_source"] = "auto"
        system["design_peak_load_kw"] = peak
    elif peak > 0:
        system["design_peak_source"] = "auto" if abs(value - peak) <= 5e-3 else "manual"
    else:
        system["design_peak_source"] = "manual"


def auto_system_values(project, root=None):
    """系统参数栏的自动派生值，键与 FIELDS 中的自动字段对应。

    设备派生：运行设备总制冷量、额定冷冻水/冷却水流量、冷却水静扬程 H₀；
    负荷文件派生：峰值负荷（可手工改写）；水阻面板派生：水系统水阻与设定压差（直接回读工程）。
    """
    derived = schema.derived_system_values(project)
    system = project.get("system") or {}
    load_peak = _building_load_peak(project, root)
    name = (project.get("load") or {}).get("file")
    load_valley = load_service.building_load_valley(Path(root) / "input" / "Cooling Load" / name) if root and name else None
    design_peak = load_peak if load_peak > 0 and not design_peak_is_manual(project) else system.get("design_peak_load_kw")
    effective_peak = max(float(design_peak or 0), load_peak)
    auto_valley = min(effective_peak, max(.1 * effective_peak, load_valley or 0.)) if effective_peak > 0 else None
    return {"design_peak_load_kw": load_peak,
            "design_valley_load_kw": auto_valley,
            "_capacity": derived["capacity_kw"],
            "chw_design_flow_m3h": derived["chw_flow_m3h"],
            "chw_design_head_m": float(system.get("chw_design_head_m") or 0),
            "chw_pressure_setpoint_kpa": float(system.get("chw_pressure_setpoint_kpa") or 0),
            "cw_design_flow_m3h": derived["cw_flow_m3h"],
            "cw_static_head_m": schema.tower_static_head(project)}


def build_system_form(project, root=None, parent=None, middle=None, group_confirm=None):
    """构建可复用的系统参数编辑表单。

    返回 (container, widgets, validate)：
    - container：QWidget，“设计”栏在上，middle（连接方式栏）其次，
      冷冻水系统与冷却水系统两栏并排在下；
    - widgets：key -> QWidget 字典（含 name 文本框 / 数值框 / 只读值）；
    - validate()：校验并写回 project，成功返回 None，失败返回错误消息字符串。

    group_confirm 不为 None 时，“设计”“冷冻水系统”“冷却水系统”三栏各自带“确定/取消”，
    只写回本栏字段（“设计”栏写回项目名称）；确认或取消后回调
    group_confirm(栏名, 是否已写回工程)。
    供 SystemDialog（弹窗）与主界面侧栏（内嵌展开）共用。
    """
    container = QWidget(parent)
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    widgets = {}
    auto_values = auto_system_values(project, root)
    boxes = {}
    group_keys = {}
    group_save = {}

    for title, fields in FIELDS:
        box = QGroupBox(title)
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignRight)
        if title in WATER_TITLES:
            # 两栏并排时宽度有限：标签与输入框放不下就换行显示，避免被裁切。
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        for key, label, unit, kind in fields:
            if kind == "optional_number":
                widget = QLineEdit(_valley_text(project))
                widget.setPlaceholderText(valley_placeholder(auto_values.get(key)))
                widget.setToolTip("留空按建筑负荷表最小非零负荷自动取值；填写时取两者较低值，有效谷值不低于有效峰值的10%。不改变实际冷负荷。")
                highlight_input(widget)
                form.addRow(label, _row(widget, unit))
            elif kind == "text":
                widget = QLineEdit(project["project"]["name"])
                form.addRow(label, _row(widget))
            else:
                if kind == "auto":
                    widget = ReadOnlyValue()
                    value = auto_values.get(key)
                    if value is None:
                        value = float(project["system"].get(key) or 0)
                else:
                    widget = PeakNumberBox() if key == "design_peak_load_kw" else NumberBox()
                    if key in {"design_peak_load_kw", "cw_design_head_m"}:
                        highlight_input(widget)
                    value = float(project["system"].get(key, RANGES[key][0]))
                    if key == "design_peak_load_kw" and not design_peak_is_manual(project):
                        value = auto_values.get(key) or value
                low, high, decimals = RANGES.get(key, (0.0, 1e9, 3))
                widget.setRange(low, high)
                widget.setDecimals(decimals)
                widget.setSingleStep(1.0 if high > 100 else 0.1)
                widget.setValue(value)
                if title in WATER_TITLES:
                    # 并排两栏时压缩输入框最小宽度，保证标签与数值都能完整显示。
                    widget.setMinimumWidth(40)
                form.addRow(label, _row(widget, unit))
            widgets[key] = widget
        group_keys[title] = [field[0] for field in fields]
        if group_confirm is not None and title in CONFIRM_TITLES:
            row = QHBoxLayout()
            row.addStretch(1)
            save = QPushButton("确定")
            cancel = QPushButton("取消")
            save.clicked.connect(lambda _=False, name=title: _confirm_group(name))
            cancel.clicked.connect(lambda _=False, name=title: _cancel_group(name))
            row.addWidget(save)
            row.addWidget(cancel)
            form.addRow(row)
            save.setEnabled(False)
            group_save[title] = save
            for key in group_keys[title]:
                widget = widgets[key]
                if isinstance(widget, ReadOnlyValue):
                    continue
                if isinstance(widget, QLineEdit):
                    widget.textChanged.connect(lambda _text="", name=title: _mark_group(name))
                else:
                    widget.inputChanged.connect(lambda name=title: _mark_group(name))
        boxes[title] = box

    def _mark_group(title):
        group_save[title].setEnabled(True)

    def _confirm_group(title):
        for key in group_keys[title]:
            widget = widgets[key]
            if isinstance(widget, NumberBox):
                widget.interpretText()
        for low, high, label in GROUP_BOUNDS.get(title, ()):
            if widgets[low].value() > widgets[high].value():
                QMessageBox.warning(parent, "参数无效", f"{label}下限不得大于上限")
                return
        if title == "设计":
            name = widgets["name"].text().strip()
            if not name:
                QMessageBox.warning(parent, "参数不完整", "项目名称不能为空")
                return
            try:
                valley = _valley_input(widgets["design_valley_load_kw"])
            except ValueError as exc:
                QMessageBox.warning(parent, "参数无效", str(exc))
                return
            project["project"]["name"] = name
        system = project["system"]
        for key in group_keys[title]:
            if key == "name" or key.startswith("_"):
                continue
            system[key] = valley if key == "design_valley_load_kw" else widgets[key].value()
        if title == "设计":
            sync_design_peak_source(project, root)
        if group_confirm(title, True) is False:
            return
        group_save[title].setEnabled(False)

    def _cancel_group(title):
        system = project["system"]
        for key in group_keys[title]:
            widget = widgets[key]
            if isinstance(widget, ReadOnlyValue) or key.startswith("_"):
                continue
            widget.blockSignals(True)
            if key == "name":
                widget.setText(project["project"]["name"])
            elif key == "design_valley_load_kw":
                widget.setText(_valley_text(project))
            else:
                widget.setValue(float(system.get(key) or 0))
            widget.blockSignals(False)
        group_save[title].setEnabled(False)
        group_confirm(title, False)

    # 竖向顺序：设计 → 连接方式（由调用方插入）→ 冷冻水系统 | 冷却水系统。
    layout.addWidget(boxes["设计"])
    if middle is not None:
        layout.addWidget(middle)
    water_row = QHBoxLayout()
    water_row.setSpacing(8)
    water_row.addWidget(boxes["冷冻水系统"], 1)
    water_row.addWidget(boxes["冷却水系统"], 1)
    layout.addLayout(water_row)

    def validate():
        name = widgets["name"].text().strip()
        if not name:
            return "项目名称不能为空"
        for widget in widgets.values():
            if isinstance(widget, NumberBox):
                widget.interpretText()
        try:
            valley = _valley_input(widgets["design_valley_load_kw"])
        except ValueError as exc:
            return str(exc)
        system = project["system"]
        for key, widget in widgets.items():
            if key == "name" or key.startswith("_"):
                continue
            system[key] = valley if key == "design_valley_load_kw" else widget.value()
        for low, high, label in BOUND_PAIRS:
            if system[low] > system[high]:
                return f"{label}下限不得大于上限"
        sync_design_peak_source(project, root)
        project["project"]["name"] = name
        return None

    return container, widgets, validate


class SystemDialog(QDialog):
    def __init__(self, project, root=None, parent=None):
        super().__init__(parent)
        self.project = project
        self.root = root
        self.setWindowTitle("系统与运行参数")
        self.setMinimumWidth(440)
        self.container, self.widgets, self.validate = build_system_form(project, root)

        layout = QVBoxLayout(self)
        layout.addWidget(self.container)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Save)
        self.ok_button.setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # 确认键：未修改时不可按；任一参数变化后恢复可按下。
        self._initial_state = self._state()
        self.ok_button.setEnabled(False)
        for key, widget in self.widgets.items():
            if isinstance(widget, ReadOnlyValue) or key.startswith("_"):
                continue
            if isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._refresh_confirm)
            else:
                widget.inputChanged.connect(self._refresh_confirm)

    def _state(self):
        values = []
        for key, widget in self.widgets.items():
            if isinstance(widget, ReadOnlyValue) or key.startswith("_"):
                continue
            if isinstance(widget, QLineEdit):
                values.append((key, widget.text().strip()))
            else:
                values.append((key, round(widget.pending_value(), 6)))
        return tuple(values)

    def _refresh_confirm(self, *_args):
        self.ok_button.setEnabled(self._state() != self._initial_state)

    def accept(self):
        message = self.validate()
        if message:
            title = "参数不完整" if message == "项目名称不能为空" else "参数无效"
            QMessageBox.warning(self, title, message)
            return
        super().accept()


def _row(widget, unit=None):
    """编辑框单独占该行一半宽度：左半放控件，右半放单位（无单位时留白）。"""
    row = QWidget()
    layout = QGridLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setColumnStretch(0, 1)
    layout.setColumnStretch(1, 1)
    # 忽略控件的推荐宽度，才能让编辑框真正压到该行的一半
    widget.setSizePolicy(QSizePolicy.Ignored, widget.sizePolicy().verticalPolicy())
    layout.addWidget(widget, 0, 0)
    label = QLabel(unit) if unit else QWidget()
    if unit:
        label.setStyleSheet("color:#6b7280;")
        label.setMinimumWidth(30)
    layout.addWidget(label, 0, 1, Qt.AlignLeft | Qt.AlignVCenter)
    return row
