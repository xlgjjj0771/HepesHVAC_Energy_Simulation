"""设备参数配置对话框。"""

import copy
from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QTreeView, QVBoxLayout, QWidget)

from app.ui.localization import chinese_message
from app.domain import schema
from app.domain.categories import KIND_LABELS, engine_chiller_type
from app.services import performance_service
from app.ui.widgets import NumberBox, ReadOnlyValue, highlight_input

CUSTOM_MODEL = "自定义设备"
COMPACT_EDITOR_WIDTH = 104
# 双栏左侧放额定参数，右侧放运行限制及变频设置。
RATED_COLUMN_ROWS = {"chiller": 8, "tower": 6}

LINK_KEYS = {"chw_pump": ("chwp", "chiller_chw_pump_link"),
             "cw_pump": ("cwp", "chiller_cw_pump_link"),
             "tower": ("ct", "chiller_tower_link")}

NUMBER_FIELDS = {
    "chiller": [
        ("额定制冷量", "额定制冷量", "kW", 0.001, 1e9, 3),
        ("额定COP", "额定COP", "kW/kW", 0.01, 100.0, 3),
        ("冷冻水额定流量", "额定冷冻水流量", "m³/h", 0.0, 1e9, 3),
        ("冷却水额定流量", "额定冷却水流量", "m³/h", 0.0, 1e9, 3),
        ("冷冻水进水额定温度", "额定冷冻水进水温度", "℃", -20.0, 100.0, 2),
        ("用户模型工况冷冻水出水温度", "额定冷冻水出水温度", "℃", -20.0, 100.0, 2),
        ("冷却水进水额定温度", "额定冷却水进水温度", "℃", -20.0, 100.0, 2),
        ("用户模型工况冷却水出水温度", "额定冷却水出水温度", "℃", -20.0, 100.0, 2),
        ("最小负荷率", "最小负荷率", "%", 0.0, 100.0, 2),
        ("最大负荷率", "最大负荷率", "%", 0.0, 100.0, 2),
        ("蒸发器最小流量", "蒸发器最小流量", "m³/h", 0.0, 1e9, 3),
        ("蒸发器最大流量", "蒸发器最大流量", "m³/h", 0.0, 1e9, 3),
        ("冷凝器最小流量", "冷凝器最小流量", "m³/h", 0.0, 1e9, 3),
        ("冷凝器最大流量", "冷凝器最大流量", "m³/h", 0.0, 1e9, 3),
        ("设备衰减系数", "设备衰减系数", "ratio", 0.01, 2.0, 3),
    ],
    "chw_pump": [
        ("额定流量", "额定流量", "m³/h", 0.001, 1e9, 3),
        ("额定扬程", "额定扬程", "m", 0.001, 1e5, 3),
        ("工频最小流量", "工频最小流量", "m³/h", 0.0, 1e9, 3),
        ("工频最大流量", "工频最大流量", "m³/h", 0.0, 1e9, 3),
        ("最低运行频率", "最低运行频率", "Hz", 0.0, 50.0, 2),
        ("水泵综合效率修正系数", "综合效率修正系数", "ratio", 0.01, 2.0, 3),
    ],
    "cw_pump": [
        ("额定流量", "额定流量", "m³/h", 0.001, 1e9, 3),
        ("额定扬程", "额定扬程", "m", 0.001, 1e5, 3),
        ("工频最小流量", "工频最小流量", "m³/h", 0.0, 1e9, 3),
        ("工频最大流量", "工频最大流量", "m³/h", 0.0, 1e9, 3),
        ("最低运行频率", "最低运行频率", "Hz", 0.0, 50.0, 2),
        ("水泵综合效率修正系数", "综合效率修正系数", "ratio", 0.01, 2.0, 3),
    ],
    "tower": [
        ("额定冷却水量", "额定冷却水量", "m³/h", 0.001, 1e9, 3),
        ("额定进塔水温", "额定进塔水温", "℃", -20.0, 100.0, 2),
        ("额定出塔水温", "额定出塔水温", "℃", -20.0, 100.0, 2),
        ("额定湿球温度", "额定湿球温度", "℃", -50.0, 60.0, 2),
        ("风机风量", "风机风量", "m³/h", 0.001, 1e9, 3),
        ("风机功率", "风机功率", "kW", 0.001, 1e6, 3),
        ("冷却塔静扬程", "冷却塔静扬程", "m", 0.0, 1e5, 3),
        ("最低布水量比例", "最低布水量比例", "%", 0.0, 100.0, 2),
        ("最高布水量比例", "最高布水量比例", "%", 0.0, 500.0, 2),
        ("最低风机频率", "最低风机频率", "Hz", 0.0, 50.0, 2),
        ("冷却塔散热能力修正系数", "散热能力修正系数", "ratio", 0.01, 2.0, 3),
    ],
}

