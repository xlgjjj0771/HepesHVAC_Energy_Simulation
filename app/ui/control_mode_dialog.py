"""系统控制模式交互界面（第一步）。

界面参考《控制模式交互界面.pdf》布局：
- 顶部一行：左侧“控制模式选择区”（人工开机模式锁定＋其余模式勾选）、
  右侧“设备关联清单区”
- 中部左右分栏：左侧控制模式设置区与运行日志区，右侧为结果分析区；
  右侧“结果分析区”（占满剩余一半宽度）直接内嵌运行结果分析视图
  （KPI 卡片、曲线、时段明细与模式对比，随计算完成自动刷新）
- 卡片可“确定”（写回 project.control）、“取消”（恢复保存值）、“单独计算”
  （按人工开机模式＋该模式组合运行，结果写入工程 output/）
- 本界面为全尺寸页面：与主界面共用同一主窗口与菜单栏（QStackedWidget 切换），
  点击顶部菜单“冷热源系统/文件/控制模式”等进行页面间的进出切换
"""

import copy
import time
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                               QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from app.ui.localization import chinese_message
from app.domain import schema
from app.domain.modes import mode_label
from app.domain.schema import tower_ids
from app.services import result_service
from app.ui.result_dialog import ResultView
from app.ui.run_dialog import (CW_INLET_RULES, DEFAULT_CONTROL, FLOW_ALIASES, FLOW_MODES, MODES,
                               LIONOPT_HINT, OPTIMIZERS, SUPPLY_ALIASES, SUPPLY_RULES)
from app.ui.widgets import NumberBox
from app.ui.workers import CalculateWorker

MODE_NAMES = dict(MODES)
# 需要参数卡片的模式；全局寻优不需要人工参数。
PARAM_MODES = ("M1", "M2", "M3")
FIXED_SUPPLY_MODES = ("M1",)
ASSOC_HEADERS = ("主机", "冷冻水泵", "冷却水泵", "冷却塔")
# 控制模式选择卡的配色（M0 深蓝灰，其余按序取彩色）。
MODE_CARD_COLORS = ("#475569", "#ef4444", "#f59e0b", "#22c55e", "#06b6d4")


