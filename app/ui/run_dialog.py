"""运行设置：运行模式、优化器与控制参数（人工开机模式参数固定不可编辑）。"""

import copy

from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QGridLayout, QGroupBox, QLabel, QLineEdit,
                               QMessageBox, QTabWidget, QVBoxLayout, QWidget)

from app.ui.localization import chinese_message
from app.domain import schema
from app.domain.modes import MODE_TABLE, mode_label
from app.services import user_service
from app.ui.widgets import NumberBox, track_numeric_changes

MODES = MODE_TABLE
OPTIMIZERS = ((schema.DEFAULT_OPTIMIZER, f"lionOPT（{mode_label('M4')}）"),
              ("milp_pso", "MILP + PSO"), ("grid", "网格搜索"))
LIONOPT_HINT = (f"选择 lionOPT 时，{mode_label('M4')}使用快速寻优；"
                "其余模式使用各自控制策略。")
FLOW_MODES = ("温差控制", "负荷-流量模型")
FLOW_ALIASES = {"二八特征模型": "负荷-流量模型"}
SUPPLY_RULES = ("固定出水温度", "负荷-温度规则")
SUPPLY_ALIASES = {"内置温度规则": "负荷-温度规则"}
CW_INLET_RULES = ("湿球温度+最小逼近度",)

DEFAULT_CONTROL = {"chw_flow_mode": "负荷-流量模型", "chw_delta_c": None, "cw_delta_c": 5.0,
                   "cw_inlet_rule": "湿球温度+最小逼近度", "chw_supply_rule": "负荷-温度规则",
                   "chw_supply_fixed_c": None}