FLAG_FIELDS = {
    "chiller": [("是否变频冷水机组", "是否变频")],
    "chw_pump": [("是否采用变频水泵", "是否变频"), ("变频专用电机", "专用变频电机")],
    "cw_pump": [("是否采用变频水泵", "是否变频"), ("变频专用电机", "专用变频电机")],
    "tower": [("风机是否变频", "风机变频")],
}

# 自动计算且只读的参数
AUTO_FIELDS = {
    "chiller": {"冷冻水额定流量", "冷却水额定流量"},
    "chw_pump": set(),
    "cw_pump": set(),
    "tower": set(),
}

HIGHLIGHT_FIELDS = {
    "chiller": {"蒸发器最小流量", "蒸发器最大流量", "冷凝器最小流量", "冷凝器最大流量"},
    "chw_pump": {"工频最小流量", "工频最大流量"},
    "cw_pump": {"工频最小流量", "工频最大流量"},
    "tower": {"冷却塔静扬程", "风机风量"},
}

# 由性能表额定工况点自动填充、删除性能表时需一并清零的参数
RATED_FIELDS = {
    "chiller": ("额定制冷量", "额定COP", "冷冻水额定流量", "冷却水额定流量"),
    "chw_pump": ("额定流量", "额定扬程"),
    "cw_pump": ("额定流量", "额定扬程"),
    "tower": ("额定冷却水量", "风机风量", "额定进塔水温", "额定出塔水温", "额定湿球温度"),
}

# 未填写时的界面默认值
DEFAULT_PARAMS = {
    "chiller": {"设备衰减系数": 0.9},
    "chw_pump": {"水泵综合效率修正系数": 0.85},
    "cw_pump": {"水泵综合效率修正系数": 0.85},
    "tower": {"额定进塔水温": 37.0, "额定出塔水温": 32.0,
              "额定湿球温度": 28.0, "冷却塔静扬程": 5.0,
              "冷却塔散热能力修正系数": 0.8},
}