class _ModeCheckCard(QFrame):
    """控制模式选择卡：点选切换；未选灰色，选中彩色且边框加粗。

    提供 isChecked()/setChecked(bool)/setEnabled(bool)/toggled(bool) 接口，
    语义与原先的复选框一致（M0 锁定为始终选中）。
    """

    toggled = Signal(bool)

    def __init__(self, mode, label, color, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.locked = False
        self._color = color
        self._checked = False
        self.setObjectName("ModeCheckCard")
        self.setFrameShape(QFrame.StyledPanel)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(96, 76)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(0)
        title = QLabel(label)
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("font-weight:700;font-size:12pt;")
        sub = QLabel(mode)
        sub.setAlignment(Qt.AlignCenter)
        sub.setStyleSheet("font-size:9pt;color:#94a3b8;")
        layout.addWidget(title)
        layout.addWidget(sub)
        self._apply_style()

    def isChecked(self):
        return self._checked

    def setChecked(self, checked):
        if checked != self._checked:
            self._checked = checked
            self._apply_style()
            self.toggled.emit(checked)

    def setEnabled(self, enabled):
        super().setEnabled(enabled)
        self._apply_style()

    def _apply_style(self):
        # 样式参考方案展示页“选择月份区”的月份卡片：选中彩色填充＋加粗边框，
        # 未选浅灰填充＋细边框；矩形（小圆角）。
        if self._checked:
            color = QColor(self._color)
            fill = color.darker(105).name()
            border = color.darker(145).name()
            width = 4
            text = "#ffffff"
        else:
            fill = "#f6f7f8"
            border = "#d1d5db"
            width = 1
            text = "#1f2937"
        self.setStyleSheet(
            f"#ModeCheckCard {{ border:{width}px solid {border}; "
            f"border-radius:2px; background:{fill}; }}"
            f"#ModeCheckCard QLabel {{ border:none; background:transparent; color:{text}; }}")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled() and not self.locked:
            self.setChecked(not self._checked)
        super().mousePressEvent(event)


class _ModeCard(QFrame):
    """单个控制模式的参数卡片：运行参数与运行/取消/确定操作。"""

    def __init__(self, mode, dialog, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.dialog = dialog
        self.setObjectName("ModeCard")
        # 卡片宽度：适配单行 3 张布局，随左栏（约半屏）宽度在限值内伸缩
        self.setMinimumWidth(180)
        self.setMaximumWidth(300)
        self.setFrameShape(QFrame.StyledPanel)

        layout = QVBoxLayout(self)
        title = QLabel(f"{mode} {MODE_NAMES.get(mode, mode)}")
        title.setStyleSheet("font-weight:600;")
        layout.addWidget(title)

        self.has_params = mode in PARAM_MODES
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#6b7280;")
        if self.has_params:
            form = QFormLayout()
            self.flow = QComboBox()
            self.flow.addItems(FLOW_MODES)
            self.delta = NumberBox()
            self.delta.setRange(0.0, 50.0)
            self.delta.setDecimals(2)
            self.supply = QComboBox()
            if mode in FIXED_SUPPLY_MODES:
                self.supply.addItem(SUPPLY_RULES[0])
            else:
                self.supply.addItems(SUPPLY_RULES)
            self.fixed = NumberBox()
            self.fixed.setRange(-20.0, 100.0)
            self.fixed.setDecimals(2)
            self.inlet = QComboBox()
            self.inlet.setEditable(True)
            self.inlet.addItems(CW_INLET_RULES)
            self.cw_delta = NumberBox()
            self.cw_delta.setRange(0.0, 50.0)
            self.cw_delta.setDecimals(2)
            form.addRow("冷冻水流量控制方式", self.flow)
            form.addRow("冷冻水设定温差（℃）", self.delta)
            form.addRow("冷冻水供水温度规则", self.supply)
            form.addRow("固定供水温度（℃）", self.fixed)
            form.addRow("冷却水进主机温度规则", self.inlet)
            form.addRow("冷却水控制温差（℃）", self.cw_delta)
            self.flow.currentTextChanged.connect(self._sync_conditional)
            self.supply.currentTextChanged.connect(self._sync_conditional)
            layout.addLayout(form)
        else:
            if mode == "M4":
                hint = QLabel("寻优模式无需人工设置控制参数，\n"
                              "控制策略由优化器与系统配置自动确定。\n"
                              "请在本卡片内选择寻优方法。")
                hint.setWordWrap(True)
                hint.setStyleSheet("color:#6b7280;")
                layout.addWidget(hint)
                optimizer_form = QFormLayout()
                self.optimizer = QComboBox()
                self.optimizer.setToolTip(LIONOPT_HINT)
                for key, label in OPTIMIZERS:
                    self.optimizer.addItem(label, key)
                self.optimizer.currentIndexChanged.connect(
                    lambda _index: self.dialog._on_optimizer_changed(self.optimizer))
                optimizer_form.addRow("寻优方法", self.optimizer)
                layout.addLayout(optimizer_form)
            else:
                self.optimizer = None
                hint = QLabel("寻优模式无需人工设置控制参数，\n"
                              "控制策略由优化器与系统配置自动确定。")
                hint.setWordWrap(True)
                hint.setStyleSheet("color:#6b7280;")
                layout.addWidget(hint)
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.run_button = QPushButton("单独计算")
        self.run_button.clicked.connect(lambda: dialog.run_mode(mode))
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self.reload)
        self.save_button = QPushButton("确定")
        self.save_button.clicked.connect(self._confirm)
        buttons.addWidget(self.run_button)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        if self.has_params:
            # 参数变动后“确定”恢复可按下；未变动时保持已确认（置灰）状态。
            for widget in (self.flow, self.supply, self.inlet):
                widget.currentTextChanged.connect(self._mark_pending)
            for widget in (self.delta, self.fixed, self.cw_delta):
                widget.inputChanged.connect(self._mark_pending)

        if not self.has_params:
            note = "寻优模式无需参数设置"
            self.cancel_button.setEnabled(False)
            self.save_button.setEnabled(False)
            self.cancel_button.setToolTip(note)
            self.save_button.setToolTip(note)
        self.reload()

    def set_lit(self, enabled):
        """点亮（可编辑）或置灰（不可编辑）。"""
        self.setEnabled(enabled)
        if enabled:
            self.setStyleSheet(
                "#ModeCard { border:1px solid #1f6f8b; border-radius:6px; background:#f0f8fb; }")
        else:
            self.setStyleSheet(
                "#ModeCard { border:1px solid #e5e7eb; border-radius:6px; background:#f6f7f8; }")

    def _sync_conditional(self):
        if not self.has_params:
            return
        self.delta.setEnabled(self.flow.currentText() == "温差控制")
        self.fixed.setEnabled(self.supply.currentText() == "固定出水温度")

    def _mark_pending(self, *_args):
        """任一参数变动后，“确定”键恢复可按下。"""
        if self.has_params:
            self.save_button.setEnabled(True)

    def _confirm(self):
        """确认并写回工程；成功后“确定”置灰，直到参数再次变动。"""
        if self.dialog.save_mode(self.mode):
            self.save_button.setEnabled(False)

    def reload(self):
        """从工程配置读回保存值；对应卡片“取消”。"""
        if not self.has_params:
            self.status_label.setText("寻优模式")
            return
        project = self.dialog.project or {}
        setting = {**DEFAULT_CONTROL, **((project.get("control") or {}).get(self.mode) or {})}
        system = project.get("system") or {}
        flow_value = FLOW_ALIASES.get(setting.get("chw_flow_mode"), setting.get("chw_flow_mode"))
        self.flow.blockSignals(True)
        self.flow.setCurrentText(flow_value if flow_value in FLOW_MODES else FLOW_MODES[1])
        self.flow.blockSignals(False)
        self.delta.setValue(float(setting.get("chw_delta_c") or 0.0))
        supply_allowed = ((SUPPLY_RULES[0],) if self.mode in FIXED_SUPPLY_MODES
                          else SUPPLY_RULES)
        supply_value = SUPPLY_ALIASES.get(setting.get("chw_supply_rule"),
                                          setting.get("chw_supply_rule"))
        self.supply.blockSignals(True)
        self.supply.setCurrentText(supply_value if supply_value in supply_allowed
                                   else supply_allowed[-1])
        self.supply.blockSignals(False)
        self.fixed.setValue(float(setting.get("chw_supply_fixed_c")
                                  or system.get("chw_supply_min_c") or 7.0))
        self.inlet.setCurrentText(setting.get("cw_inlet_rule") or CW_INLET_RULES[0])
        self.cw_delta.setValue(float(setting.get("cw_delta_c") or 5.0))
        self._sync_conditional()
        self.save_button.setEnabled(False)
        self.status_label.setText("已恢复保存值")


class ControlModePage(QWidget):
    """控制模式交互页面：选择→点亮卡片→设置/确定→逐卡片单独计算→结果分析。"""

    def __init__(self, main_window, parent=None):
        super().__init__(parent)
        self.window = main_window
        self.project = main_window.project or {}
        self.root = main_window.root
        self._worker = None
        self._decision_box = None
        self._busy = False
        self._run_mode_now = None
        self._running_modes = ()
        self._results_changed = False

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # 顶部一行：左侧“控制模式选择区”＋右侧“设备关联清单区”
        top = QSplitter(Qt.Horizontal)
        top.addWidget(self._build_mode_select_box())
        top.addWidget(self._build_assoc_box())
        top.setSizes([700, 680])
        layout.addWidget(top, 0)

        # 中部：左侧“控制模式设置区1＋设置区2”（卡片标题为新的模式名称），右侧“结果分析区”
        self.cards = {}
        self.setting_groups = {}
        self.setting_grids = {}
        middle = QSplitter(Qt.Horizontal)
        left = QSplitter(Qt.Vertical)
        left.addWidget(self._build_setting_group("控制模式设置区1", ("M1", "M2", "M3")))
        left.addWidget(self._build_setting_group("控制模式设置区2", ("M4",)))
        # 左侧列底部为“运行日志区”（宽约 1/3），右侧空白由结果分析区占领
        log_box = self._build_log_box()
        log_box.setMaximumHeight(220)
        left.addWidget(log_box)
        left.setStretchFactor(0, 3)
        left.setStretchFactor(1, 3)
        left.setStretchFactor(2, 2)
        middle.addWidget(left)
        # 全局寻优（M4）卡片内的“寻优方法”下拉框为唯一编辑入口（选择区不再放置）
        self.optimizer_combo = self.cards["M4"].optimizer
        middle.addWidget(self._build_result_box())
        # 左 1/3、右 2/3：结果分析区（内嵌视图）占屏幕约 2/3 宽度
        middle.setStretchFactor(0, 1)
        middle.setStretchFactor(1, 2)
        layout.addWidget(middle, 1)

        self._fill_assoc_table()
        self._sync_card_lit()
        self._load_optimizer_from_project()
        self.reload_results()

    # ---------- 布局 ----------

    def _build_mode_select_box(self):
        box = QGroupBox("控制模式选择区")
        body = QVBoxLayout(box)
        tip = QLabel("人工开机模式强制参与，无需设置；"
                     f"勾选其余模式点亮对应参数卡片；{MODE_NAMES['M4']}的寻优方法请在卡片内选择；"
                     "控制策略由所选模式与系统配置确定。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#6b7280;")
        body.addWidget(tip)

        checks = QGridLayout()
        checks.setHorizontalSpacing(6)
        checks.setVerticalSpacing(0)
        self.mode_checks = {}
        for index, (mode, label) in enumerate(MODES):
            card = _ModeCheckCard(mode, label, MODE_CARD_COLORS[index])
            card.toggled.connect(lambda _=False: self._sync_card_lit())
            if mode == "M0":
                card.setChecked(True)
                card.locked = True
                card.setEnabled(False)
                card.setToolTip("人工开机模式为比较基线，始终参与计算")
            self.mode_checks[mode] = card
            # 单行七列排列，样式与方案展示页“选择月份区”月份卡片一致
            checks.addWidget(card, 0, index)
        for column in range(len(MODES)):
            checks.setColumnStretch(column, 1)
        body.addLayout(checks)

        bar = QHBoxLayout()
        bar.setSpacing(16)
        self.run_all_button = QPushButton("同时计算已勾选对象")
        self.run_all_button.setToolTip("仅计算已勾选的控制模式（人工开机模式强制参与）")
        self.run_all_button.clicked.connect(self.run_all)
        self.stop_run_button = QPushButton("停止计算")
        self.stop_run_button.setEnabled(False)
        self.stop_run_button.clicked.connect(self._cancel_run)
        bar.addStretch(1)
        bar.addWidget(self.run_all_button)
        bar.addWidget(self.stop_run_button)
        bar.addStretch(1)
        body.addStretch(1)
        body.addLayout(bar)
        # 运行进度色条与计时栏由主窗口注入，固定在“同时计算已勾选对象/停止计算”下方
        self.run_status_bar = QHBoxLayout()
        self.run_status_bar.setSpacing(12)
        self.run_status_bar.addStretch(1)
        body.addLayout(self.run_status_bar)
        return box

    def attach_run_widgets(self, clock_label, progress, cancel_button):
        """把主窗口的运行计时、进度色条与取消按钮嵌入“控制模式选择区”底部。"""
        self.run_status_bar.addWidget(clock_label)
        self.run_status_bar.addWidget(progress)
        self.run_status_bar.addWidget(cancel_button)
        self.run_status_bar.addStretch(1)

    def _build_setting_group(self, title, modes):
        """一个“控制模式设置区”：该组模式的参数卡片排成单行（每行 3 张）。"""
        self.setting_groups[title] = modes
        box = QGroupBox(title)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setSpacing(20)
        self.setting_grids[title] = grid
        for index, mode in enumerate(modes):
            card = _ModeCard(mode, self)
            self.cards[mode] = card
            grid.addWidget(card, 0, index, Qt.AlignTop)
        for column in range(len(modes)):
            grid.setColumnStretch(column, 1)
        scroll.setWidget(host)
        body = QVBoxLayout(box)
        body.addWidget(scroll)
        return box

    def _build_assoc_box(self):
        box = QGroupBox("设备关联清单区")
        body = QVBoxLayout(box)
        self.assoc_table = QTableWidget(0, len(ASSOC_HEADERS))
        self.assoc_table.setHorizontalHeaderLabels(list(ASSOC_HEADERS))
        self.assoc_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.assoc_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.assoc_table.verticalHeader().setVisible(False)
        self.assoc_table.horizontalHeader().setStretchLastSection(True)
        body.addWidget(self.assoc_table)
        return box

    def _build_log_box(self):
        box = QGroupBox("运行日志区")
        body = QVBoxLayout(box)
        bar = QHBoxLayout()
        refresh_btn = QPushButton("刷新")
        refresh_btn.setFixedWidth(64)
        refresh_btn.clicked.connect(self._refresh_log)
        clear_btn = QPushButton("清空")
        clear_btn.setFixedWidth(64)
        clear_btn.clicked.connect(self._clear_log)
        bar.addWidget(refresh_btn)
        bar.addWidget(clear_btn)
        bar.addStretch(1)
        body.addLayout(bar)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.setPlaceholderText("逐模式计算日志将在此显示")
        body.addWidget(self.log_view)
        return box

    def _refresh_log(self):
        # 从主窗口运行日志重新载入本面板（进入页面后主窗口可能已有日志）
        self.log_view.setPlainText(self.window.log_view.toPlainText())

    def _clear_log(self):
        self.log_view.clear()

    def _build_result_box(self):
        box = QGroupBox("结果分析区")
        body = QVBoxLayout(box)
        self._result_stack = QStackedWidget()
        body.addWidget(self._result_stack)
        return box

    def reload_results(self):
        """刷新结果分析区内嵌视图：有计算结果则展示，否则显示占位提示。"""
        while self._result_stack.count():
            widget = self._result_stack.widget(0)
            self._result_stack.removeWidget(widget)
            widget.deleteLater()
        if self.root is None or not result_service.has_results(self.root):
            self._result_stack.addWidget(
                self._placeholder("尚未找到计算结果。\n请先运行计算（人工开机模式＋所选模式）。"))
            return
        try:
            view = ResultView(self.root, embedded=True)
        except result_service.ResultError as exc:
            self._result_stack.addWidget(self._placeholder(str(exc)))
            return
        self._result_stack.addWidget(view)

    def _placeholder(self, text):
        label = QLabel(text)
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet("color:#6b7280;")
        return label

    # ---------- 数据与交互 ----------

    def _fill_assoc_table(self):
        if not self.project or not self.project.get("devices"):
            self.assoc_table.setRowCount(0)
            return
        project = self.project
        chillers = [device for device in project["devices"] if device["kind"] == "chiller"]
        self.assoc_table.setRowCount(len(chillers))
        system = project.get("system") or {}
        for row, chiller in enumerate(chillers):
            bindings = chiller.get("bindings") or {}
            values = [chiller["id"] + ("（备用）" if chiller.get("standby") else "")]
            for key, link_key in (("chwp", "chiller_chw_pump_link"),
                                  ("cwp", "chiller_cw_pump_link"),
                                  ("ct", "chiller_tower_link")):
                if system.get(link_key) == "一对一配套":
                    if key == "ct":
                        values.append("、".join(tower_ids(bindings.get(key))) or "未指定")
                    else:
                        values.append(bindings.get(key) or "未指定")
                else:
                    values.append("公共母管")
            for column, value in enumerate(values):
                self.assoc_table.setItem(row, column, QTableWidgetItem(value))
        self.assoc_table.resizeColumnsToContents()

    def selected_modes(self):
        return [mode for mode, _label in MODES
                if self.mode_checks[mode].isChecked() and mode != "M0"]

    def _sync_card_lit(self):
        # cards 尚未构建时（模式选择区初始化期间 toggled 触发），直接跳过。
        for mode, card in getattr(self, "cards", {}).items():
            card.set_lit(self.mode_checks[mode].isChecked())

    def _on_optimizer_changed(self, source):
        """M4 卡片内“寻优方法”选值即时写回工程 run.optimizer。"""
        if not self.project:
            return
        value = source.currentData()
        run = self.project.setdefault("run", {})
        if value is not None and run.get("optimizer") != value:
            run["optimizer"] = value
            self.window.mark_dirty(refresh_view=False)

    def _load_optimizer_from_project(self):
        # 仅 M4 卡片提供可选的寻优方法。
        value = (self.project or {}).get("run", {}).get("optimizer")
        if value is None:
            return
        index = self.optimizer_combo.findData(value)
        if index >= 0:
            self.optimizer_combo.setCurrentIndex(index)

    def on_project_changed(self, project):
        """工程加载/切换后刷新页面数据（卡片、关联清单、寻优方法）。"""
        self.project = project or {}
        self.root = self.window.root
        for card in getattr(self, "cards", {}).values():
            card.reload()
        self._fill_assoc_table()
        self._load_optimizer_from_project()
        self.reload_results()

    def _log(self, level, text):
        # 复用主窗口运行日志模块（时间戳＋级别格式），同时在页面面板同步显示
        stamp = datetime.now().strftime("%H:%M:%S")
        labels = {"INFO": "信息", "WARN": "警告", "ERROR": "错误", "ENGINE": "引擎"}
        self.log_view.appendPlainText(f"[{stamp}] {labels.get(level, level)} {text}")
        self.window._append_log(level, text)

    def save_mode(self, mode):
        """校验并保存某个模式的控制参数；返回是否成功。"""
        card = self.cards[mode]
        if not card.has_params:
            return False
        collected = self._collect_mode(mode)
        if collected is None:
            return False
        controls = self.project.setdefault("control", {})
        changed = controls.get(mode) != collected
        if changed:
            controls[mode] = collected
            self.window.mark_dirty()
        card.status_label.setText("已保存")
        self._log("INFO", f"{mode} 控制参数" + ("已保存" if changed else "未变化，沿用原设置"))
        return True

    def _collect_mode(self, mode):
        """收集卡片参数并校验，返回控制字段 dict；无效时弹窗并返回 None。"""
        card = self.cards[mode]
        system = self.project.get("system") or {}
        for widget in (card.delta, card.cw_delta, card.fixed):
            widget.interpretText()
        flow = card.flow.currentText()
        delta = None
        if flow == "温差控制":
            delta = card.delta.value()
            low = float(system.get("chw_delta_min_c") or 0)
            high = float(system.get("chw_delta_max_c") or 0)
            if delta <= 0 or not low <= delta <= high:
                self._warn(f"{mode} 采用温差控制时，设定温差须在 {low:g}–{high:g}℃ 之间")
                return None
        cw_delta = card.cw_delta.value()
        low = float(system.get("cw_delta_min_c") or 0)
        high = float(system.get("cw_delta_max_c") or 0)
        lower = 0.0 if mode == "M1" else low
        if cw_delta <= lower or cw_delta > high:
            if mode == "M1":
                self._warn(f"{mode} 的冷却水目标温差须大于 0 且不超过 {high:g}℃")
            else:
                self._warn(f"{mode} 的冷却水目标温差须在 {low:g}–{high:g}℃ 之间")
            return None
        inlet = card.inlet.currentText().strip()
        if not inlet:
            self._warn(f"{mode} 缺少冷却水进主机温度规则")
            return None
        supply = card.supply.currentText()
        fixed = None
        if supply == "固定出水温度":
            fixed = card.fixed.value()
            low = float(system.get("chw_supply_min_c") or 0)
            high = float(system.get("chw_supply_max_c") or 0)
            if not low <= fixed <= high:
                self._warn(f"{mode} 的固定供水温度须在 {low:g}–{high:g}℃ 之间")
                return None
        return {"chw_flow_mode": flow, "chw_delta_c": delta, "cw_delta_c": cw_delta,
                "cw_inlet_rule": inlet, "chw_supply_rule": supply, "chw_supply_fixed_c": fixed}

    def run_mode(self, mode):
        """按 M0＋该模式组合运行计算，结果写入工程 output/ 供结果分析区查看。"""
        if self._busy or self.window._busy:
            return
        if not self.project or not self.root:
            self._warn("请先保存工程后再运行控制模式计算")
            return
        self._start_run((mode,))

    def run_all(self):
        """同时计算已勾选对象：仅计算已勾选的控制模式（M0 基线强制参与），未勾选的不计算。"""
        if self._busy or self.window._busy:
            return
        if not self.project or not self.root:
            self._warn("请先保存工程后再运行控制模式计算")
            return
        modes = [mode for mode in self.selected_modes()]
        if not modes:
            self._warn("未勾选任何控制模式，无法同时计算")
            return
        self._start_run(modes)

    def _start_run(self, modes):
        """校验各模式参数（仅写入内存）→ 导出审核表 → 启动计算子进程（modes 不含 M0）。"""
        for mode in modes:
            card = self.cards[mode]
            if card.has_params and not self.save_mode(mode):
                card.status_label.setText("参数未通过校验，未开始计算")
                return
        # 不落盘 project.json（保存由“保存/另存为”触发），只提交侧栏水阻待定值。
        self.window._commit_hydraulic()
        try:
            schema.validate(self.project, self.root)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法运行计算", chinese_message(exc))
            return
        optimizer = self.optimizer_combo.currentData()
        if self.window.dirty and not result_service.prepare_unsaved_results(self.root):
            self._warn("无法保护此前已保存的计算结果，本次未开始计算。")
            return
        self._busy = True
        self.window._set_busy(True, "control")
        self._running_modes = tuple(modes)
        self._run_mode_now = "、".join(modes)
        self._set_running(True)
        self._log("INFO", f"开始计算 {'、'.join(f'{mode} {mode_label(mode)}' for mode in modes)}"
                          f"（含人工开机）；寻优方法 {optimizer}")
        # 复用主窗口右下角“已用时”时钟与滚动进度条。
        window = self.window
        window._run_clock = time.monotonic()
        window.run_clock_label.setText("已用时 0 s")
        window.run_timer.start()
        window.run_progress.setRange(0, 0)  # 不确定模式：滚动色条示意计算进行中
        worker = CalculateWorker(self.root, ("M0",) + tuple(modes), optimizer, self)
        worker.project = copy.deepcopy(self.project)
        self._worker = worker
        QApplication.instance().installEventFilter(window)
        worker.log.connect(lambda text: self._log("ENGINE", text))
        worker.stage.connect(lambda text: self._log("INFO", text))
        worker.audited.connect(self._on_audited)
        worker.decision_required.connect(self._on_decision_required)
        worker.succeeded.connect(self._on_succeeded)
        worker.failed.connect(self._on_failed)
        worker.cancelled.connect(self._on_cancelled)
        worker.finished.connect(self._on_finished)
        worker.start()

    def _set_running(self, running):
        for mode, card in self.cards.items():
            card.setEnabled(not running and self.mode_checks[mode].isChecked())
        for check in self.mode_checks.values():
            check.setEnabled(not running)
        self.optimizer_combo.setEnabled(not running)
        self.stop_run_button.setEnabled(running)
        if running:
            for mode in self._running_modes:
                if mode in self.cards:
                    self.cards[mode].status_label.setText("计算中…")

    def _cancel_run(self):
        if self._worker is not None and self._worker.cancel():
            if self._decision_box is not None:
                self._decision_box.reject()
            self.stop_run_button.setEnabled(False)
            self._log("WARN", "用户请求取消计算")

    def _on_audited(self, summary):
        counts = "、".join(f"{key}{value}台" for key, value in
                           (summary.get("equipment_counts") or {}).items())
        review = "是" if summary.get("review_required") else "否"
        self._log("INFO", f"审核完成：{counts or '—'}；C 级需复核 {review}")

    def _on_decision_required(self, reasons):
        worker = self._worker
        if worker is not None and worker.cancel_requested:
            return
        details = []
        for device_id, item in reasons.items():
            details.append(f"{device_id}（{item.get('source_file') or '—'}）")
            details.extend(f"  - {chinese_message(reason)}" for reason in item.get("reasons") or [])
        box = QMessageBox(self)
        box.setWindowTitle("C 级模型复核")
        box.setIcon(QMessageBox.Warning)
        box.setText("C 级模型分段后仍未通过 5% 检查或缺少独立验证，是否继续计算？")
        box.setDetailedText("\n".join(details) or "—")
        continue_button = box.addButton("继续计算", QMessageBox.AcceptRole)
        stop = box.addButton("退出", QMessageBox.RejectRole)
        box.setEscapeButton(stop)
        self._decision_box = box
        box.exec()
        self._decision_box = None
        if worker is not None and worker.cancel_requested:
            return
        accepted = box.clickedButton() is continue_button
        if worker is not None:
            worker.decide(accepted)
        self._log("WARN", "C 级门禁：用户选择继续计算" if accepted else "C 级门禁：用户拒绝，计算中止")

    def _on_succeeded(self, report):
        self._results_changed = True
        modes = self._running_modes or (self._run_mode_now,)
        for record in report.get("comparison") or []:
            if record.get("mode") not in modes:
                continue
            total = record.get("total_energy_kwh")
            scop = record.get("scop")
            self._log("INFO", f"{record.get('mode')} {mode_label(record.get('mode'))} 计算完成：总电耗 "
                      f"{'—' if total is None else f'{float(total):.2f}'} kWh，"
                      f"SCOP {'—' if scop is None else f'{float(scop):.2f}'}，"
                      f"有效 {record.get('valid_intervals', 0)} / "
                      f"排除 {record.get('excluded_intervals', 0)}")
        for mode in modes:
            if mode in self.cards:
                self.cards[mode].status_label.setText("计算完成，可在结果分析区查看")
        # 工程未保存时计算：结果与工程文件不一致，标记为待保存，退出后恢复旧结果。
        if self.window.dirty:
            result_service.mark_results_pending(self.window.root)
        else:
            result_service.clear_results_pending(self.window.root)
            result_service.drop_saved_results(self.window.root)

    def _on_cancelled(self):
        result_service.restore_saved_results(self.window.root)
        for mode in self._running_modes:
            self.cards[mode].status_label.setText("计算已取消")
        self._log("WARN", "计算已取消，本次未写结果")

    def _on_failed(self, message):
        result_service.restore_saved_results(self.window.root)
        self._log("ERROR", message)
        QMessageBox.critical(self, "计算失败", chinese_message(message))

    def _on_finished(self):
        if self._worker is not None:
            self._worker.deleteLater()
        self._worker = None
        self._run_mode_now = None
        self._running_modes = ()
        self._busy = False
        self._set_running(False)
        # 停止并定格主窗口右下角“已用时”时钟，恢复滚动进度条为静止状态。
        window = self.window
        QApplication.instance().removeEventFilter(window)
        window._set_busy(False)
        window.run_timer.stop()
        window._tick_run_clock()
        window.run_progress.setRange(0, 1)
        window.run_progress.setValue(0)
        if self._results_changed:
            self._results_changed = False
            self.reload_results()

    # ---------- 其它 ----------

    def _warn(self, message):
        QMessageBox.warning(self, "参数无效", message)

    def closeEvent(self, event):
        # 页面处于全尺寸布局中，关闭即视为回到主界面；计算进行中禁止切换。
        if self._busy:
            QMessageBox.information(self, "计算进行中", "当前模式计算仍在进行，请等待完成或先取消。")
            event.ignore()
            return
        self.window.show_home_page()
        event.accept()


# 兼容别名：旧版本类名（对话框形式）仍可实例化。
ControlModeDialog = ControlModePage