class RunSettingsDialog(QDialog):
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("运行设置")
        self.setMinimumWidth(520)
        run = project.get("run") or {}
        selected = set(run.get("modes") or [])

        layout = QVBoxLayout(self)
        mode_box = QGroupBox("运行模式")
        mode_grid = QGridLayout(mode_box)
        self.mode_checks = {}
        for index, (mode, label) in enumerate(MODES):
            check = QCheckBox(label)
            check.setChecked(mode == "M0" or mode in selected)
            if mode == "M0":
                # 人工开机模式提供节能率比较基线，任何模式下都强制计算，不允许取消。
                check.setEnabled(False)
                check.setToolTip("人工开机模式为比较基线，始终参与计算")
            self.mode_checks[mode] = check
            mode_grid.addWidget(check, index // 3, index % 3)
        layout.addWidget(mode_box)

        optimizer_box = QGroupBox("优化器")
        optimizer_form = QFormLayout(optimizer_box)
        self.optimizer = QComboBox()
        self.optimizer.setToolTip(LIONOPT_HINT)
        for key, label in OPTIMIZERS:
            self.optimizer.addItem(label, key)
        current = run.get("optimizer") or OPTIMIZERS[0][0]
        self.optimizer.setCurrentIndex(max(0, self.optimizer.findData(current)))
        optimizer_form.addRow(f"{mode_label('M4')} 寻优方法", self.optimizer)
        layout.addWidget(optimizer_box)

        control_box = QGroupBox("控制参数（变频自动 / 优控变频 / 基础群控）")
        control_layout = QVBoxLayout(control_box)
        self.tabs = QTabWidget()
        self.rows = {}
        names = dict(MODES)
        for mode in ("M1", "M2", "M3"):
            page, row = self._control_page(mode)
            self.rows[mode] = row
            self.tabs.addTab(page, names[mode])
        control_layout.addWidget(self.tabs)
        layout.addWidget(control_box)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Save)
        self.ok_button.setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._sync_conditional()

        # 确认键：未修改时不可按；任一参数变化后恢复可按下。
        self._initial_state = self._state()
        self.ok_button.setEnabled(False)
        for check in self.mode_checks.values():
            check.toggled.connect(self._refresh_confirm)
        self.optimizer.currentIndexChanged.connect(self._refresh_confirm)
        for row in self.rows.values():
            row["flow"].currentTextChanged.connect(self._refresh_confirm)
            row["supply"].currentTextChanged.connect(self._refresh_confirm)
            row["inlet"].currentTextChanged.connect(self._refresh_confirm)
            row["delta"].inputChanged.connect(self._refresh_confirm)
            row["fixed"].inputChanged.connect(self._refresh_confirm)
            row["cw_delta"].inputChanged.connect(self._refresh_confirm)

    def _state(self):
        return (tuple(mode for mode, _label in MODES if self.mode_checks[mode].isChecked()),
                self.optimizer.currentData(),
                tuple((mode, row["flow"].currentText(), round(row["delta"].pending_value(), 6),
                       row["supply"].currentText(), round(row["fixed"].pending_value(), 6),
                       row["inlet"].currentText().strip(), round(row["cw_delta"].pending_value(), 6))
                      for mode, row in sorted(self.rows.items())))

    def _refresh_confirm(self, *_args):
        self.ok_button.setEnabled(self._state() != self._initial_state)

    def _control_page(self, mode):
        setting = {**DEFAULT_CONTROL, **(self.project["control"].get(mode) or {})}
        system = self.project.get("system") or {}
        page = QWidget()
        form = QFormLayout(page)

        flow = QComboBox()
        flow.addItems(FLOW_MODES)
        flow_value = FLOW_ALIASES.get(setting.get("chw_flow_mode"), setting.get("chw_flow_mode"))
        flow.setCurrentText(flow_value if flow_value in FLOW_MODES else FLOW_MODES[1])

        delta = NumberBox()
        delta.setRange(0.0, 50.0)
        delta.setDecimals(2)
        delta.setValue(float(setting.get("chw_delta_c") or 0.0))

        supply = QComboBox()
        supply.addItems(SUPPLY_RULES)
        supply_value = SUPPLY_ALIASES.get(setting.get("chw_supply_rule"),
                                          setting.get("chw_supply_rule"))
        supply.setCurrentText(supply_value if supply_value in SUPPLY_RULES else SUPPLY_RULES[1])

        fixed = NumberBox()
        fixed.setRange(-20.0, 100.0)
        fixed.setDecimals(2)
        fixed.setValue(float(setting.get("chw_supply_fixed_c")
                             or system.get("chw_supply_min_c") or 7.0))

        inlet = QComboBox()
        inlet.setEditable(True)
        inlet.addItems(CW_INLET_RULES)
        inlet.setCurrentText(setting.get("cw_inlet_rule") or CW_INLET_RULES[0])

        cw_delta = NumberBox()
        cw_delta.setRange(0.0, 50.0)
        cw_delta.setDecimals(2)
        cw_delta.setValue(float(setting.get("cw_delta_c")
                                or system.get("cw_delta_max_c") or 5.0))

        form.addRow("冷冻水流量控制方式", flow)
        form.addRow("冷冻水设定温差（℃）", delta)
        form.addRow("冷冻水供水温度规则", supply)
        form.addRow("固定供水温度（℃）", fixed)
        form.addRow("冷却水进主机温度规则", inlet)
        form.addRow("冷却水控制温差（℃）", cw_delta)

        flow.currentTextChanged.connect(self._sync_conditional)
        supply.currentTextChanged.connect(self._sync_conditional)
        return page, {"flow": flow, "delta": delta, "cw_delta": cw_delta,
                      "inlet": inlet, "supply": supply, "fixed": fixed}

    def _sync_conditional(self):
        for row in self.rows.values():
            row["delta"].setEnabled(row["flow"].currentText() == "温差控制")
            row["fixed"].setEnabled(row["supply"].currentText() == "固定出水温度")

    def _warn(self, message):
        QMessageBox.warning(self, "参数无效", message)

    def accept(self):
        modes = [mode for mode, _label in MODES if self.mode_checks[mode].isChecked()]
        if not modes:
            self._warn("请至少选择一个运行模式")
            return
        system = self.project.get("system") or {}
        controls = {}
        for mode in ("M1", "M2", "M3"):
            row = self.rows[mode]
            flow = row["flow"].currentText()
            for widget in (row["delta"], row["cw_delta"], row["fixed"]):
                widget.interpretText()
            delta = None
            if flow == "温差控制":
                delta = row["delta"].value()
                low = float(system.get("chw_delta_min_c") or 0)
                high = float(system.get("chw_delta_max_c") or 0)
                if delta <= 0 or not low <= delta <= high:
                    self._warn(f"{mode} 采用温差控制时，设定温差须在 "
                               f"{low:g}–{high:g}℃ 之间")
                    return
            cw_delta = row["cw_delta"].value()
            low = float(system.get("cw_delta_min_c") or 0)
            high = float(system.get("cw_delta_max_c") or 0)
            lower = 0.0 if mode == "M1" else low
            if cw_delta <= lower or cw_delta > high:
                if mode == "M1":
                    self._warn(f"{mode} 的冷却水目标温差须大于 0 且不超过 {high:g}℃")
                else:
                    self._warn(f"{mode} 的冷却水目标温差须在 {low:g}–{high:g}℃ 之间")
                return
            inlet = row["inlet"].currentText().strip()
            if not inlet:
                self._warn(f"{mode} 缺少冷却水进主机温度规则")
                return
            supply = row["supply"].currentText()
            fixed = None
            if supply == "固定出水温度":
                fixed = row["fixed"].value()
                low = float(system.get("chw_supply_min_c") or 0)
                high = float(system.get("chw_supply_max_c") or 0)
                if not low <= fixed <= high:
                    self._warn(f"{mode} 的固定供水温度须在 {low:g}–{high:g}℃ 之间")
                    return
            controls[mode] = {"chw_flow_mode": flow, "chw_delta_c": delta,
                              "cw_delta_c": cw_delta, "cw_inlet_rule": inlet,
                              "chw_supply_rule": supply, "chw_supply_fixed_c": fixed}

        draft = copy.deepcopy(self.project)
        draft.setdefault("run", {})["modes"] = modes
        draft["run"]["optimizer"] = self.optimizer.currentData()
        project_controls = draft.setdefault("control", {})
        project_controls.pop("M1A", None)
        project_controls.pop("M5", None)
        project_controls.update(copy.deepcopy(controls))
        try:
            schema.validate(draft, strict=False)
        except schema.ProjectError as exc:
            self._warn(chinese_message(exc))
            return
        self.project["run"] = draft["run"]
        self.project["control"] = draft["control"]
        super().accept()


