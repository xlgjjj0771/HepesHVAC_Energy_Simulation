"""主窗口：工程管理、设备组态、拓扑关联、预检与运行计算。"""

import copy
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDockWidget,
                               QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
                               QInputDialog, QLabel, QMainWindow, QMenu, QMenuBar, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
                               QSpacerItem, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from app.ui.localization import chinese_message
from app.domain import categories, schema
from app.domain.modes import mode_label
from app.runtime import base_dir
from app.services import (device_export, load_service,
                          performance_service, project_store, result_service, run_history, template_service,
                          user_service)
from app.ui.canvas import ALIGN_COMMANDS, DeviceCanvas
from app.ui.device_dialog import LINK_KEYS, DeviceDialog
from app.ui.device_tree import DeviceTree
from app.ui.history_dialog import STATUS_LABELS
from app.ui.load_dialog import LoadGeneratorDialog, LoadResultDialog, TerminalActionsDialog
from app.ui.load_preview import LoadPreviewPanel
from app.ui.login_dialog import UserAdminDialog
from app.ui.project_dialog import ProjectListDialog, remember_recent, select_save_as_target
from app.ui.result_dialog import ResultDialog
from app.ui.run_dialog import (AlphaSettingsDialog, RunSettingsDialog, SettingsAuthDialog,
                               TowerCoefficientDialog, WetBulbChwCorrectionDialog)
from app.ui.system_dialog import (SystemDialog, auto_system_values, build_system_form,
                                  design_peak_is_manual)
from app.ui.widgets import NumberBox, ReadOnlyValue, highlight_input
from app.ui.task_dialog import TaskFailed, export_file_task, run_file_task
from app.ui.workers import AuditWorker, CalculateWorker

BASE = base_dir()
PROJECTS_DIR = BASE / "projects"
RECENT_PROJECTS_FILE = BASE / "recent_projects.json"

# 工具箱：独立工具模块，位于本项目根目录（源码运行）。
TOOL_WORKSPACE = BASE


def _psychro_script():
    """湿空气焓湿计算模块入口：打包后在 tools/psychrometric，源码运行按通配符定位。"""
    if getattr(sys, "frozen", False):
        return TOOL_WORKSPACE / "tools" / "psychrometric" / "psychro_gui.py"
    for folder in sorted(TOOL_WORKSPACE.glob("Psychrometric_Calculation*_1.0")):
        script = folder / "psychro_gui.py"
        if script.exists():
            return script
    return TOOL_WORKSPACE / "Psychrometric_Calculation_1.0" / "psychro_gui.py"


def _hydraulic_script():
    """风管、水管水力计算模块入口：打包后在 tools/hydraulic。"""
    if getattr(sys, "frozen", False):
        return TOOL_WORKSPACE / "tools" / "hydraulic" / "main.py"
    return TOOL_WORKSPACE / "Hydraulic_Calculation_1.0" / "main.py"