class ModelCombo(QComboBox):
    """型号下拉：分组默认收起；点击分组行只展开/收起，点击叶子才回填型号。"""

    model_picked = Signal(QModelIndex)

    MIN_ROWS, MAX_ROWS = 4, 10
    EXTRA_HEIGHT = 8

    def setView(self, item_view):
        super().setView(item_view)
        # 接管弹层内的鼠标事件：QComboBox 默认把任何点击都当成“选中”，
        # 先收起弹层再发 activated，表现为点三角标或展开分组就闪退。
        item_view.viewport().installEventFilter(self)
        item_view.installEventFilter(self)
        item_view.expanded.connect(self._fit_popup)
        item_view.collapsed.connect(self._fit_popup)

    def showPopup(self):
        self._fit_popup()
        super().showPopup()

    def close_popup(self):
        """程序化收起弹层。"""
        super().hidePopup()

    def eventFilter(self, obj, event):
        if obj is self.view().viewport() and event.type() == QEvent.MouseButtonPress \
                and event.button() == Qt.LeftButton:
            index = self.view().indexAt(event.position().toPoint())
            if index.isValid():
                self._handle_press(index)
                return True
        elif obj is self.view().viewport() and event.type() == QEvent.MouseButtonRelease:
            if self.view().indexAt(event.position().toPoint()).isValid():
                return True
        elif obj is self.view() and event.type() == QEvent.KeyPress \
                and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            index = self.view().currentIndex()
            if index.isValid():
                self._handle_press(index)
                return True
        return super().eventFilter(obj, event)

    def _handle_press(self, index):
        """分组节点只切换展开状态；叶子节点回填型号并收起弹层。"""
        tree = self.view()
        if tree.model().rowCount(index) > 0:
            tree.setExpanded(index, not tree.isExpanded(index))
            return
        self.model_picked.emit(index)
        self.close_popup()

    def _fit_popup(self):
        tree = self.view()
        rows = max(self.MIN_ROWS, min(self._visible_rows(tree), self.MAX_ROWS))
        # sizeHintForRow 在弹层未显示时可能只给出很小的高度，按字体行高兜底。
        row_height = max(tree.sizeHintForRow(0), tree.fontMetrics().height() + 8)
        tree.setMinimumHeight(rows * row_height + self.EXTRA_HEIGHT)
        # 弹层已打开时（展开/收起分组）需要让外层容器跟着重排；未打开时由 showPopup 自行定尺。
        container = tree.window()
        if container is not tree and container.isVisible():
            container.adjustSize()

    def _visible_rows(self, tree, index=None):
        """统计当前展开状态下可见的条目数（收起分组的子项不计）。"""
        index = index or QModelIndex()
        model = tree.model()
        total = 0
        for row in range(model.rowCount(index)):
            child = model.index(row, 0, index)
            total += 1
            if tree.isExpanded(child):
                total += self._visible_rows(tree, child)
        return total