class _AlphaBox(NumberBox):
    """α 输入框：箭头在 0.10~1.00 内调节，手动输入允许超限以便弹窗告警。"""

    LOW = 0.1
    HIGH = 1.0

    def __init__(self, parent=None):
        super().__init__(parent)
        # 数值范围放宽，超限由对话框在确认时提示；箭头由 stepBy 限制在 LOW~HIGH。
        self.setRange(-9999.0, 9999.0)
        self.setDecimals(2)
        self.setSingleStep(0.01)
        self.setButtonSymbols(QAbstractSpinBox.UpDownArrows)

    def stepBy(self, steps):
        value = min(max(self.value() + steps * self.singleStep(), self.LOW), self.HIGH)
        self.setValue(value)


class AlphaSettingsDialog(QDialog):
    """负荷-流量指数 α 设置（仅影响采用负荷-流量模型的模式）。"""

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("负荷-流量指数设置")
        self.setMinimumWidth(520)
        system = project.get("system") or {}

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.alpha = _AlphaBox()
        self.alpha.setValue(float(system.get("flow_model_alpha") or schema.FLOW_ALPHA_DEFAULT))
        form.addRow("负荷-流量指数 α", self.alpha)
        layout.addLayout(form)

        note = QLabel("设定流量=额定流量 × (负荷 ÷ 峰值负荷)^α")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Save)
        self.ok_button.setText("确定")
        track_numeric_changes(self.ok_button, (self.alpha,))
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.addButton("恢复为默认值", QDialogButtonBox.ResetRole).clicked.connect(
            self.restore_default)
        layout.addWidget(buttons)

    def restore_default(self):
        """恢复为引擎默认值 1.0。"""
        self.alpha.setValue(schema.FLOW_ALPHA_DEFAULT)

    def accept(self):
        self.alpha.interpretText()
        value = round(self.alpha.value(), 2)
        if not _AlphaBox.LOW <= value <= _AlphaBox.HIGH:
            QMessageBox.warning(self, "参数无效", "负荷-流量指数 α 须在 0.10–1.00 之间")
            return
        self.project.setdefault("system", {})["flow_model_alpha"] = value
        super().accept()


class WetBulbChwCorrectionDialog(QDialog):
    """M3/M4 冷冻水出水温度的湿球修正设置。"""

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("湿球-冷冻水修正")
        self.setMinimumWidth(560)
        system = project.get("system") or {}

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.coefficient = NumberBox()
        self.coefficient.setRange(0.0, 0.5)
        self.coefficient.setDecimals(2)
        self.coefficient.setSingleStep(0.01)
        self.coefficient.setSuffix(" ℃/℃")
        self.coefficient.setValue(float(system.get(
            "wet_bulb_chw_coefficient", schema.WET_BULB_CHW_COEFFICIENT_DEFAULT)))
        self.reference = NumberBox()
        self.reference.setRange(18.0, 32.0)
        self.reference.setDecimals(1)
        self.reference.setSingleStep(0.5)
        self.reference.setSuffix(" ℃")
        self.reference.setValue(float(system.get(
            "wet_bulb_chw_reference_c", schema.WET_BULB_CHW_REFERENCE_DEFAULT)))
        form.addRow("湿球-冷冻水修正系数 k", self.coefficient)
        form.addRow("参考湿球温度", self.reference)
        layout.addLayout(form)

        note = QLabel("用于修正 M3/M4 的冷冻水出水温度参考值。系数为 0 时不修正；"
                      "修正值=k×（时段湿球温度−参考湿球温度）。最终温度仍受负荷能力及"
                      "冷冻水温度上下限约束。")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Save)
        self.ok_button.setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.addButton("恢复默认设置", QDialogButtonBox.ResetRole).clicked.connect(
            self.restore_default)
        layout.addWidget(buttons)

    def restore_default(self):
        self.coefficient.setValue(schema.WET_BULB_CHW_COEFFICIENT_DEFAULT)
        self.reference.setValue(schema.WET_BULB_CHW_REFERENCE_DEFAULT)

    def accept(self):
        self.project.setdefault("system", {}).update({
            "wet_bulb_chw_coefficient": round(self.coefficient.value(), 2),
            "wet_bulb_chw_reference_c": round(self.reference.value(), 1),
        })
        super().accept()