def _icon_path(name):
    """图标定位：源码运行取 app/ui/resources，冻结后取可执行文件同级 resources。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "resources" / name
    return Path(__file__).resolve().parent / "resources" / name

LINK_ROWS = (("chiller_chw_pump_link", "主机—冷冻水泵"),
             ("chiller_cw_pump_link", "主机—冷却水泵"),
             ("chiller_tower_link", "主机—冷却塔"))
LINK_MODES = ("一对一配套", "公共母管自由组合")
RESISTANCE_FIELDS = (("terminal_resistance_m", "末端水阻"),
                     ("network_resistance_m", "冷冻水管网水阻"),
                     ("plant_resistance_m", "机房水阻"))
PRESSURE_KINDS = ("最不利末端", "机房供、回水集管间")
TEMPLATE_FILES = {"chiller": template_service.CHILLER_FILE,
                  "chw_pump": template_service.PUMP_FILE,
                  "cw_pump": template_service.PUMP_FILE,
                  "tower": template_service.TOWER_FILE}
ALIGN_COMMAND_IDS = frozenset(name for name, _label in ALIGN_COMMANDS)
LOG_LEVELS = {"INFO": "信息", "WARN": "警告", "ERROR": "错误", "ENGINE": "引擎"}


class _ClickOnlyMenuBar(QMenuBar):
    """菜单栏：仅鼠标左键点击标题才打开下拉菜单（禁用光标悬停自动切换/打开菜单）。"""

    def mouseMoveEvent(self, event):
        # 不调用基类：基类会在菜单已经激活时随鼠标移动切换并打开其它菜单。
        event.accept()


class _NoWheelComboBox(QComboBox):
    """下拉框：忽略鼠标滚轮，只能通过下拉列表选择（避免悬停滚动误改选项）。"""

    def wheelEvent(self, event):
        event.ignore()


def _unit_row(widget, unit):
    """编辑框单独占该行一半宽度：左半放控件，右半放单位。"""
    row = QWidget()
    layout = QGridLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setColumnStretch(0, 1)
    layout.setColumnStretch(1, 1)
    # 忽略控件的推荐宽度，才能让编辑框真正压到该行的一半
    widget.setSizePolicy(QSizePolicy.Ignored, widget.sizePolicy().verticalPolicy())
    layout.addWidget(widget, 0, 0)
    label = QLabel(unit)
    label.setStyleSheet("color:#6b7280;")
    label.setMinimumWidth(30)
    layout.addWidget(label, 0, 1, Qt.AlignLeft | Qt.AlignVCenter)
    return row


class MainWindow(QMainWindow):
    def __init__(self, project_dir=None, username=None):
        super().__init__()
        self._apply_identity(username)
        self.project = None
        self.root = None
        self.dirty = False
        self._project_revision = 0
        self._control_page_state = None
        self._solution_page_state = None
        self.worker = None
        self.last_audit = None
        self._hydraulic_pending = False
        self._preview_key = None
        self._busy = False
        self._busy_kind = None
        # 确认键状态：True 表示参数已变动、可再次确认；预检在工程变动后需重做。
        self._link_pending = False
        self._audit_pending = True
        self._run_modes = ()
        self._run_optimizer = schema.DEFAULT_OPTIMIZER
        self._run_started = None
        self._run_clock = None
        self._decision_accepted = None
        self._last_stage = None
        self._decision_box = None
        self._refresh_title()
        self.resize(1400, 860)
        self._build_actions()
        self._build_ui()
        self.run_timer = QTimer(self)
        self.run_timer.setInterval(1000)
        self.run_timer.timeout.connect(self._tick_run_clock)
        self.refresh()
        if project_dir:
            self.open_project(Path(project_dir))

    # ---------- 用户 ----------
    def _apply_identity(self, username):
        """记录当前用户及其工程目录、最近打开记录文件。"""
        self.username = username
        self.user_root = (PROJECTS_DIR / username) if username else PROJECTS_DIR
        self.recent_file = (self.user_root / "recent_projects.json"
                            if username else RECENT_PROJECTS_FILE)
        if username:
            self.user_root.mkdir(parents=True, exist_ok=True)

    def _base_title(self):
        title = "HepesHVAC 空调冷源能耗仿真"
        return f"{title} — {self.username}" if self.username else title

    def _refresh_title(self):
        self.setWindowTitle(self._base_title())

    def _sync_admin_menu(self):
        visible = user_service.is_admin(self.username)
        self.users_action.setVisible(visible)
        self.users_separator.setVisible(visible)

    def set_user(self, username):
        """登录成功后切换当前用户（主界面先显示，登录窗口随后弹出）。"""
        self._apply_identity(username)
        self._refresh_title()
        self._sync_admin_menu()
        self.refresh()

    # ---------- 界面 ----------
    def _build_actions(self):
        # 仅点击标题才打开下拉菜单（取消光标悬停跟随打开）。
        menu_bar = _ClickOnlyMenuBar(self)
        # 主菜单与各级子菜单统一使用 11 号字。
        menu_font = menu_bar.font()
        menu_font.setPointSizeF(11)
        menu_bar.setFont(menu_font)
        self.setMenuBar(menu_bar)
        # 菜单栏最前方的程序图标（仅作标识，不响应点击）。
        self.logo_action = QAction(QIcon(str(_icon_path("Lion_Plant_Optimizer.ico"))), "", self)
        self.logo_action.setToolTip("HepesHVAC 空调冷源能耗仿真")
        menu_bar.addAction(self.logo_action)
        self.new_action = QAction("新建工程", self, shortcut=QKeySequence.New, triggered=self.new_project)
        self.open_action = QAction("打开工程", self, shortcut=QKeySequence.Open, triggered=self.open_dialog)
        self.manage_projects_action = QAction("工程管理", self, triggered=self.manage_projects)
        self.save_action = QAction("保存", self, shortcut=QKeySequence.Save, triggered=self.save)
        self.save_as_action = QAction("另存为…", self, shortcut=QKeySequence.SaveAs, triggered=self.save_as)
        self.system_action = QAction("系统参数", self, triggered=self.edit_system)
        self.audit_action = QAction("预检与审核", self, shortcut="F5", triggered=self.run_audit)
        self.run_settings_action = QAction("运行设置…", self, triggered=self.edit_run_settings)
        self.run_params_action = QAction("运行参数设置…", self, triggered=self.edit_run_settings)
        self.alpha_action = QAction("负荷-流量指数设置…", self, triggered=self.edit_flow_alpha)
        self.wet_bulb_chw_action = QAction("湿球-冷冻水修正…", self,
                                            triggered=self.edit_wet_bulb_chw_correction)
        self.tower_coefficient_action = QAction("冷却塔性能系数设置…", self,
                                                triggered=self.edit_tower_coefficients)
        self.run_action = QAction("运行计算", self, shortcut="F6", triggered=self.run_calculation)
        self.result_action = QAction("结果分析…", self, shortcut="F7", triggered=self.open_results)
        self.control_mode_action = QAction("控制模式", self, triggered=self.open_control_mode)
        self.solution_show_action = QAction("展示", self, triggered=self.open_solution_show)
        self.psychro_action = QAction("湿空气焓湿计算…", self, triggered=self.open_psychro_tool)
        self.hydraulic_action = QAction("风管、水管水力计算…", self, triggered=self.open_hydraulic_tool)
        self.manual_action = QAction("简要操作手册", self, triggered=self.open_manual)
        self.about_action = QAction("关于...", self, triggered=self.open_about)
        self.exit_action = QAction("退出", self, triggered=self.close)
        self.users_action = QAction("用户管理…", self, triggered=self.manage_users)

        # 工具栏图标与中文悬停提示。
        for action, name in ((self.new_action, "新建工程.svg"),
                             (self.open_action, "打开工程.svg"),
                             (self.save_action, "保存.svg"),
                             (self.save_as_action, "另存为.svg"),
                             (self.system_action, "系统参数.svg"),
                             (self.audit_action, "预检与审核.svg"),
                             (self.run_settings_action, "运行设置.svg"),
                             (self.result_action, "结果分析.svg")):
            icon = QIcon(str(_icon_path(name)))
            if not icon.isNull():
                action.setIcon(icon)
            action.setToolTip(action.text().rstrip("…"))

        self.file_menu = self.menuBar().addMenu("文件")
        for action in (self.new_action, self.open_action, self.manage_projects_action,
                       self.save_action, self.save_as_action):
            self.file_menu.addAction(action)
        self.users_separator = self.file_menu.addSeparator()
        self.file_menu.addAction(self.users_action)
        self.file_menu.addSeparator()
        self.file_menu.addAction(self.exit_action)
        self._sync_admin_menu()
        self.project_menu = self.menuBar().addMenu("冷热源系统")
        self.project_menu.addAction(self.system_action)
        self.project_menu.addAction(self.audit_action)
        self.control_menu = self.menuBar().addMenu("控制模式")
        self.run_settings_menu = self.control_menu.addMenu("运行设置")
        self.run_settings_menu.addAction(self.run_params_action)
        self.run_settings_menu.addAction(self.alpha_action)
        self.run_settings_menu.addAction(self.wet_bulb_chw_action)
        self.run_settings_menu.addAction(self.tower_coefficient_action)
        self.control_menu.addAction(self.run_action)
        self.control_menu.addAction(self.result_action)
        self.menuBar().addAction(self.solution_show_action)
        toolbox_menu = self.menuBar().addMenu("工具")
        toolbox_menu.addAction(self.psychro_action)
        toolbox_menu.addAction(self.hydraulic_action)
        toolbox_menu.addAction(self.manual_action)
        toolbox_menu.addAction(self.about_action)
        # 子菜单沿用主菜单字号。
        for menu in self.menuBar().findChildren(QMenu):
            menu.setFont(menu_font)

        toolbar = self.addToolBar("常用")
        toolbar.setMovable(False)
        icon_size = toolbar.iconSize()
        toolbar.setIconSize(QSize(max(1, round(icon_size.width() * 0.8)),
                                  max(1, round(icon_size.height() * 0.8))))
        for action in (self.new_action, self.open_action, self.save_action, self.save_as_action,
                       self.system_action, self.audit_action, self.run_settings_action,
                       self.result_action):
            toolbar.addAction(action)

        # 点击“冷热源系统”/“控制模式”菜单标题（不选子项）即切换页面。
        self.project_menu.aboutToShow.connect(self.show_home_page)
        self.control_menu.aboutToShow.connect(self.open_control_mode)
        # 主界面动作在任意页面执行前先切回主界面；
        # 运行设置/运行计算/结果分析已归入“控制模式”菜单，不再强制切页。
        for action in (self.system_action, self.audit_action):
            action.triggered.connect(self.show_home_page)

    def show_home_page(self):
        """切回主界面（工程配置页）。"""
        home = self.pages.widget(0)
        if self.pages.currentWidget() is not home:
            self.pages.setCurrentWidget(home)

    def _build_ui(self):
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        self.tree = DeviceTree()
        self.tree.add_requested.connect(self.add_device)
        splitter.addWidget(self._build_left_panel())

        center = QWidget()
        center_layout = QVBoxLayout(center)
        self.canvas = DeviceCanvas(self.edit_device, self.delete_device, self.add_device_at,
                                   self.canvas_command, audit_action=self.audit_action)
        tools = QHBoxLayout()
        tools.setContentsMargins(4, 0, 4, 0)
        hint = QLabel("双击左侧设备加入工程；双击卡片修改参数；拖动卡片调整布局；连线为拓扑示意")
        hint.setStyleSheet("color:#6b7280;padding:4px;")
        tools.addWidget(hint)
        tools.addStretch(1)
        for text, slot in (("放大", self.canvas.zoom_in), ("缩小", self.canvas.zoom_out),
                           ("一键整理", self.canvas.auto_layout),
                           ("自动连线", self.canvas.auto_connect),
                           ("清除连线", self.canvas.clear_links)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            tools.addWidget(button)
        center_layout.addLayout(tools)
        center_layout.addWidget(self.canvas, 1)
        splitter.addWidget(center)
        splitter.addWidget(self._build_side_panel())
        # 左栏（设备树 + 系统水阻）宽度约为原 300 的 2/3，腾出的空间给中间画布。
        splitter.setSizes([200, 860, 340])
        outer_layout.addWidget(splitter, 1)

        # 主界面底部为负荷与干湿球温度预览，横贯全屏。
        self.load_preview = LoadPreviewPanel()
        outer_layout.addWidget(self.load_preview)

        # 主窗口 + 页面切换：主界面（工程配置）、控制模式与方案展示共用同一主窗口与菜单栏。
        from app.ui.control_mode_dialog import ControlModePage
        from app.ui.solution_show_dialog import SolutionShowPage

        self.control_page = ControlModePage(self)
        self.solution_page = SolutionShowPage(self)
        self.pages = QStackedWidget()
        self.pages.addWidget(outer)
        self.pages.addWidget(self.control_page)
        self.pages.addWidget(self.solution_page)
        self.setCentralWidget(self.pages)
        self._build_log_dock()

        self.status_label = QLabel("未打开工程")
        self.statusBar().addWidget(self.status_label)

        # 运行状态（进度/计时/取消）收拢到状态栏。
        self.run_progress = QProgressBar()
        self.run_progress.setTextVisible(False)
        self.run_progress.setFixedSize(360, 16)
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self.run_clock_label = QLabel("已用时 0 s")
        self.run_clock_label.setStyleSheet("color:#6b7280;")
        self.run_cancel_button = QPushButton("取消")
        self.run_cancel_button.setEnabled(False)
        self.run_cancel_button.clicked.connect(self.cancel_run)
        # 运行进度色条、计时与取消按钮统一嵌入“控制模式选择区”底部，状态栏不再放置运行控件
        self.control_page.attach_run_widgets(self.run_clock_label, self.run_progress,
                                             self.run_cancel_button)

    def _build_log_dock(self):
        """运行日志：时间戳 + 级别 + 文本，可清空与复制。"""
        self.log_dock = QDockWidget("运行日志", self)
        self.log_dock.setObjectName("runLogDock")
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 4, 6, 4)
        tools = QHBoxLayout()
        clear_button = QPushButton("清空")
        clear_button.clicked.connect(self._clear_log)
        copy_button = QPushButton("复制全部")
        copy_button.clicked.connect(self._copy_log)
        tools.addWidget(clear_button)
        tools.addWidget(copy_button)
        tools.addStretch(1)
        layout.addLayout(tools)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.setPlaceholderText("运行日志将在此显示")
        layout.addWidget(self.log_view)
        self.log_dock.setWidget(panel)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.log_dock)
        self.log_dock.resize(900, 180)
        self.log_dock.hide()

    def _append_log(self, level, text):
        stamp = datetime.now().strftime("%H:%M:%S")
        label = LOG_LEVELS.get(level, level)
        self.log_view.appendPlainText(f"[{stamp}] {label} {text}")

    def _clear_log(self):
        self.log_view.clear()

    def _copy_log(self):
        QApplication.clipboard().setText(self.log_view.toPlainText())

    def _build_left_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tree, 1)
        self.resistance_box = QGroupBox("系统水阻")
        form = QFormLayout(self.resistance_box)
        self.resistance_inputs = {}
        for key, label in RESISTANCE_FIELDS:
            spin = NumberBox()
            spin.setRange(0.0, 1e5)
            spin.setDecimals(3)
            # 左栏变窄后保证 3 位小数完整可见
            spin.setMinimumWidth(70)
            spin.valueChanged.connect(self._resistance_changed)
            spin.lineEdit().textEdited.connect(
                lambda _text, editor=spin: self._mark_hydraulic_input(editor))
            self.resistance_inputs[key] = spin
            form.addRow(label, _unit_row(spin, "m"))
        self.resistance_total = ReadOnlyValue()
        self.resistance_total.setRange(0.0, 1e5)
        self.resistance_total.setDecimals(3)
        self.resistance_total.setMinimumWidth(70)
        form.addRow("系统水阻", _unit_row(self.resistance_total, "m"))
        layout.addWidget(self.resistance_box)

        layout.addSpacing(10)
        self.pressure_panel = QWidget()
        pressure_form = QFormLayout(self.pressure_panel)
        pressure_form.setContentsMargins(8, 0, 8, 0)
        self.setpoint_kind = QComboBox()
        self.setpoint_kind.addItems(PRESSURE_KINDS)
        self.setpoint_kind.currentTextChanged.connect(self._setpoint_kind_changed)
        pressure_form.addRow("压差设置点", self.setpoint_kind)
        self.setpoint_value = NumberBox()
        highlight_input(self.setpoint_value)
        self.setpoint_value.setRange(0.0, 1e5)
        self.setpoint_value.setDecimals(3)
        self.setpoint_value.setMinimumWidth(70)
        self.setpoint_value.valueChanged.connect(self._setpoint_value_changed)
        self.setpoint_value.lineEdit().textEdited.connect(
            lambda _text: self._mark_hydraulic_input(self.setpoint_value))
        pressure_form.addRow("设定压差", _unit_row(self.setpoint_value, "m"))
        layout.addWidget(self.pressure_panel)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.hydraulic_save = QPushButton("确定")
        self.hydraulic_cancel = QPushButton("取消")
        self.hydraulic_save.clicked.connect(self._save_hydraulic)
        self.hydraulic_cancel.clicked.connect(self._cancel_hydraulic)
        buttons.addWidget(self.hydraulic_save)
        buttons.addWidget(self.hydraulic_cancel)
        layout.addLayout(buttons)
        # 这组控件（水阻/压差/确定取消）在左栏是底部锚定的：只有把固定留白放到按钮行
        # 之后，才能把整组向上顶起；放在伸缩树下方会被树的伸缩吸收而无效。
        # 50 px 留白使“系统水阻”栏顶端整体上移 50 px。
        layout.addItem(QSpacerItem(0, 50, QSizePolicy.Minimum, QSizePolicy.Fixed))
        panel.setMinimumWidth(190)
        self.left_layout = layout
        return panel

    def _build_side_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)

        # 系统参数栏：完全展开为编辑框（不弹窗），底部“确定/取消”提交或回读。
        self.system_box = QGroupBox("系统参数")
        system_layout = QVBoxLayout(self.system_box)
        self.system_form_host = QWidget()
        self.system_form_layout = QVBoxLayout(self.system_form_host)
        self.system_form_layout.setContentsMargins(0, 0, 0, 0)
        system_layout.addWidget(self.system_form_host)
        layout.addWidget(self.system_box)
        self.system_widgets = {}
        self.link_combos = {}

        # 预检与审核栏：置于侧栏最底部。
        audit_box = QGroupBox("预检与审核")
        audit_layout = QVBoxLayout(audit_box)
        self.audit_button = QPushButton("预检与审核")
        self.audit_button.clicked.connect(self.run_audit)
        self.audit_label = QLabel("尚未预检")
        self.audit_label.setWordWrap(True)
        self.audit_label.setStyleSheet("color:#6b7280;")
        audit_layout.addWidget(self.audit_button)
        audit_layout.addWidget(self.audit_label)
        layout.addWidget(audit_box)
        self.audit_box = audit_box

        # “运行”框与“关联清单”已转移至“控制模式”界面，主界面侧栏不再展示。
        self._rebuild_system_form()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        scroll.setMinimumWidth(320)
        return scroll

    def _build_link_box(self):
        """连接方式栏：与系统参数表单一起重建，置于“设计”栏之下。"""
        box = QGroupBox("连接方式")
        link_layout = QVBoxLayout(box)
        self.link_combos = {}
        for key, label in LINK_ROWS:
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            combo = _NoWheelComboBox()
            for mode in LINK_MODES:
                label = "独立配套" if key == "chiller_tower_link" and mode == "一对一配套" else mode
                combo.addItem(label, mode)
            self.link_combos[key] = combo
            row.addWidget(combo, 1)
            link_layout.addLayout(row)
        link_buttons = QHBoxLayout()
        link_buttons.addStretch(1)
        self.link_save = QPushButton("确定")
        self.link_cancel = QPushButton("取消")
        self.link_save.clicked.connect(self._save_links)
        self.link_cancel.clicked.connect(self._cancel_links)
        link_buttons.addWidget(self.link_save)
        link_buttons.addWidget(self.link_cancel)
        link_layout.addLayout(link_buttons)
        return box

    def _rebuild_system_form(self):
        """工程加载/切换时（重建）内嵌系统参数表单；无工程时只保留连接方式栏。"""
        while self.system_form_layout.count():
            item = self.system_form_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.system_widgets = {}
        self.link_combos = {}
        self._link_pending = False
        if self.project is None:
            host = QWidget(self.system_form_host)
            layout = QVBoxLayout(host)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self._build_link_box())
            self.system_form_layout.addWidget(host)
            self._sync_confirm_states()
            return
        container, self.system_widgets, _ = build_system_form(
            self.project, self.root, self.system_form_host, middle=self._build_link_box(),
            group_confirm=self._on_system_group_change)
        self.system_form_layout.addWidget(container)
        for key, _label in LINK_ROWS:
            combo = self.link_combos[key]
            combo.setCurrentIndex(combo.findData(self.project["system"][key]))
            self.link_combos[key].activated.connect(self._mark_link_pending)
        self._sync_confirm_states()

    def _refresh_system_auto_values(self):
        """就地刷新系统参数栏的自动派生值。

        新增/修改设备、导入或生成负荷、调整水阻后，回写只读自动值与
        自动来源的峰值负荷；不重建表单，避免覆盖用户正在编辑的普通参数。
        """
        if not self.project or not self.system_widgets:
            return
        values = auto_system_values(self.project, self.root)
        for key, value in values.items():
            widget = self.system_widgets.get(key)
            if isinstance(widget, ReadOnlyValue):
                widget.setValue(float(value or 0))
        from app.ui.system_dialog import valley_placeholder
        valley = self.system_widgets.get("design_valley_load_kw")
        if valley is not None:
            valley.setPlaceholderText(valley_placeholder(values.get("design_valley_load_kw")))
        # 峰值负荷：自动来源时随负荷表峰值刷新；手工填写后以工程值为准。
        peak = float(values.get("design_peak_load_kw") or 0)
        widget = self.system_widgets.get("design_peak_load_kw")
        if isinstance(widget, NumberBox):
            if peak > 0 and not design_peak_is_manual(self.project):
                self.project["system"]["design_peak_load_kw"] = peak
                value = peak
            else:
                value = float(self.project["system"].get("design_peak_load_kw") or 0)
            if not widget.hasFocus():
                widget.blockSignals(True)
                widget.setValue(value)
                widget.blockSignals(False)

    def _save_links(self):
        if not self.project:
            return
        for key, combo in self.link_combos.items():
            self.project["system"][key] = combo.currentData()
        self._link_pending = False
        self.mark_dirty()
        self.control_page.on_project_changed(self.project)
        self._control_page_state = self._page_refresh_state()
        if self._persist_confirmed():
            self.status_label.setText("连接方式已写入工程")

    def _cancel_links(self):
        if not self.project:
            return
        for key, combo in self.link_combos.items():
            combo.blockSignals(True)
            combo.setCurrentIndex(combo.findData(self.project["system"][key]))
            combo.blockSignals(False)
        self._link_pending = False
        self._sync_confirm_states()
        self.status_label.setText("已放弃本次连接方式修改")

    # ---------- 工程状态 ----------
    def set_project(self, project, root):
        self.project = project
        self.root = Path(root) if root else None
        # 上次计算基于未保存的工程状态：重开工程时恢复已保存结果。
        result_service.restore_saved_results(self.root)
        result_service.clear_results_pending(self.root)
        self.dirty = False
        self._project_revision += 1
        self.last_audit = None
        self._hydraulic_pending = False
        self._audit_pending = True
        self.run_clock_label.setText("已用时 0 s")
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self._rebuild_system_form()
        self.control_page.on_project_changed(project)
        self.solution_page.on_project_changed(project)
        state = self._page_refresh_state()
        self._control_page_state = state
        self._solution_page_state = state
        peak_before_refresh = float(project["system"].get("design_peak_load_kw") or 0)
        self.refresh()
        if (self.root is not None and not design_peak_is_manual(project)
                and float(project["system"].get("design_peak_load_kw") or 0) != peak_before_refresh):
            self.mark_dirty()
            self._persist_confirmed()
        if self.root is not None:
            remember_recent(self.recent_file, self.root)

    def refresh(self):
        has_project = self.project is not None
        enabled = has_project and not self._busy
        for action in (self.new_action, self.open_action):
            action.setEnabled(not self._busy)
        for action in (self.save_action, self.save_as_action, self.system_action,
                       self.audit_action, self.run_settings_action, self.run_action):
            action.setEnabled(enabled)
        # 展示只读，计算进行中也允许打开查看。
        for action in (self.control_mode_action, self.solution_show_action):
            action.setEnabled(has_project)
        self.control_page._result_stack.setEnabled(not self._busy)
        has_results = bool(self.root and result_service.has_results(self.root))
        self.result_action.setEnabled(has_project and has_results)
        self.system_box.setEnabled(enabled)
        self.run_cancel_button.setEnabled(self._busy and self._busy_kind == "calculate")
        self.resistance_box.setEnabled(enabled)
        self.pressure_panel.setEnabled(enabled)
        self.hydraulic_cancel.setEnabled(enabled)
        self._sync_confirm_states()
        self.tree.setEnabled(enabled)
        self.canvas.setEnabled(enabled)
        self._sync_hydraulic_widgets(force=False)
        self._refresh_load_preview()
        self._refresh_system_auto_values()
        if not has_project:
            self.audit_label.setText("尚未预检")
            self._refresh_title()
            self.canvas.reload({"devices": [], "ui": {"canvas": {}}})
            return
        project = self.project
        name = project["project"]["name"]
        suffix = " *" if self.dirty else ""
        self.setWindowTitle(f"{name}{suffix} - {self._base_title()}")
        self.canvas.reload(project)

    def mark_dirty(self, refresh_view=True):
        """标记工程待保存；页面自身已更新时可跳过整页刷新。"""
        self.dirty = True
        self._project_revision += 1
        # 工程任一参数变动后，之前的预检结论失效，需重新预检。
        self._audit_pending = True
        if refresh_view:
            self.refresh()
        elif self.project:
            self.setWindowTitle(f"{self.project['project']['name']} * - {self._base_title()}")

    def _page_refresh_state(self):
        """页面重刷新键：工程修改或计算结果更新时变化。"""
        result_state = None
        if self.root is not None:
            path = result_service.comparison_path(self.root)
            try:
                stat = path.stat()
                result_state = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                pass
        return id(self.project), self._project_revision, self.root, result_state

    def _sync_confirm_states(self):
        """确认键：参数有变动才可按下；已确认后置灰禁用，直到参数再次变化。"""
        enabled = self.project is not None and not self._busy
        self.link_save.setEnabled(enabled and self._link_pending)
        self.hydraulic_save.setEnabled(enabled and self._hydraulic_pending)
        self.audit_button.setEnabled(enabled and self._audit_pending)

    def _on_system_group_change(self, _title, committed):
        """设计/冷冻水/冷却水栏的“确定/取消”完成后，同步并落盘工程。"""
        if committed:
            self.mark_dirty()
            return self._persist_confirmed()
        return True

    def _persist_confirmed(self):
        """参数栏“确定”后立即写入工程 JSON，避免后续运行读到旧文件。"""
        if self.project is not None and self.root is not None:
            return self.save()
        return False

    def _mark_link_pending(self, *_args):
        if not self._link_pending:
            self._link_pending = True
            self._sync_confirm_states()

    def _sync_hydraulic_widgets(self, force=True):
        if self.project and self._hydraulic_pending and not force:
            return
        system = self.project["system"] if self.project else {}
        for key, spin in self.resistance_inputs.items():
            spin.blockSignals(True)
            spin.setValue(float(system.get(key) or 0))
            spin.blockSignals(False)
        if self.project:
            schema.sync_hydraulic(system)
        total = schema.water_resistance_total(system)
        for widget, value in ((self.resistance_total, total),
                              (self.setpoint_value, float(system.get("pressure_setpoint_m") or 0))):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        self.setpoint_kind.blockSignals(True)
        self.setpoint_kind.setCurrentText(system.get("pressure_setpoint_kind") or PRESSURE_KINDS[0])
        self.setpoint_kind.blockSignals(False)

    def _draft_hydraulic(self):
        draft = {key: spin.value() for key, spin in self.resistance_inputs.items()}
        draft["pressure_setpoint_kind"] = self.setpoint_kind.currentText()
        return draft

    def _refresh_hydraulic_draft(self, recompute_setpoint=False):
        draft = self._draft_hydraulic()
        if recompute_setpoint:
            self.setpoint_value.blockSignals(True)
            self.setpoint_value.setValue(schema.default_pressure_setpoint(draft))
            self.setpoint_value.blockSignals(False)
        self.resistance_total.blockSignals(True)
        self.resistance_total.setValue(schema.water_resistance_total(draft))
        self.resistance_total.blockSignals(False)

    def _mark_hydraulic_input(self, editor):
        if self.project and editor.pending_value() != editor.value():
            self._hydraulic_pending = True
            self._sync_confirm_states()

    def _resistance_changed(self, _value=None):
        if not self.project:
            return
        self._hydraulic_pending = True
        self._refresh_hydraulic_draft(recompute_setpoint=True)
        self.mark_dirty()

    def _setpoint_kind_changed(self, _text):
        if not self.project:
            return
        self._hydraulic_pending = True
        self._refresh_hydraulic_draft(recompute_setpoint=True)
        self.mark_dirty()

    def _setpoint_value_changed(self, _value):
        if not self.project:
            return
        self._hydraulic_pending = True
        self.mark_dirty()

    def _save_hydraulic(self):
        if not self.project:
            return
        if self._hydraulic_pending:
            self._commit_hydraulic()
            self.mark_dirty()
        if self._persist_confirmed():
            self.status_label.setText("系统水阻与设定压差已写入工程")

    def _cancel_hydraulic(self):
        if not self.project:
            return
        self._hydraulic_pending = False
        self._sync_hydraulic_widgets()
        self._sync_confirm_states()
        self.status_label.setText("已放弃本次系统水阻修改")

    def _commit_hydraulic(self):
        """把左栏水阻面板的待保存值写入工程。"""
        if not self.project or not self._hydraulic_pending:
            return
        for spin in (*self.resistance_inputs.values(), self.setpoint_value):
            spin.interpretText()
        system = self.project["system"]
        before = dict(system)
        for key, spin in self.resistance_inputs.items():
            system[key] = spin.value()
        system["pressure_setpoint_kind"] = self.setpoint_kind.currentText()
        system["pressure_setpoint_m"] = self.setpoint_value.value()
        schema.sync_hydraulic(system)
        self._hydraulic_pending = False
        if system != before:
            self.mark_dirty(refresh_view=False)

    # ---------- 工程操作 ----------
    def _confirm_discard(self):
        if not self.dirty:
            return True
        answer = QMessageBox.question(self, "未保存的修改", "当前工程有未保存的修改，是否保存？",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if answer == QMessageBox.Save:
            return self.save()
        return answer == QMessageBox.Discard

    def new_project(self):
        if not self._confirm_discard():
            return
        name, ok = QInputDialog.getText(self, "新建工程", "工程名称")
        if not ok or not name.strip():
            return
        name = name.strip()
        if self.username:
            # 登录用户：工程直接建在该用户目录下，不再选择保存位置。
            if any(sep in name for sep in ("/", "\\")):
                QMessageBox.warning(self, "新建失败", "工程名称不能包含路径分隔符。")
                return
            target = self.user_root / name
        else:
            parent = QFileDialog.getExistingDirectory(self, "选择工程保存目录", str(PROJECTS_DIR))
            if not parent:
                return
            target = Path(parent) / name
        try:
            project = project_store.create(target, name)
        except (OSError, schema.ProjectError) as exc:
            QMessageBox.warning(self, "新建失败", chinese_message(exc))
            return
        self.set_project(project, target)
        self.status_label.setText(f"已新建工程：{target}")

    def open_dialog(self):
        self._show_project_list()

    def manage_projects(self):
        self._show_project_list(management=True)

    def _show_project_list(self, management=False):
        if not self._confirm_discard():
            return
        if self.username and not user_service.is_admin(self.username):
            # 普通用户：只列出本人工程目录与工程库下的公共示例工程。
            dialog = ProjectListDialog(self.user_root, self.recent_file, self.root, self,
                                       extra_dirs=self._shared_project_dirs(),
                                       delete_roots=[self.user_root], management=management)
        else:
            # 超级管理员：可查看全部用户的工程。
            dialog = ProjectListDialog(PROJECTS_DIR, self.recent_file, self.root, self,
                                       management=management)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if getattr(dialog, "new_requested", False):
                self.new_project()
            elif dialog.selected is not None:
                self.open_project(dialog.selected)

    def _shared_project_dirs(self):
        """工程库根目录下直接含工程文件（*project.json）的目录（作为公共工程）。"""
        try:
            return [path for path in PROJECTS_DIR.iterdir()
                    if project_store.is_project(path)]
        except OSError:
            return []

    def manage_users(self):
        UserAdminDialog(self).exec()

    def open_project(self, directory):
        directory = Path(directory)
        try:
            project = project_store.open_project(directory)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "打开失败", chinese_message(exc))
            return
        self.set_project(project, directory)
        self.status_label.setText(f"已打开工程：{directory}")

    def save(self):
        if not self.project:
            return False
        self._commit_hydraulic()
        if self.root is None:
            return self.save_as()
        try:
            project_store.save(self.project, self.root)
        except (OSError, schema.ProjectError) as exc:
            QMessageBox.warning(self, "保存失败", chinese_message(exc))
            return False
        self.dirty = False
        result_service.clear_results_pending(self.root)
        result_service.drop_saved_results(self.root)
        self.refresh()
        self.status_label.setText(f"已保存：{project_store.find_project_file(self.root)}")
        return True

    def save_as(self):
        if not self.project:
            return False
        start = self.root.parent if self.root is not None else self.user_root
        selection = select_save_as_target(self, start, self.project["project"]["name"], self.root)
        if selection is None:
            return False
        target, overwrite = selection
        if self.root is not None and target == self.root.resolve():
            return self.save()
        self._commit_hydraulic()
        project = copy.deepcopy(self.project)
        if target.name:
            project["project"]["name"] = target.name
        target = target.resolve()
        source = self.root.resolve() if self.root is not None else None
        staging_parent = (source.parent if source is not None and target.is_relative_to(source)
                          else target.parent)
        try:
            staging_parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".lion-save-", dir=staging_parent) as temporary:
                staged = Path(temporary) / "project"
                if run_file_task(self, "另存为工程", "save_project_as", temporary,
                                 project=project, source=str(source) if source else None,
                                 target=str(staged)) is None:
                    return False
                project_store.publish_saved_project(staged, target, overwrite)
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "另存失败", chinese_message(exc))
            return False
        # 新副本成功落盘后，原工程回到最近一次保存时的结果；取消/失败不碰原工程。
        if source is not None:
            try:
                result_service.restore_saved_results(source)
            except OSError as exc:
                QMessageBox.warning(self, "原工程结果恢复失败",
                                    f"新工程已保存，原工程结果将在下次打开时尝试恢复：{chinese_message(exc)}")
        self.project["project"]["name"] = project["project"]["name"]
        self.root = target
        self.dirty = False
        result_service.clear_results_pending(self.root)
        result_service.drop_saved_results(self.root)
        self.refresh()
        # 另存为只变更目录，不一定改变工程对象或结果时间戳；必须立即重绑页面。
        self.control_page.on_project_changed(self.project)
        self.solution_page.on_project_changed(self.project)
        state = self._page_refresh_state()
        self._control_page_state = self._solution_page_state = state
        remember_recent(self.recent_file, target)
        self.status_label.setText(f"已另存为：{target}")
        return True

    def edit_system(self):
        if not self.project:
            return
        dialog = SystemDialog(self.project, self.root, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mark_dirty()
            self._persist_confirmed()

    # ---------- 设备 ----------
    def add_device(self, kind, category_path):
        self.add_device_at(kind, category_path)

    def add_device_at(self, kind, category_path, x=None, y=None):
        if not self.project:
            QMessageBox.information(self, "尚未打开工程", "请先新建或打开工程")
            return
        if not categories.is_calculable(kind, category_path):
            QMessageBox.information(
                self, "暂不支持计算",
                f"{category_path or '所选类别'} 暂不支持计算：仅水冷冷水机组参与建模与能耗计算。")
            return
        if kind == "terminal":
            if any(d["kind"] == "terminal" for d in self.project["devices"]):
                QMessageBox.information(self, "末端冷负荷", "工程中已存在末端冷负荷")
                return
            device = schema.new_device("terminal", schema.next_device_id(self.project, "terminal"), "")
            device["model_name"] = "末端冷负荷"
            self.project["devices"].append(device)
            if x is not None and y is not None:
                self.project.setdefault("ui", {}).setdefault("canvas", {})[device["id"]] = [x, y]
            self.mark_dirty()
            return
        device = schema.new_device(kind, schema.next_device_id(self.project, kind), category_path)
        self.project["devices"].append(device)
        if x is not None and y is not None:
            self.project.setdefault("ui", {}).setdefault("canvas", {})[device["id"]] = [x, y]
        self.mark_dirty()
        self.status_label.setText(f"已加入 {device['id']}，双击卡片配置设备参数")

    def canvas_command(self, device_id, command):
        if command == "save_project":
            self.save()
            return
        if command == "paste_device":
            self._paste_device()
            return
        if command == "delete_selected":
            self.delete_devices(self.canvas.selected_device_ids())
            return
        if command in ALIGN_COMMAND_IDS:
            self.canvas.align_selected(command)
            return
        device = self.find_device(device_id)
        if device is None:
            return
        if command == "download_template":
            self._save_template(TEMPLATE_FILES[device["kind"]],
                                f"{device['id']}_性能模板.xlsx")
        elif command == "import_performance":
            self._import_performance(device)
        elif command == "copy_device":
            self._copy_device(device)
        elif command == "use_default_performance":
            self._use_default_performance(device)
        elif command == "restore_performance":
            self._restore_performance(device)
        elif command == "export_performance":
            self._export_performance(device)
        elif command == "download_load_template":
            self._save_template(template_service.DOWNLOAD_LOAD_FILE,
                                template_service.DOWNLOAD_LOAD_FILE)
        elif command == "import_load":
            self._import_load()
        elif command == "generate_load":
            self._generate_load()
        elif command == "export_load":
            self._export_current_load()

    def _copy_device(self, device):
        """把设备放入画布剪贴板；粘贴时参数与性能表一并复制。"""
        self.canvas.set_clipboard(device)
        self.status_label.setText(f"已复制 {device['id']}，在画布空白处右键可粘贴")

    def _paste_device(self):
        """粘贴剪贴板设备：编号顺延，保留参数与性能表，主机清空服务绑定。

        性能表复制为 `<新编号>_<原名>`，避免两台设备共用同一文件后在归档或
        替换时互相影响。连续粘贴以新设备为源，位置逐次偏移便于区分。
        """
        source = self.canvas.clipboard
        if not source:
            return
        if not self.project:
            QMessageBox.information(self, "尚未打开工程", "请先新建或打开工程")
            return
        device = copy.deepcopy(source)
        device["id"] = schema.next_device_id(self.project, device["kind"])
        if device["kind"] == "chiller":
            device["bindings"] = {"chwp": None, "cwp": None, "ct": None}
        performance = device.setdefault("performance", {})
        file_name = performance.get("file")
        if file_name and self.root is not None:
            folder = self.root / "input" / "Equipment Specification Sheet"
            origin = folder / file_name
            if origin.is_file():
                target = folder / f"{device['id']}_{file_name}"
                shutil.copyfile(origin, target)
                performance["file"] = target.name
        self.project["devices"].append(device)
        positions = self.project.setdefault("ui", {}).setdefault("canvas", {})
        base = positions.get(source["id"]) or [40.0, 40.0]
        positions[device["id"]] = [base[0] + 30, base[1] + 30]
        self.canvas.set_clipboard(device)
        self.mark_dirty()
        note = "，服务绑定已清空" if device["kind"] == "chiller" else ""
        self.status_label.setText(f"已粘贴 {device['id']}（源自 {source['id']}）{note}")

    def _save_template(self, source_name, suggested):
        source = BASE / "templates" / source_name
        if not source.is_file():
            QMessageBox.warning(self, "模板缺失", f"找不到模板文件：{source}")
            return
        suffix = source.suffix.lower()
        target, _ = QFileDialog.getSaveFileName(
            self, "保存模板", str((self.root or PROJECTS_DIR) / suggested),
            f"Excel 文件 (*{suffix})")
        if not target:
            return
        target = Path(target)
        if target.suffix.lower() != suffix:
            target = target.with_suffix(suffix)
        if not self._confirm_overwrite(target):
            return
        try:
            if export_file_task(self, "保存模板", "copy", target, source=str(source.resolve())) is None:
                return
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "保存失败", chinese_message(exc))
            return
        QMessageBox.information(self, "模板已保存", f"已保存到：\n{target}")

    def _import_performance(self, device):
        if self.root is None:
            QMessageBox.warning(self, "尚未保存工程", "请先保存工程，再导入设备性能表")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入设备性能表",
            str(self.root / "input" / "Equipment Specification Sheet"),
            "性能表 (*.xlsx *.csv)")
        if not path:
            return
        source = Path(path)
        target = self.root / "input" / "Equipment Specification Sheet" / source.name
        if not self._confirm_overwrite(target):
            return
        try:
            if source.resolve() == target.resolve():
                with tempfile.TemporaryDirectory(prefix="lion-performance-") as temporary:
                    info = run_file_task(self, "校验设备性能表", "validate_performance", temporary,
                                         source=str(source.resolve()), kind=device["kind"])
            else:
                info = export_file_task(self, "导入设备性能表", "validate_performance", target,
                                        source=str(source.resolve()), kind=device["kind"])
            if info is None:
                return
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "性能表校验未通过", f"{chinese_message(exc)}\n\n性能表未导入。")
            return
        device["performance"] = {"source": "import", "file": target.name,
                                 "sha256": info["sha256"], "grade": info["grade"]}
        values, rated_note = performance_service.rated_params(
            device["kind"], target, device["params"])
        device["params"].update(values)
        self.mark_dirty()
        detail = f"{info['grade']}级，{info['points']}点"
        if info["note"]:
            detail = f"{detail}；{info['note']}"
        self.status_label.setText(f"{device['id']} 已导入性能表：{target.name}（{detail}；{rated_note}）")

    def _use_default_performance(self, device):
        """切回默认性能：归档当前性能表，审核表写"无"，引擎按 A 级。"""
        performance = device.get("performance") or {}
        if performance.get("source", "default") == "default":
            QMessageBox.information(self, "使用默认性能",
                                    f"{device['id']} 当前已使用默认性能（A 级）")
            return
        if self.root is None:
            QMessageBox.warning(self, "尚未保存工程", "请先保存工程，再切换性能来源")
            return
        retained = None
        file_name = performance.get("file")
        if file_name:
            source = self.root / "input" / "Equipment Specification Sheet" / file_name
            if source.is_file():
                archive = self.root / "performance_archive"
                archive.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(archive / file_name))
                retained = file_name
        device["performance"] = {"source": "default", "file": None, "sha256": None,
                                 "grade": None, "retained_file": retained}
        self.mark_dirty()
        note = f"原性能表已归档：{retained}" if retained else "未找到原性能表，无法回填"
        self.status_label.setText(f"{device['id']} 已切回默认性能（{note}）")

    def _restore_performance(self, device):
        """从 performance_archive/ 回填此前归档的性能表，并重新判定等级。"""
        retained = (device.get("performance") or {}).get("retained_file")
        if not retained:
            return
        if self.root is None:
            QMessageBox.warning(self, "尚未保存工程", "请先保存工程，再恢复性能表")
            return
        archive = self.root / "performance_archive" / retained
        if not archive.is_file():
            QMessageBox.warning(self, "归档缺失", f"找不到归档的性能表：{archive}")
            return
        target = self.root / "input" / "Equipment Specification Sheet" / retained
        if not self._confirm_overwrite(target):
            return
        try:
            info = export_file_task(self, "恢复设备性能表", "validate_performance", target,
                                    source=str(archive.resolve()), kind=device["kind"])
            if info is None:
                return
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "性能表校验未通过", f"{chinese_message(exc)}\n\n未恢复。")
            return
        device["performance"] = {"source": "import", "file": retained,
                                 "sha256": info["sha256"], "grade": info["grade"]}
        self.mark_dirty()
        self.status_label.setText(f"{device['id']} 已恢复归档性能表：{retained}（{info['grade']}级）")

    def _export_performance(self, device):
        """把设备配置参数与性能表导出到“设备编号+设备型号+设备配置及参数”的 Excel 文件。

        性能表工作表读取工程输入目录中已导入的性能表；未导入时为空白工作表。
        """
        if self.root is None:
            QMessageBox.warning(self, "尚未保存工程", "请先保存工程，再导出设备性能")
            return
        suggested = device_export.suggest_file_name(device)
        target, _ = QFileDialog.getSaveFileName(
            self, "导出设备配置及性能", str(self.root / suggested), "Excel 文件 (*.xlsx)")
        if not target:
            return
        target = Path(target)
        if target.suffix.lower() != ".xlsx":
            target = target.with_suffix(".xlsx")
        if not self._confirm_overwrite(target):
            return
        try:
            result = export_file_task(self, "导出设备配置及性能", "export_performance", target,
                                      device=device, root=str(self.root.resolve()))
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "导出失败", chinese_message(exc))
            return
        if result is None:
            return
        note = "\n\n该设备尚未导入性能表，“设备性能表”工作表为空。" if not result["performance"] else ""
        self.status_label.setText(f"已导出 {device['id']} 设备配置及性能：{target}")
        QMessageBox.information(
            self, "导出完成",
            f"已导出到：\n{target}\n\n包含“设备配置参数”与“设备性能表”两个工作表。{note}")

    def _import_load(self):
        if self.root is None:
            QMessageBox.warning(self, "尚未保存工程", "请先保存工程，再导入建筑负荷")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入建筑负荷", str(self.root / "input" / "Cooling Load"),
            "负荷文件 (*.xlsx *.csv)")
        if not path:
            return
        source = Path(path)
        target_dir = self.root / "input" / "Cooling Load"
        is_csv = source.suffix.lower() == ".csv"
        target = target_dir / (source.with_suffix(".xlsx").name if is_csv else source.name)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".lion-import-", dir=target_dir) as temporary:
                staged = Path(temporary) / target.name if source.resolve() != target.resolve() else None
                stats = run_file_task(self, "导入建筑负荷", "import_load", temporary,
                                      source=str(source.resolve()),
                                      target=str(staged.resolve()) if staged else None)
                if stats is None or not self._confirm_overwrite(target):
                    return
                if staged is not None:
                    staged.replace(target)
        except (OSError, TaskFailed) as exc:
            QMessageBox.critical(self, "负荷导入失败", chinese_message(exc))
            return
        self.project["load"] = {"source": "import", "file": target.name,
                                "generated_at": None, "active": True}
        # 负荷基准已更换：峰值负荷恢复为随负荷表自动取值。
        self.project["system"]["design_peak_source"] = "auto"
        self.mark_dirty()
        self.status_label.setText(f"已导入建筑负荷（工程未保存）：{target.name}")
        QMessageBox.information(self, "建筑负荷已导入",
                                self._load_summary(stats) + f"\n文件：{target.name}")

    def _generate_load(self):
        if self.root is None:
            QMessageBox.warning(self, "尚未保存工程", "请先保存工程，再生成测试负荷")
            return
        load_dir = self.root / "input" / "Cooling Load"
        try:
            load_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=load_dir) as temporary:
                try:
                    dialog = LoadGeneratorDialog(self.project, Path(temporary), self)
                except Exception as exc:
                    QMessageBox.critical(self, "生成器不可用", chinese_message(exc))
                    return
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                result = dialog.result
                path = Path(result["path"])
                confirm = LoadResultDialog(path, result["summary"], result["stats"],
                                           parent=self, on_export=self._export_load)
                if confirm.exec() != QDialog.DialogCode.Accepted:
                    self.status_label.setText("已放弃本次生成的测试负荷")
                    return
                target = path.replace(load_dir / path.name)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "生成失败", chinese_message(exc))
            return
        self.project["load"] = {"source": "generated", "file": target.name,
                                "generated_at": datetime.now().isoformat(timespec="seconds"),
                                "active": True, "params": result["params"]}
        # 负荷基准已更换：峰值负荷恢复为随负荷表自动取值。
        self.project["system"]["design_peak_source"] = "auto"
        self.mark_dirty()
        self.status_label.setText(f"已生成并启用测试负荷（工程未保存）：{target.name}")

    def _refresh_load_preview(self, force=False):
        """主界面预览只显示当前活动负荷（生成或导入，二者互斥）。

        文件未变化时跳过解析，避免设备增删等频繁刷新重复读取整表。
        """
        load = (self.project or {}).get("load") or {}
        name = load.get("file")
        path = self.root / "input" / "Cooling Load" / name if (name and self.root) else None
        key = None
        if path is not None and path.is_file():
            stat = path.stat()
            key = (path, load.get("source"), stat.st_mtime_ns, stat.st_size)
        if not force and key == self._preview_key:
            return
        self._preview_key = key
        if key is None:
            self.load_preview.clear()
            return
        try:
            profile = load_service.profile(path)
        except load_service.LoadError as exc:
            self.load_preview.clear(f"负荷文件不可预览：{exc}")
            return
        self.load_preview.set_profile(name, load.get("source"), profile["stats"], profile)

    def _export_current_load(self):
        """导出当前活动建筑负荷（导入或生成的负荷文件）。"""
        name = ((self.project or {}).get("load") or {}).get("file")
        source = self.root / "input" / "Cooling Load" / name if name and self.root else None
        if source is None or not source.is_file():
            QMessageBox.information(self, "没有建筑负荷", "当前工程尚未导入或生成建筑负荷文件。")
            return
        self._export_load(source, "导出目前建筑负荷")

    def _export_load(self, source, title="导出测试负荷"):
        source = Path(source)
        # 负荷文件可能为 CSV 或 Excel，导出保持源格式，避免改后缀后内容不可读。
        suffix = source.suffix.lower() or ".csv"
        file_filter = "Excel 工作簿 (*.xlsx)" if suffix == ".xlsx" else "CSV 文件 (*.csv)"
        target, _ = QFileDialog.getSaveFileName(
            self, title, str(Path.home() / source.name), file_filter)
        if not target:
            return
        target = Path(target)
        if target.suffix.lower() != suffix:
            target = target.with_suffix(suffix)
        if target.resolve() == source.resolve():
            QMessageBox.information(self, "导出完成", f"文件已位于：\n{target}")
            return
        if not self._confirm_overwrite(target):
            return
        try:
            if export_file_task(self, title, "copy", target, source=str(source.resolve())) is None:
                return
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "导出失败", chinese_message(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出到：\n{target}")

    @staticmethod
    def _load_summary(stats):
        text = f"记录数：{stats['rows']} h；零负荷：{stats['zero_rows']} h"
        if stats["gaps"]:
            text += f"\n时间断点：{stats['gaps']} 处（引擎按断点记录）"
        return text

    def _confirm_overwrite(self, target):
        if not target.exists():
            return True
        answer = QMessageBox.question(self, "文件已存在", f"{target.name} 已存在，是否覆盖？")
        return answer == QMessageBox.Yes

    def edit_device(self, device_id):
        device = self.find_device(device_id)
        if device is None:
            return
        if device["kind"] == "terminal":
            dialog = TerminalActionsDialog(self)
            if dialog.exec() != QDialog.DialogCode.Accepted or dialog.action is None:
                return
            if dialog.action == "generate_load":
                self._generate_load()
            elif dialog.action == "download_load_template":
                self._save_template(template_service.DOWNLOAD_LOAD_FILE,
                                    template_service.DOWNLOAD_LOAD_FILE)
            else:
                self._import_load()
            return
        dialog = DeviceDialog(device, self.project, self, project_root=self.root)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        index = next(i for i, item in enumerate(self.project["devices"]) if item["id"] == device_id)
        self.project["devices"][index] = dialog.device
        if dialog.device["kind"] in LINK_KEYS:
            self.assign_service_host(dialog.device["id"], dialog.service_chiller)
        if dialog.removed_performance_file:
            self._delete_unused_performance(dialog.removed_performance_file)
        self.mark_dirty()

    def _delete_unused_performance(self, file_name):
        """删除设备性能表；仍被其他设备引用时保留文件。"""
        if not file_name or self.root is None:
            return
        used = any((item.get("performance") or {}).get("file") == file_name
                   for item in self.project["devices"])
        if used:
            self.status_label.setText(f"性能表 {file_name} 仍被其他设备引用，已保留")
            return
        target = self.root / "input" / "Equipment Specification Sheet" / file_name
        try:
            if target.is_file():
                target.unlink()
        except OSError as exc:
            QMessageBox.warning(self, "删除性能表失败", chinese_message(exc))
            return
        self.status_label.setText(f"已删除性能表：{file_name}")

    def delete_device(self, device_id):
        self.delete_devices([device_id])

    def delete_devices(self, device_ids):
        """删除若干设备：一次确认，清空画布位置与指向它们的主机绑定。"""
        targets = [device for device in (self.find_device(item) for item in device_ids)
                   if device is not None]
        if not targets:
            return
        if len(targets) == 1:
            prompt = f"删除 {targets[0]['id']}？相关服务关系将一并清除。"
        else:
            names = "、".join(device["id"] for device in targets)
            prompt = (f"删除选中的 {len(targets)} 台设备？\n{names}\n"
                      "相关服务关系将一并清除。")
        if QMessageBox.question(self, "删除设备", prompt) != QMessageBox.Yes:
            return
        removed = {device["id"] for device in targets}
        self.project["devices"] = [device for device in self.project["devices"]
                                   if device["id"] not in removed]
        canvas_positions = self.project.setdefault("ui", {}).setdefault("canvas", {})
        for device_id in removed:
            canvas_positions.pop(device_id, None)
        for other in self.project["devices"]:
            if other["kind"] != "chiller":
                continue
            bindings = other.get("bindings") or {}
            for key in ("chwp", "cwp"):
                if bindings.get(key) in removed:
                    bindings[key] = None
            schema.set_tower_ids(bindings, [i for i in schema.tower_ids(bindings.get("ct")) if i not in removed])
        self.mark_dirty()

    def assign_service_host(self, device_id, chiller_id):
        device = self.find_device(device_id)
        if device is None or device["kind"] not in LINK_KEYS:
            return
        key = LINK_KEYS[device["kind"]][0]
        for chiller in self.project["devices"]:
            if chiller["kind"] != "chiller":
                continue
            bindings = chiller.setdefault("bindings", {})
            if key == "ct":
                identifiers = schema.tower_ids(bindings.get(key))
                if chiller["id"] == chiller_id:
                    if device_id not in identifiers:
                        schema.set_tower_ids(bindings, identifiers + [device_id])
                elif device_id in identifiers:
                    schema.set_tower_ids(bindings, [i for i in identifiers if i != device_id])
            elif bindings.get(key) == device_id:
                bindings[key] = None
        if key == "ct":
            return
        if chiller_id:
            chiller = self.find_device(chiller_id)
            if chiller is not None and chiller["kind"] == "chiller":
                chiller.setdefault("bindings", {})[key] = device_id

    def find_device(self, device_id):
        if not self.project:
            return None
        return next((d for d in self.project["devices"] if d["id"] == device_id), None)

    # ---------- 预检 ----------
    def run_audit(self):
        if not self.project or self._busy:
            return
        if self.root is None:
            QMessageBox.warning(self, "预检审核", "请先保存工程（Ctrl+S），再执行预检。")
            return
        # 预检只把内存配置导出为审核表，不落盘 project.json（保存由“保存/另存为”触发）。
        self._commit_hydraulic()
        self._set_busy(True, "audit")
        self.audit_label.setText("预检与审核中，正在校验输入并加载设备模型…")
        self.status_label.setText("预检与审核中…")
        QApplication.instance().installEventFilter(self)
        self.worker = AuditWorker(self.project, self.root, self)
        self.worker.succeeded.connect(self._audit_ok)
        self.worker.failed.connect(self._audit_fail)
        self.worker.cancelled.connect(self._audit_cancelled)
        self.worker.finished.connect(self._audit_done)
        self.worker.start()

    def _audit_cancelled(self):
        self.audit_label.setText("预检与审核已取消")
        self.status_label.setText("预检与审核已取消")

    def _audit_done(self):
        QApplication.instance().removeEventFilter(self)
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker = None
        self._set_busy(False)

    def _audit_ok(self, payload):
        self.last_audit = payload
        self._audit_pending = False
        self._sync_confirm_states()
        summary = payload["summary"]
        counts = "、".join(f"{key}{value}台" for key, value in summary["equipment_counts"].items())
        grades = "、".join(f"{grade}级 {len(ids)} 台" for grade, ids in sorted(summary["grades"].items()))
        connection_labels = dict(zip(("paired_pump", "paired_cw_pump", "paired_tower"),
                                     (label for _, label in LINK_ROWS)))
        gaps = summary.get("load_discontinuities") or []
        lines = [
            f"设备：{counts}",
            "连接：" + "；".join(f"{connection_labels.get(key, '设备连接')}为"
                                 + ("独立配套" if key == "paired_tower" and value == "一对一配套" else value)
                                 for key, value in summary["connections"].items()),
            f"模型等级：{grades or '—'}",
            f"负荷行数：{summary['load_rows']}，断点：{len(gaps)} 处",
            f"C 级需复核：{'是' if summary['review_required'] else '否'}",
        ]
        lines.extend(f"第 {gap['from_row']} 至 {gap['to_row']} 行相隔 {gap['elapsed_hours']:g} 小时"
                     for gap in gaps)
        issues = summary["issues"]
        if issues:
            flat = [f"{mode_label(mode)}：{'、'.join(chinese_message(item) for item in items)}"
                    for mode, items in issues.items() if items]
            if flat:
                lines.append("输入缺项：" + "；".join(flat))
        boundary_warnings = payload.get("boundary_warnings") or []
        if boundary_warnings:
            self.audit_label.setText("预检与审核发现边界告警\n" + "\n".join(boundary_warnings[:3]))
        else:
            self.audit_label.setText("预检与审核通过\n" + "\n".join(lines[:3]))
        self.status_label.setText("预检与审核完成")

        box = QMessageBox(self)
        box.setWindowTitle("预检提示" if boundary_warnings else "预检与审核结果")
        box.setIcon(QMessageBox.Warning if boundary_warnings else QMessageBox.Information)
        if boundary_warnings:
            box.setText("发现参数超出设定边界\n\n" + "\n".join(boundary_warnings))
            box.setMinimumWidth(box.sizeHint().width() * 2)
        else:
            box.setText("预检与审核完成")
            box.setDetailedText("\n".join(lines))
        box.addButton("确认" if boundary_warnings else "关闭", QMessageBox.AcceptRole)
        box.setMinimumWidth(box.sizeHint().width() * 2)
        box.exec()

    def _audit_fail(self, message):
        self.audit_label.setText("预检与审核未通过")
        self.status_label.setText("预检与审核未通过")
        QMessageBox.critical(self, "预检与审核未通过", chinese_message(message))

    # ---------- 运行计算 ----------
    def edit_run_settings(self):
        if not self.project or self._busy:
            return
        dialog = RunSettingsDialog(self.project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mark_dirty()
            self.status_label.setText("运行设置已更新")

    def _authorize_settings(self, title):
        """运行设置类窗口的进入门槛：校验用户名与密码后才允许打开。"""
        return (SettingsAuthDialog(self.username, title, self).exec()
                == QDialog.DialogCode.Accepted)

    def edit_flow_alpha(self):
        if not self.project or self._busy:
            return
        if not self._authorize_settings("负荷-流量指数设置"):
            return
        dialog = AlphaSettingsDialog(self.project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mark_dirty()
            self.status_label.setText("负荷-流量指数已更新")

    def edit_tower_coefficients(self):
        if not self.project or self._busy:
            return
        if not self._authorize_settings("冷却塔性能系数设置"):
            return
        dialog = TowerCoefficientDialog(self.project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mark_dirty()
            self.status_label.setText("冷却塔性能系数已更新")

    def edit_wet_bulb_chw_correction(self):
        if not self.project or self._busy:
            return
        if not self._authorize_settings("湿球-冷冻水修正"):
            return
        dialog = WetBulbChwCorrectionDialog(self.project, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.mark_dirty()
            self.status_label.setText("湿球-冷冻水修正已更新")

    def run_calculation(self):
        if not self.project or self._busy:
            return
        run = self.project.get("run") or {}
        modes = tuple(run.get("modes") or [])
        if not modes:
            QMessageBox.warning(self, "运行设置", "请先在“运行设置”中选择至少一个运行模式")
            return
        if "M0" not in modes:
            # M0 是节能率比较的基线，任何模式组合下都必须参与计算。
            modes = ("M0",) + modes
        if self.root is None:
            QMessageBox.warning(self, "运行计算", "请先保存工程（Ctrl+S），再运行计算。")
            return
        # 计算线程使用当前工程的内存快照；不要在此隐式保存，退出时仍可丢弃修改。
        self._refresh_system_auto_values()
        try:
            schema.validate(self.project, self.root)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法运行计算", chinese_message(exc))
            return
        self._begin_run(modes, run.get("optimizer") or schema.DEFAULT_OPTIMIZER)

    def _begin_run(self, modes, optimizer):
        self._run_modes = tuple(modes)
        self._run_optimizer = optimizer
        # 先完成备份及事务标记，才能启动未保存工程的计算。
        if self.dirty and not result_service.prepare_unsaved_results(self.root):
            QMessageBox.warning(self, "运行计算", "无法保护此前已保存的计算结果，本次未开始计算。")
            return
        self._run_started = datetime.now()
        self._run_clock = time.monotonic()
        self._decision_accepted = None
        self._last_stage = None
        self._set_busy(True, "calculate")
        self.run_progress.setRange(0, 0)
        self.status_label.setText("审核中…")
        self.run_clock_label.setText("已用时 0 s")
        self._append_log("INFO", f"开始运行：{'、'.join(f'{mode} {mode_label(mode)}' for mode in modes)}；优化器 {optimizer}")
        self.run_timer.start()
        worker = CalculateWorker(self.root, modes, optimizer, self)
        worker.project = copy.deepcopy(self.project)
        self.worker = worker
        QApplication.instance().installEventFilter(self)
        worker.log.connect(lambda text: self._append_log("ENGINE", text))
        worker.stage.connect(self._on_run_stage)
        worker.audited.connect(self._on_run_audited)
        worker.decision_required.connect(self._on_decision_required)
        worker.succeeded.connect(self._on_run_succeeded)
        worker.failed.connect(self._on_run_failed)
        worker.cancelled.connect(self._on_run_cancelled)
        worker.finished.connect(self._on_run_finished)
        worker.start()

    def cancel_run(self):
        if self.worker is None or self._busy_kind != "calculate":
            return
        if not self.worker.cancel():
            return
        if self._decision_box is not None:
            self._decision_box.reject()
        self.run_cancel_button.setEnabled(False)
        self._append_log("WARN", "用户请求取消计算")
        self.status_label.setText("正在取消…")

    def _set_busy(self, busy, kind=None):
        self._busy = busy
        self._busy_kind = kind if busy else None
        # 仅计算任务弹出运行日志区；预检与审核不弹出。
        if busy and kind == "calculate":
            self.log_dock.show()
        self.refresh()

    def _tick_run_clock(self):
        if self._run_clock is None:
            return
        self.run_clock_label.setText(f"已用时 {time.monotonic() - self._run_clock:.0f} s")

    def _on_run_stage(self, text):
        self.status_label.setText(text)
        if text and text != self._last_stage:
            self._last_stage = text
            self._append_log("INFO", text)

    def _on_run_audited(self, summary):
        counts = "、".join(f"{key}{value}台" for key, value in
                           (summary.get("equipment_counts") or {}).items())
        review = "是" if summary.get("review_required") else "否"
        self._append_log("INFO", f"审核完成：{counts or '—'}；C 级需复核 {review}")
        self.status_label.setText("审核完成…")

    def _on_decision_required(self, reasons):
        worker = self.worker
        if worker is not None and worker.cancel_requested:
            return
        details = []
        available = bool(reasons) and all(item.get("downgrade_available")
                                          for item in reasons.values())
        for device_id, item in reasons.items():
            details.append(f"{device_id}（{item.get('source_file') or '—'}）")
            details.extend(f"  - {chinese_message(reason)}" for reason in item.get("reasons") or [])
        box = QMessageBox(self)
        box.setWindowTitle("C级模型需复核")
        box.setIcon(QMessageBox.Warning)
        box.setText("四种C级方法均未达到门槛，默认停止调度。是否降为B级模型重新建模和校准？"
                    if available else "C级模型需复核，当前不满足降B条件，已停止调度。")
        box.setDetailedText("\n".join(details) or "—")
        confirm = box.addButton("确认降为B级并重建", QMessageBox.AcceptRole) if available else None
        stop = box.addButton("停止计算", QMessageBox.RejectRole)
        box.setDefaultButton(stop)
        box.setEscapeButton(stop)
        self._decision_box = box
        box.exec()
        self._decision_box = None
        if worker is not None and worker.cancel_requested:
            return
        accepted = confirm is not None and box.clickedButton() is confirm
        self._decision_accepted = accepted
        if worker is not None:
            worker.decide(accepted)
        self._append_log("WARN", "用户确认降为B级并重新建模" if accepted else "模型需复核，调度已停止")
        self.status_label.setText("正在按B级方法重建与校准…" if accepted else "已停止计算")

    def _on_run_succeeded(self, report):
        status = report.get("status") or "unknown"
        label = STATUS_LABELS.get(status, "未知状态")
        title = "计算完成" if status == "complete" else f"计算完成（{label}）"
        comparison = report.get("comparison") or []
        lines = [self._summary_line(record) for record in comparison]
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(1)
        self.status_label.setText(title)
        self._append_log("INFO", f"计算完成：状态 {label}")
        for line in lines:
            self._append_log("INFO", line)
        self._record_history(status, comparison)
        # 工程未保存时计算：结果与工程文件不一致，标记为待保存，退出后恢复旧结果。
        if self.dirty:
            result_service.mark_results_pending(self.root)
        else:
            result_service.clear_results_pending(self.root)
            result_service.drop_saved_results(self.root)

        box = QMessageBox(self)
        box.setWindowTitle("计算完成")
        box.setIcon(QMessageBox.Information)
        box.setText(title)
        box.setDetailedText("\n".join(lines) or "引擎未返回模式结果")
        view_button = box.addButton("查看结果", QMessageBox.ActionRole)
        open_button = box.addButton("打开输出目录", QMessageBox.ActionRole)
        close_button = box.addButton("关闭", QMessageBox.AcceptRole)
        box.setEscapeButton(close_button)
        box.setDefaultButton(view_button)
        box.exec()
        if box.clickedButton() == view_button:
            self.open_results()
        elif box.clickedButton() == open_button:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root / "output")))

    def _on_run_failed(self, message):
        result_service.restore_saved_results(self.root)
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self.status_label.setText("计算失败")
        self._append_log("ERROR", message)
        self._record_history("failed")
        QMessageBox.critical(self, "计算失败", chinese_message(message))

    def _on_run_cancelled(self):
        result_service.restore_saved_results(self.root)
        rejected = self._decision_accepted is False
        status = "rejected" if rejected else "cancelled"
        label = STATUS_LABELS[status]
        self.run_progress.setRange(0, 1)
        self.run_progress.setValue(0)
        self.status_label.setText(label)
        self._append_log("WARN", f"{label}：本次未写计算结果")
        self._record_history(status)

    def _on_run_finished(self):
        QApplication.instance().removeEventFilter(self)
        self.run_timer.stop()
        self._tick_run_clock()
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker = None
        self._set_busy(False)

    @staticmethod
    def _summary_line(record):
        mode = record.get("mode") or "—"
        total = record.get("total_energy_kwh")
        scop = record.get("scop")
        saving = record.get("saving_vs_baseline_pct")
        elapsed = record.get("calculation_time_s")
        parts = ["—" if mode == "—" else f"{mode} {mode_label(mode)}"]
        parts.append("总电耗 —" if total is None else f"总电耗 {float(total):.2f} kWh")
        parts.append("SCOP —" if scop is None else f"SCOP {float(scop):.2f}")
        parts.append(f"有效 {record.get('valid_intervals', 0)} / "
                     f"排除 {record.get('excluded_intervals', 0)}")
        parts.append("相对M0 —" if saving is None else f"相对M0 {float(saving):.2f}%")
        parts.append("耗时 —" if elapsed is None else f"耗时 {float(elapsed):.2f} s")
        parts.append(f"告警 {record.get('warning_count', 0)}")
        return "，".join(parts)

    def _record_history(self, status, comparison=None):
        if self.root is None:
            return
        comparison = comparison or []
        started = self._run_started or datetime.now()
        duration = time.monotonic() - self._run_clock if self._run_clock is not None else 0.0
        record = {
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "modes": list(self._run_modes),
            "optimizer": self._run_optimizer,
            "status": status,
            "duration_s": round(duration, 2),
            "output_dir": str(self.root / "output"),
            "total_energy_kwh": {item.get("mode"): item.get("total_energy_kwh")
                                 for item in comparison if item.get("mode")},
            "scop": {item.get("mode"): item.get("scop")
                     for item in comparison if item.get("mode")},
        }
        try:
            run_history.append(self.root, record)
        except OSError as exc:
            self._append_log("ERROR", f"写入任务历史失败：{exc}")

    def open_results(self):
        """打开结果分析窗口；只读取 <工程>/output/，不反写工程配置。"""
        if self.root is None:
            QMessageBox.information(self, "结果分析", "请先新建或打开工程")
            return
        if not result_service.has_results(self.root):
            QMessageBox.information(
                self, "结果分析",
                f"尚未找到计算结果：{result_service.comparison_path(self.root)}\n"
                "请先运行计算（F6）。")
            return
        try:
            dialog = ResultDialog(self.root, self)
        except result_service.ResultError as exc:
            QMessageBox.warning(self, "结果分析", chinese_message(exc))
            return
        dialog.exec()

    def open_control_mode(self):
        """切换到“控制模式”页面（全尺寸；点击顶部菜单标题或“冷热源系统”等可切回）。"""
        if not self.project:
            return
        if self.root is None:
            QMessageBox.information(self, "控制模式", "请先保存工程后再使用控制模式。")
            return
        state = self._page_refresh_state()
        if state != self._control_page_state:
            self.control_page.on_project_changed(self.project)
            self._control_page_state = state
        self.pages.setCurrentWidget(self.control_page)

    def open_solution_show(self):
        """切换到“方案展示”页面（按月统计结果展示）。"""
        if not self.project:
            return
        if self.root is None:
            QMessageBox.information(self, "方案展示", "请先保存工程后再使用方案展示。")
            return
        state = self._page_refresh_state()
        if state != self._solution_page_state:
            self.solution_page.on_project_changed(self.project)
            self._solution_page_state = state
        self.pages.setCurrentWidget(self.solution_page)

    # ---------- 工具箱 ----------
    def _launch_tool(self, script, title):
        """以独立进程启动工具箱模块；打包后由本程序的 --tool 分支宿主运行。"""
        if not script.exists():
            QMessageBox.warning(self, title, f"未找到工具模块：\n{script}")
            return
        command = [sys.executable, str(script)]
        if getattr(sys, "frozen", False):
            command = [sys.executable, "--tool", str(script)]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            subprocess.Popen(command, cwd=str(script.parent), creationflags=flags)
        except OSError as exc:
            QMessageBox.warning(self, title, f"工具启动失败：{chinese_message(exc)}")

    def open_psychro_tool(self):
        self._launch_tool(_psychro_script(), "湿空气焓湿计算")

    def open_hydraulic_tool(self):
        self._launch_tool(_hydraulic_script(), "风管、水管水力计算")

    def _open_document(self, filename, title):
        path = BASE / filename
        if not path.is_file():
            QMessageBox.warning(self, title, f"未找到文档：\n{path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, title, f"无法打开文档：\n{path}")

    def open_manual(self):
        self._open_document("简要操作手册.pdf", "简要操作手册")

    def open_about(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("关于...")
        dialog.setStyleSheet("QDialog { background-color: #f0f0f0; } QLabel { background: transparent; }")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)

        heading = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(QIcon(str(_icon_path("HepesHVAC.ico"))).pixmap(48, 48))
        heading.addWidget(icon)
        title = QLabel("空调冷源能耗仿真")
        title.setStyleSheet("font-size:16pt;font-weight:600;")
        heading.addWidget(title)
        heading.addStretch()
        layout.addLayout(heading)

        details = QLabel(
            "版本记录：V1.0\n"
            "计算引擎：LionOPT Engine V11.14.12\n"
            "软件类型：Windows 桌面应用\n\n"
            "软件简介\n"
            "用于水冷冷源系统的设备配置、负荷导入、运行计算与结果查看。\n\n"
            "联系方式：984943019@qq.com"
        )
        details.setWordWrap(True)
        details.setStyleSheet("font-size:10pt;line-height:1.4;")
        layout.addWidget(details)
        close_button = QPushButton("确定")
        close_button.clicked.connect(dialog.accept)
        button_row = QHBoxLayout()
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)
        dialog.setFixedWidth(560)
        dialog.adjustSize()
        dialog.exec()

    # ---------- 生命周期 ----------
    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and event.key() == Qt.Key.Key_Escape):
            worker = self.worker or self.control_page._worker
            if worker is not None and worker.can_cancel:
                if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
                    if self._busy_kind == "calculate":
                        self.cancel_run()
                    elif self._busy_kind == "control":
                        self.control_page._cancel_run()
                    elif worker.cancel():
                        self.status_label.setText("正在取消预检与审核…")
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        worker = self.worker or self.control_page._worker
        if worker is not None and worker.isRunning():
            answer = QMessageBox.question(self, "任务进行中", "是否取消当前任务并退出？")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            worker.cancel()
            if not worker.wait(5000):
                event.ignore()
                return
        if self._confirm_discard():
            # 不保存关闭：恢复计算前的已保存结果；无备份则清除本次未保存结果。
            result_service.restore_saved_results(self.root)
            result_service.clear_results_pending(self.root)
            event.accept()
        else:
            event.ignore()