class DeviceDialog(QDialog):
    def __init__(self, device, project, parent=None, *, project_root=None):
        super().__init__(parent)
        self.device = copy.deepcopy(device)
        self.project = project
        self.project_root = Path(project_root) if project_root else None
        self.service_chiller = None
        self.selected_model_entry = None
        self.removed_performance_file = None
        self._applying_model = False
        self._automatic_tower_fan_airflow = (
            device["kind"] == "tower" and not device["params"].get("风机风量"))
        self.setWindowTitle(f"设备参数配置 - {device['id']}")
        rated_rows = RATED_COLUMN_ROWS.get(device["kind"])
        if rated_rows is None:
            self.setMinimumWidth(460)
        self.spins = {}
        self.flags = {}
        presets = schema.FLOW_LIMIT_PRESETS.get(device["kind"], {})
        self._automatic_flow_limits = presets.keys() - device["params"].keys()
        # 先建好派生值标签：构造期间补算额定流量会触发 _update_derived。
        self.derived = QLabel()
        self.derived.setStyleSheet("color:#1f6f8b;")

        layout = QVBoxLayout(self)
        header = QLabel(f"{KIND_LABELS[device['kind']]}　{device['id']}")
        header.setStyleSheet("font-size:15px;font-weight:600;")
        layout.addWidget(header)
        if device["kind"] == "chiller":
            try:
                engine_type = engine_chiller_type(device.get("category_path"))
            except ValueError:
                engine_type = "—"
            type_label = QLabel(f"分类：{device.get('category_path') or '未设置'}　引擎机型：{engine_type}")
        else:
            type_label = QLabel(f"分类：{device.get('category_path') or '—'}")
        type_label.setStyleSheet("color:#555;")
        layout.addWidget(type_label)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.model_combo = ModelCombo()
        tree = QTreeView(self.model_combo)
        tree.setHeaderHidden(True)
        tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tree.setMinimumWidth(320)
        self.model_combo.setView(tree)
        self.model_model = QStandardItemModel(self.model_combo)
        self.model_combo.setModel(self.model_model)
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._populate_models(device)
        self.model_combo.setCurrentText(device.get("model_name", ""))
        # 只响应真实点击，不能用 currentChanged：弹层打开时当前项变化会立即触发
        # 回填并收起弹层，表现为第一次点下拉就闪退。
        self.model_combo.model_picked.connect(self._on_model_clicked)
        form.addRow("型号", self.model_combo)
        self.rated_hint = QLabel("")
        self.rated_hint.setWordWrap(True)
        self.rated_hint.setStyleSheet("color:#b45309;")
        form.addRow("", self.rated_hint)
        self.delete_performance = QPushButton("删除性能参数")
        self.delete_performance.setEnabled(
            (device.get("performance") or {}).get("source", "default") != "default")
        self.delete_performance.clicked.connect(self._delete_performance)
        form.addRow("", self.delete_performance)
        self.restore_rated = QPushButton("恢复性能表额定值")
        self.restore_rated.setEnabled(False)
        self.restore_rated.clicked.connect(self._restore_rated_params)
        form.addRow("", self.restore_rated)

        rated_form = limits_form = form
        if rated_rows is not None:
            layout.addLayout(form)
            columns = QHBoxLayout()
            columns.setSpacing(18)
            rated_form = QFormLayout()
            limits_form = QFormLayout()
            for column in (rated_form, limits_form):
                column.setLabelAlignment(Qt.AlignRight)
                column.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
                column.setSpacing(6)
                columns.addLayout(column)
            layout.addLayout(columns)

        for index, (key, label, unit, low, high, decimals) in enumerate(NUMBER_FIELDS[device["kind"]]):
            spin = ReadOnlyValue() if key in AUTO_FIELDS[device["kind"]] else NumberBox()
            if key in HIGHLIGHT_FIELDS.get(device["kind"], ()):
                highlight_input(spin)
            spin.setRange(low, high)
            spin.setDecimals(decimals)
            spin.setSingleStep(1.0 if high > 100 else 0.1)
            default = DEFAULT_PARAMS.get(device["kind"], {}).get(key, low)
            if device["kind"] == "tower" and key == "风机风量":
                default = float(device["params"].get("额定冷却水量") or 0) * 500 or low
            spin.setValue(float(device["params"].get(key, default)))
            if device["kind"] == "tower" and key == "风机风量":
                spin.valueChanged.connect(self._mark_tower_fan_airflow_manual)
            spin.valueChanged.connect(self._update_derived)
            self.spins[key] = spin
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            unit_label = QLabel("" if unit == "ratio" else unit)
            unit_label.setStyleSheet("color:#6b7280;")
            if rated_rows is None:
                row_layout.addWidget(spin, 1)
                unit_label.setMinimumWidth(52)
                row_layout.addWidget(unit_label)
                form.addRow(label, row)
            else:
                spin.setFixedWidth(COMPACT_EDITOR_WIDTH)
                row_layout.addWidget(spin)
                row_layout.addWidget(unit_label)
                row_layout.addStretch()
                target = rated_form if index < rated_rows else limits_form
                target.addRow(label, row)
        self._update_flow_limits(rated_params=device["params"])
        if device["kind"] == "chiller":
            for key in ("额定制冷量", "额定COP", "冷冻水进水额定温度",
                        "用户模型工况冷冻水出水温度", "冷却水进水额定温度",
                        "用户模型工况冷却水出水温度"):
                self.spins[key].valueChanged.connect(self._auto_flows)
            if device["params"].get("额定制冷量") and not all(
                    device["params"].get(key) for key in ("冷冻水额定流量", "冷却水额定流量")):
                self._auto_flows()
        elif device["kind"] in ("chw_pump", "cw_pump"):
            self.spins["额定流量"].valueChanged.connect(self._update_flow_limits)
        for key in self._automatic_flow_limits:
            self.spins[key].inputChanged.connect(
                lambda field=key: self._automatic_flow_limits.discard(field))
        for key, label in FLAG_FIELDS[device["kind"]]:
            combo = QComboBox()
            combo.addItems(["是", "否"])
            combo.setCurrentText(device["params"].get(key, "是"))
            self.flags[key] = combo
            if rated_rows is not None:
                combo.setFixedWidth(COMPACT_EDITOR_WIDTH)
            limits_form.addRow(label, combo)
        if "是否采用变频水泵" in self.flags:
            vfd = self.flags["是否采用变频水泵"]
            motor = self.flags["变频专用电机"]
            vfd.currentTextChanged.connect(
                lambda value, widget=motor: self._sync_pump_vfd(value, widget))
            self._sync_pump_vfd(vfd.currentText(), motor)
        self.standby = QCheckBox("备用设备（不参与调度）")
        self.standby.setChecked(bool(device.get("standby")))
        if rated_rows is None:
            form.addRow("", self.standby)
            layout.addLayout(form)
        else:
            layout.addWidget(self.standby, 0, Qt.AlignHCenter)

        layout.addWidget(self.derived)
        if device["kind"] == "chiller":
            hint = QLabel("额定流量按额定工况自动计算（灰底只读）：冷冻水 Q×0.863/ΔT冷冻，"
                          "冷却水 Q×(1/COP+1)×0.863/ΔT冷却。")
            hint.setWordWrap(True)
            hint.setStyleSheet("color:#6b7280;font-size:12px;")
            layout.addWidget(hint)

        self.service_combo = None
        if device["kind"] in LINK_KEYS:
            box = QGroupBox("服务主机")
            box_layout = QFormLayout(box)
            self.service_combo = QComboBox()
            self._fill_service_hosts()
            box_layout.addRow("服务主机", self.service_combo)
            self.service_hint = QLabel()
            self.service_hint.setStyleSheet("color:#777;")
            if device["kind"] == "tower":
                self.service_hint.setWordWrap(True)
                box_layout.addRow(self.service_hint)
            else:
                box_layout.addRow("", self.service_hint)
            layout.addWidget(box)
            mode = project["system"][LINK_KEYS[device["kind"]][1]]
            if mode != "一对一配套":
                hint = "公共母管：服务主机用于 M2／M3 的逻辑编组"
                if device["kind"] == "tower":
                    hint += "，一台主机可关联多台冷却塔"
                self.service_hint.setText(hint)
            elif device["kind"] == "tower":
                self.service_hint.setText("配套连接：一台主机可由多台冷却塔服务")
            else:
                self.service_hint.setText("一对一配套：每台设备只能服务一台主机")

        if device["kind"] == "chiller":
            box = QGroupBox("配套设备（只读）")
            box_layout = QFormLayout(box)
            bindings = device.get("bindings") or {}
            for label, key in (("冷冻水泵", "chwp"), ("冷却水泵", "cwp"), ("冷却塔", "ct")):
                value = bindings.get(key)
                edit = QLineEdit(("、".join(schema.tower_ids(value)) if key == "ct" else value) or "未指定")
                edit.setReadOnly(True)
                box_layout.addRow(label, edit)
            layout.addWidget(box)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Save)
        self.ok_button.setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_derived()
        self._connect_confirm_state()
        self._load_imported_rated_params()

    def _state(self):
        """当前编辑状态快照：用于判断“确定”是否仍无未保存修改。"""
        performance = self.device.get("performance") or {}
        return (self.model_combo.currentText().strip(),
                self.standby.isChecked(),
                tuple((key, round(spin.pending_value(), 6)) for key, spin in sorted(self.spins.items())),
                tuple((key, combo.currentText()) for key, combo in sorted(self.flags.items())),
                self.service_combo.currentData() if self.service_combo is not None else None,
                performance.get("source"), performance.get("file"))

    def _connect_confirm_state(self):
        """确认键：未修改时不可按；任一参数变化后恢复可按下。"""
        self._initial_state = self._state()
        self.ok_button.setEnabled(False)
        for spin in self.spins.values():
            spin.inputChanged.connect(self._refresh_confirm)
        for combo in self.flags.values():
            combo.currentTextChanged.connect(self._refresh_confirm)
        self.standby.toggled.connect(self._refresh_confirm)
        self.model_combo.currentTextChanged.connect(self._refresh_confirm)
        if self.service_combo is not None:
            self.service_combo.currentIndexChanged.connect(self._refresh_confirm)

    def _refresh_confirm(self, *_args):
        self.ok_button.setEnabled(self._state() != self._initial_state)
        self._refresh_restore_rated()

    def _load_imported_rated_params(self):
        """用工程内原性能表作为恢复基准，只比较可编辑的自动回填字段。"""
        self._imported_rated = {}
        performance = self.device.get("performance") or {}
        file_name = performance.get("file")
        if (performance.get("source") == "import" and file_name and self.project_root
                and Path(file_name).name == file_name):
            path = self.project_root / "input" / "Equipment Specification Sheet" / file_name
            if path.is_file():
                values, note = performance_service.rated_params(
                    self.device["kind"], path, self.device["params"])
                self._imported_rated = {
                    key: value for key, value in values.items()
                    if key in RATED_FIELDS[self.device["kind"]] and key not in AUTO_FIELDS[self.device["kind"]]
                    and key in self.spins}
                if not self._imported_rated:
                    fields = "、".join(RATED_FIELDS[self.device["kind"]])
                    self.rated_hint.setText(f"未自动回填：{fields}；{note}")
        for key in self._imported_rated:
            self.spins[key].inputChanged.connect(self._refresh_restore_rated)
        self._refresh_restore_rated()

    def _refresh_restore_rated(self, *_args):
        changed = self.selected_model_entry is None and any(
            self.spins[key].pending_value() != round(value, self.spins[key].decimals())
            for key, value in self._imported_rated.items())
        self.restore_rated.setEnabled(changed)

    def _restore_rated_params(self):
        for key, value in self._imported_rated.items():
            self.spins[key].setValue(value)
        self._refresh_restore_rated()

    def _populate_models(self, device):
        """列出本项目已有的同类设备型号。"""
        self.model_model.clear()
        for entry in self._project_entries(device):
            self._append_leaf(self.model_model, entry)

    @staticmethod
    def _append_leaf(parent, entry):
        leaf = QStandardItem(entry["model_name"])
        leaf.setEditable(False)
        leaf.setData(entry, Qt.UserRole)
        parent.appendRow(leaf)

    def _project_entries(self, device):
        """本项目已有同类型同分类设备的型号（排除自身与重名）。"""
        entries, seen = [], set()
        for item in (self.project or {}).get("devices", []):
            if item["kind"] != device["kind"] or item["id"] == device["id"]:
                continue
            if (item.get("category_path") or "") != (device.get("category_path") or ""):
                continue
            name = (item.get("model_name") or "").strip()
            if not name or name == CUSTOM_MODEL or name in seen:
                continue
            seen.add(name)
            performance = item.get("performance") or {}
            entries.append({"model_name": name,
                            "category_path": item.get("category_path") or "",
                            "file_name": performance.get("file"),
                            "sha256": performance.get("sha256"),
                            "grade": performance.get("grade"),
                            "rated": dict(item.get("params") or {}), "origin": "project"})
        return entries

    def iter_entries(self):
        """遍历下拉树中的全部型号条目（跳过分类与分组节点）。"""
        def walk(node):
            for row in range(node.rowCount()):
                child = node.item(row) if isinstance(node, QStandardItemModel) else node.child(row)
                entry = child.data(Qt.UserRole)
                if entry:
                    yield entry
                else:
                    yield from walk(child)
        yield from walk(self.model_model)

    def model_names(self):
        return [entry["model_name"] for entry in self.iter_entries()]

    def select_model(self, name):
        """按型号名选中并应用，返回是否成功（找不到或分类不符时为 False）。"""
        for entry in self.iter_entries():
            if entry["model_name"] == name:
                return self._apply_model_entry(entry)
        return False

    def _on_model_clicked(self, index):
        """点选型号叶子即回填额定性能；分类分组节点只负责展开/收起。"""
        if self._applying_model or not index.isValid():
            return
        if self.model_model.rowCount(index) > 0:
            return
        entry = index.data(Qt.UserRole)
        if not entry:
            return
        self._applying_model = True
        try:
            self._apply_model_entry(entry)
        finally:
            self._applying_model = False

    def _apply_model_entry(self, entry):
        """应用本项目已保存型号的额定参数与性能表。"""
        category = entry.get("category_path") or ""
        current = self.device.get("category_path") or ""
        if category != current:
            QMessageBox.warning(
                self, "分类不一致",
                f"{entry['model_name']} 属于「{category or '未分类'}」，"
                f"与当前设备的「{current or '未分类'}」不一致，未应用。")
            return False
        self.selected_model_entry = entry
        self.restore_rated.setEnabled(False)
        self.delete_performance.setEnabled(bool(entry.get("file_name")))
        self.model_combo.setCurrentText(entry["model_name"])
        rated = entry.get("rated") or {}
        if "风机风量" in rated:
            self._automatic_tower_fan_airflow = False
        self._automatic_flow_limits.difference_update(rated)
        for key, spin in self.spins.items():
            if key in rated:
                spin.setValue(float(rated[key]))
        for key, combo in self.flags.items():
            if key in rated:
                combo.setCurrentText(str(rated[key]))
        self.rated_hint.setText("本项目型号：沿用该设备已保存的额定参数")
        if self.device["kind"] == "chiller":
            self._auto_flows()
        return True

    def _delete_performance(self):
        """删除已导入的性能表引用，并清零由额定工况点自动填充的参数。"""
        performance = self.device.get("performance") or {}
        if performance.get("source", "default") == "default":
            QMessageBox.information(self, "删除性能参数", "当前设备未使用性能表。")
            return
        file_name = performance.get("file")
        label = file_name or "性能表"
        if QMessageBox.question(
                self, "删除性能参数",
                f"删除 {label} 及其自动填充的额定参数？\n保存后性能表将从工程中移除。") != QMessageBox.Yes:
            return
        self.removed_performance_file = file_name
        self.device["performance"] = {"source": "default", "file": None,
                                      "sha256": None, "grade": None}
        self.selected_model_entry = None
        self._imported_rated = {}
        self.restore_rated.setEnabled(False)
        for key in RATED_FIELDS[self.device["kind"]]:
            spin = self.spins.get(key)
            if spin is not None:
                # 温度类字段允许 0 时清零；额定容量/流量等正值字段回到控件下限。
                spin.setValue(0.0 if spin.minimum() <= 0 <= spin.maximum() else spin.minimum())
        self.rated_hint.setText("已删除性能表；额定参数已清零，请重新填写后保存")
        self.delete_performance.setEnabled(False)
        self._refresh_confirm()

    def _fill_service_hosts(self):
        key = LINK_KEYS[self.device["kind"]][0]
        self.service_combo.addItem("未指定", None)
        current = None
        for chiller in self.project["devices"]:
            if chiller["kind"] != "chiller":
                continue
            value = (chiller.get("bindings") or {}).get(key)
            identifiers = schema.tower_ids(value) if key == "ct" else [value]
            if self.device["id"] in identifiers:
                current = chiller["id"]
            label = f"{chiller['id']}　{chiller.get('model_name') or ''}".strip()
            if chiller.get("standby"):
                label += "（备用）"
            self.service_combo.addItem(label, chiller["id"])
        if current:
            index = self.service_combo.findData(current)
            if index >= 0:
                self.service_combo.setCurrentIndex(index)

    @staticmethod
    def _sync_pump_vfd(value, motor):
        """水泵非变频时，专用变频电机强制为否并置灰。"""
        if value == "否":
            motor.setCurrentText("否")
            motor.setEnabled(False)
        else:
            motor.setEnabled(True)

    def _update_derived(self):
        if self.device["kind"] == "chiller":
            capacity = self.spins["额定制冷量"].value()
            cop = self.spins["额定COP"].value()
            text = f"额定输入功率 ≈ {capacity / cop:,.2f} kW" if cop > 0 else "额定输入功率：—"
        elif self.device["kind"] == "tower":
            flow = self.spins["额定冷却水量"].value()
            if self._automatic_tower_fan_airflow:
                fan_flow = self.spins["风机风量"]
                with QSignalBlocker(fan_flow):
                    fan_flow.setValue(flow * 500 if flow > 0 else fan_flow.minimum())
            hot = self.spins["额定进塔水温"].value()
            cold = self.spins["额定出塔水温"].value()
            text = f"额定排热量 ≈ {1.163 * flow * (hot - cold):,.2f} kW"
        else:
            text = ""
        self.derived.setText(text)

    def _mark_tower_fan_airflow_manual(self, _value):
        self._automatic_tower_fan_airflow = False

    def _update_flow_limits(self, _value=None, *, rated_params=None):
        if not self._automatic_flow_limits:
            return
        if rated_params is None:
            rated_params = {key: spin.value() for key, spin in self.spins.items()}
        defaults = schema.flow_limit_defaults(self.device["kind"], rated_params)
        for key in self._automatic_flow_limits & defaults.keys():
            spin = self.spins[key]
            with QSignalBlocker(spin):
                spin.setValue(defaults[key])
        if hasattr(self, "_initial_state"):
            self._refresh_confirm()

    def _auto_flows(self):
        if self.device["kind"] != "chiller":
            return
        values = {key: spin.value() for key, spin in self.spins.items()}
        chw, cw = schema.chiller_flow_rates(values)
        for key, value in (("冷冻水额定流量", chw), ("冷却水额定流量", cw)):
            self.spins[key].setValue(value)
        self._update_flow_limits()

    def accept(self):
        params = self.device["params"]
        for spin in self.spins.values():
            spin.interpretText()
        for key, spin in self.spins.items():
            params[key] = spin.value()
        for key, combo in self.flags.items():
            params[key] = combo.currentText()
        self.device["model_name"] = self.model_combo.currentText().strip()
        self.device["standby"] = self.standby.isChecked()
        params["备用设备"] = "是" if self.device["standby"] else "否"
        if self.selected_model_entry is not None:
            entry = self.selected_model_entry
            if entry.get("file_name"):
                self.device["performance"] = {"source": "import",
                                              "file": entry["file_name"],
                                              "sha256": entry["sha256"],
                                              "grade": entry["grade"]}
            else:
                self.device["performance"] = {"source": "default", "file": None,
                                              "sha256": None, "grade": None}
        try:
            schema._validate_params(self.device)
            schema._validate_performance(self.device, None)
        except schema.ProjectError as exc:
            QMessageBox.warning(self, "参数不完整", chinese_message(exc))
            return
        if self.service_combo is not None:
            self.service_chiller = self.service_combo.currentData()
            if self.service_chiller and self.device["kind"] != "tower":
                key = LINK_KEYS[self.device["kind"]][0]
                chiller = next(d for d in self.project["devices"]
                               if d["id"] == self.service_chiller)
                occupied = (chiller.get("bindings") or {}).get(key)
                if occupied and occupied != self.device["id"]:
                    answer = QMessageBox.question(
                        self, "服务关系变更",
                        f"{self.service_chiller} 当前由 {occupied} 服务，是否改由 {self.device['id']} 服务？")
                    if answer != QMessageBox.Yes:
                        return
        super().accept()