class SettingsAuthDialog(QDialog):
    """进入运行设置类窗口前的身份验证：校验用户名与密码。"""

    def __init__(self, username, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle("身份验证")
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        hint = QLabel(f"修改「{title}」需要验证用户名与密码。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        self.username_edit = QLineEdit(username or "")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.returnPressed.connect(self.accept)
        form.addRow("用户名", self.username_edit)
        form.addRow("密码", self.password_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.password_edit.setFocus()

    def accept(self):
        if not user_service.authenticate(self.username_edit.text().strip(),
                                         self.password_edit.text()):
            QMessageBox.warning(self, "身份验证失败", "用户名或密码不正确")
            self.password_edit.clear()
            self.password_edit.setFocus()
            return
        super().accept()


class TowerCoefficientDialog(QDialog):
    """冷却塔性能系数设置（仅影响采用 A 级额定点模型的冷却塔换热计算）。"""

    NOTE = ("若要冷却塔换热量减小，应该：\n"
            "1、减小 c1（相当于降低了冷却塔的基础传热效率），设置值 1.53~4.43；\n"
            "2、增大 c2（相当于增大了水气流量比对换热的影响权重），设置值 0.62~1.32；\n"
            "3、c3 对换热量影响不确定，需结合实际数据判断。")

    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("冷却塔性能系数设置")
        self.setMinimumWidth(560)
        system = project.get("system") or {}

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.editors = {}
        for key, label, default, _low, _high in schema.TOWER_COEFFICIENTS:
            box = NumberBox()
            # 数值范围放宽，超限由对话框在确认时提示，便于用户看清输入值。
            box.setRange(-9999.0, 9999.0)
            box.setDecimals(3)
            box.setSingleStep(0.01)
            box.setButtonSymbols(QAbstractSpinBox.UpDownArrows)
            box.setValue(float(system.get(key) if system.get(key) is not None else default))
            form.addRow(label, box)
            self.editors[key] = box
        layout.addLayout(form)

        note = QLabel(self.NOTE)
        note.setWordWrap(True)
        layout.addWidget(note)
        scope = QLabel("说明：系数作用于冷却塔换热能力 Q∝c1·mw^c3/(1+c2·(mw/ma)^c3)·ΔT；"
                       "有可辨识性能表的冷却塔按性能表计算，不受此处设置影响。")
        scope.setWordWrap(True)
        scope.setStyleSheet("color:#6b7280;")
        layout.addWidget(scope)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Save)
        self.ok_button.setText("确定")
        track_numeric_changes(self.ok_button, self.editors.values())
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.addButton("恢复为默认值", QDialogButtonBox.ResetRole).clicked.connect(
            self.restore_default)
        layout.addWidget(buttons)

    def restore_default(self):
        """恢复为默认值（引擎当前使用的 4.2 / 1.32 / 1.11）。"""
        for key, _label, default, _low, _high in schema.TOWER_COEFFICIENTS:
            self.editors[key].setValue(default)

    def accept(self):
        values = {}
        for key, label, _default, low, high in schema.TOWER_COEFFICIENTS:
            box = self.editors[key]
            box.interpretText()
            value = round(box.value(), 3)
            if high is None:
                if value <= 0:
                    QMessageBox.warning(self, "参数无效", f"{label} 须大于 0")
                    return
            elif not low <= value <= high:
                QMessageBox.warning(self, "参数无效",
                                    f"{label} 须在 {low:g}~{high:g} 之间")
                return
            values[key] = value
        self.project.setdefault("system", {}).update(values)
        super().accept()
