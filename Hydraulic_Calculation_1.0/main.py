"""水力计算 —— 水管 / 风管两个计算界面（含沿程与局部阻力计算）。

控件的位置、尺寸、字体、默认值、下拉项为运行时采集值
（窗口类名、控件坐标、WM_GETTEXT/BM_GETCHECK/CB_GETLBTEXT 结果）。
界面改用布局管理，按内容紧凑排布。
"""

import os
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFont, QIcon, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QProgressDialog,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyledItemDelegate,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import calc
from data import (
    DUCT_RECT_SIZES,
    DUCT_ROUND_SIZES,
    LOCAL_DEP_NAMES,
    LOCAL_DN_OPTIONS,
    LOCAL_DN_TABLE,
    LOCAL_FIXED,
    STEEL_DN,
)

if not getattr(sys, "frozen", False):
    sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.ui.localization import chinese_message  # noqa: E402
from app.ui.qt_chinese import install_chinese  # noqa: E402
from app.ui.task_dialog import TaskFailed, export_file_task  # noqa: E402

APP_TITLE = "水力计算"
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "HepesHVAC.ico")
PAGE_W = 987          # 页内容宽度（左列 324 + 间距 + 右侧 633）
TABLE_H = 283         # 结果表最小高度

# 导出 Excel 时的中英双语表头（用户规则：表头中英双语）
HEADER_EN = {
    "序号": "No.",
    "负荷": "Load",
    "流量": "Flow",
    "风量": "Airflow",
    "管径": "Pipe Size",
    "直径": "Diameter",
    "管宽": "Width",
    "管高": "Height",
    "管长": "Length",
    "ν": "Velocity",
    "R": "Friction",
    "△Py": "Friction Loss",
    "ξ": "Local Coef.",
    "动压": "Dyn. Pressure",
    "△Pj": "Local Loss",
    "△Py+△Pj": "Total Loss",
}


def bilingual_header(text):
    """把中文表头转为「中文\\n英文(单位)」。"""
    name, sep, unit = text.partition("(")
    en = HEADER_EN.get(name.strip())
    if not en:
        return text
    return f"{text}\n{en}{sep}{unit}"


def make_combo(items, current=0, editable=False):
    cb = QComboBox()
    cb.addItems(items)
    cb.setEditable(editable)
    if editable:
        cb.setCurrentText(items[current] if items else "")
    else:
        cb.setCurrentIndex(current)
    return cb


def add_button(parent, text, x, y, w, h):
    btn = QPushButton(text, parent)
    btn.setGeometry(x, y, w, h)
    return btn


def set_white_field(cb):
    """下拉框输入区改为白色填充（默认主题下非可编辑下拉为灰底）。"""
    cb.setStyleSheet("QComboBox { background-color: #ffffff; }")


class DNDelegate(QStyledItemDelegate):
    """管径单元格：内置公称直径下拉选择。"""

    def createEditor(self, parent, option, index):
        cb = QComboBox(parent)
        cb.addItems([row[0] for row in STEEL_DN])
        return cb

    def setEditorData(self, editor, index):
        text = index.data() or ""
        pos = editor.findText(text)
        editor.setCurrentIndex(pos if pos >= 0 else 0)

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText())


class SizeDelegate(QStyledItemDelegate):
    """风管尺寸单元格：内置标准规格下拉，也可手工输入其它值。"""

    def __init__(self, sizes, parent=None):
        super().__init__(parent)
        self._sizes = sizes

    def createEditor(self, parent, option, index):
        cb = QComboBox(parent)
        cb.setEditable(True)
        cb.addItems(self._sizes)
        return cb

    def setEditorData(self, editor, index):
        editor.setEditText(index.data() or "")

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText())


def show_diameter_dialog(parent):
    """公称直径与计算内径对照表。"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("公称直径与计算内径对照表")
    dlg.setFixedSize(600, 400)

    tb = QTableWidget(len(STEEL_DN), 5, dlg)
    tb.setGeometry(10, 10, 580, 330)
    tb.setHorizontalHeaderLabels(["序号", "公称直径", "计算内径(mm)", "最小流速(m/s)", "最大流速(m/s)"])
    tb.verticalHeader().setVisible(False)
    tb.setEditTriggers(QAbstractItemView.NoEditTriggers)
    for r, (name, d, vmin, vmax) in enumerate(STEEL_DN):
        values = [str(r + 1), name, f"{d:g}", f"{vmin:g}", f"{vmax:g}"]
        for c, v in enumerate(values):
            tb.setItem(r, c, QTableWidgetItem(v))
    for i, w in enumerate([50, 100, 130, 130, 130]):
        tb.setColumnWidth(i, w)

    btn = QPushButton("关闭", dlg)
    btn.setGeometry(490, 350, 100, 32)
    btn.clicked.connect(dlg.accept)
    dlg.exec()


def show_local_dialog(parent, table, row, col):
    """局部阻力系数计算：按管径无关/相关的分项数量汇总 ξ，确定后写回单元格。"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("局部阻力系数计算")

    root = QVBoxLayout(dlg)
    root.setContentsMargins(12, 12, 12, 12)
    root.setSpacing(8)

    body = QHBoxLayout()
    body.setSpacing(10)

    # 左：管径无关（括号内为单项系数）
    gb_free = QGroupBox("管径无关")
    grid = QGridLayout(gb_free)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setHorizontalSpacing(8)
    grid.setVerticalSpacing(5)
    free_spins = []
    for i, (name, coef) in enumerate(LOCAL_FIXED):
        grid.addWidget(QLabel(f"{name}({coef:.1f})"), i, 0)
        sp = QSpinBox()
        sp.setRange(0, 999)
        sp.setFixedWidth(47)
        grid.addWidget(sp, i, 1)
        free_spins.append(sp)
    grid.setColumnStretch(0, 1)
    body.addWidget(gb_free)

    # 右：管径相关（系数随管径变化）
    gb_dep = QGroupBox("管径相关")
    grid = QGridLayout(gb_dep)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setHorizontalSpacing(8)
    grid.setVerticalSpacing(5)
    grid.addWidget(QLabel("管  径"), 0, 0)
    cb_dn = QComboBox()
    cb_dn.addItems(LOCAL_DN_OPTIONS)
    grid.addWidget(cb_dn, 0, 1)
    dep_spins = []
    for i, name in enumerate(LOCAL_DEP_NAMES):
        grid.addWidget(QLabel(name), i + 1, 0)
        sp = QSpinBox()
        sp.setRange(0, 999)
        sp.setFixedWidth(47)
        grid.addWidget(sp, i + 1, 1)
        dep_spins.append(sp)
    grid.setColumnStretch(0, 1)
    body.addWidget(gb_dep)

    root.addLayout(body)

    totals = QHBoxLayout()
    totals.setSpacing(6)
    totals.addWidget(QLabel("其它局阻系数:"))
    edit_other = QLineEdit("0")
    edit_other.setFixedWidth(56)
    totals.addWidget(edit_other)
    totals.addSpacing(10)
    totals.addWidget(QLabel("总局阻系数ξ:"))
    edit_total = QLineEdit("0")
    edit_total.setFixedWidth(56)
    edit_total.setReadOnly(True)
    totals.addWidget(edit_total)
    totals.addStretch()
    root.addLayout(totals)

    buttons = QHBoxLayout()
    buttons.setSpacing(8)
    buttons.addStretch()
    btn_calc = QPushButton("计算")
    btn_calc.setFixedSize(75, 23)
    buttons.addWidget(btn_calc)
    btn_ok = QPushButton("确定")
    btn_ok.setFixedSize(75, 23)
    buttons.addWidget(btn_ok)
    btn_cancel = QPushButton("取消")
    btn_cancel.setFixedSize(75, 23)
    buttons.addWidget(btn_cancel)
    root.addLayout(buttons)

    def do_calc():
        dn = cb_dn.currentText()
        total = sum(sp.value() * coef for sp, (_, coef) in zip(free_spins, LOCAL_FIXED))
        total += sum(sp.value() * coef for sp, coef in zip(dep_spins, LOCAL_DN_TABLE[dn]))
        try:
            total += float(edit_other.text())
        except ValueError:
            pass
        edit_total.setText(f"{total:g}")
        btn_ok.setEnabled(True)

    def do_ok():
        do_calc()
        table.setItem(row, col, QTableWidgetItem(edit_total.text()))
        dlg.accept()

    btn_ok.setEnabled(False)

    def enable_confirm():
        btn_ok.setEnabled(True)

    for spin in free_spins + dep_spins:
        spin.valueChanged.connect(enable_confirm)
    cb_dn.currentIndexChanged.connect(enable_confirm)
    edit_other.textChanged.connect(enable_confirm)
    btn_calc.clicked.connect(do_calc)
    btn_ok.clicked.connect(do_ok)
    btn_cancel.clicked.connect(dlg.reject)

    dlg.adjustSize()
    dlg.setFixedSize(dlg.sizeHint())
    dlg.exec()


def apply_columns(tb, columns, widths):
    """按列定义重建结果表（切换截面/单位时会重设列）。"""
    tb.clearContents()
    tb.setColumnCount(len(columns))
    tb.setHorizontalHeaderLabels(columns)
    for i, cw in enumerate(widths):
        tb.setColumnWidth(i, cw)
    tb.setFixedWidth(sum(widths) + 2)
    tb.setRowCount(1)
    # 第一行作为可输入的空白管段
    for c in range(len(columns)):
        tb.setItem(0, c, QTableWidgetItem("1" if c == 0 else ""))


def make_table(columns, widths):
    tb = QTableWidget(1, len(columns))
    tb.verticalHeader().setVisible(False)
    tb.verticalHeader().setDefaultSectionSize(20)
    header = tb.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.Fixed)
    header.setDefaultAlignment(Qt.AlignCenter)
    header.setFixedHeight(21)
    tb.setMinimumHeight(TABLE_H)
    tb.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
    apply_columns(tb, columns, widths)
    return tb


def build_water_page():
    """水管页：左列为计算设置，右侧为参数与单位，下方为结果表。"""
    page = QWidget()
    root = QVBoxLayout(page)
    root.setContentsMargins(10, 10, 10, 10)
    root.setSpacing(8)

    # ---- 左列 ----
    left = QVBoxLayout()
    left.setSpacing(6)

    gb_mode = QGroupBox("计算内容")
    lay = QHBoxLayout(gb_mode)
    lay.setContentsMargins(9, 6, 9, 6)
    cb_mode = make_combo(["计算流速、阻力", "计算管径、阻力"], 0)
    lay.addWidget(cb_mode)
    left.addWidget(gb_mode)

    gb_ctrl = QGroupBox("计算管径时的控制方式")
    lay = QHBoxLayout(gb_ctrl)
    lay.setContentsMargins(9, 6, 9, 6)
    ctrl_v = QRadioButton("控制流速")
    ctrl_v.setChecked(True)
    ctrl_v.setAutoExclusive(False)
    ctrl_r = QRadioButton("控制比摩阻")
    ctrl_r.setAutoExclusive(False)
    lay.addWidget(ctrl_v)
    lay.addStretch()
    lay.addWidget(ctrl_r)
    left.addWidget(gb_ctrl)

    gb_rm = QGroupBox("比摩阻R(Pa/m)允许范围")
    grid = QGridLayout(gb_rm)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setHorizontalSpacing(8)
    grid.addWidget(QLabel("最小:"), 0, 0)
    edit_rmin = QLineEdit("80")
    grid.addWidget(edit_rmin, 0, 1)
    grid.addWidget(QLabel("最大:"), 0, 2)
    edit_rmax = QLineEdit("300")
    grid.addWidget(edit_rmax, 0, 3)
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(3, 1)
    left.addWidget(gb_rm)

    btn_dn = QPushButton("直径对照表...")
    left.addWidget(btn_dn)
    left.addStretch()

    left_box = QWidget()
    left_box.setLayout(left)
    left_box.setFixedWidth(324)

    # ---- 右区 ----
    right = QGridLayout()
    right.setHorizontalSpacing(8)
    right.setVerticalSpacing(8)

    gb_basis = QGroupBox("计算依据")
    lay = QVBoxLayout(gb_basis)
    lay.setContentsMargins(9, 6, 9, 6)
    lay.setSpacing(4)
    basis_load = QRadioButton("输入负荷")
    basis_load.setChecked(True)
    basis_load.setAutoExclusive(False)
    basis_flow = QRadioButton("输入流量")
    basis_flow.setAutoExclusive(False)
    lay.addWidget(basis_load)
    lay.addWidget(basis_flow)
    right.addWidget(gb_basis, 0, 0)

    gb_temp = QGroupBox("供、回水温度")
    grid = QGridLayout(gb_temp)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setSpacing(6)
    grid.addWidget(QLabel("供水温度:"), 0, 0)
    edit_ts = QLineEdit("7")
    grid.addWidget(edit_ts, 0, 1)
    grid.addWidget(QLabel("回水温度:"), 1, 0)
    edit_tr = QLineEdit("12")
    grid.addWidget(edit_tr, 1, 1)
    grid.setColumnStretch(1, 1)
    right.addWidget(gb_temp, 0, 1)

    gb_unit = QGroupBox("")
    grid = QGridLayout(gb_unit)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setSpacing(6)
    grid.addWidget(QLabel("负荷单位:"), 0, 0)
    load_unit = make_combo(["kW", "W"], 0)
    grid.addWidget(load_unit, 0, 1)
    grid.addWidget(QLabel("流量单位:"), 1, 0)
    flow_unit = make_combo(["m^3/s", "m^3/h", "kg/h", "L/s", "L/h"], 1)
    grid.addWidget(flow_unit, 1, 1)
    grid.setColumnStretch(1, 1)
    right.addWidget(gb_unit, 0, 2)

    gb_basic = QGroupBox("基本参数")
    grid = QGridLayout(gb_basic)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setSpacing(6)
    grid.addWidget(QLabel("管壁粗糙度(1.0e-3 m):"), 0, 0)
    cb_rough = make_combo(["0.2", "0.5"], 0, editable=True)
    grid.addWidget(cb_rough, 0, 1)
    grid.addWidget(QLabel("选择水温:"), 0, 2)
    cb_temp = make_combo([f"{t}  ℃" for t in range(1, 100)], 9)
    grid.addWidget(cb_temp, 0, 3)
    grid.addWidget(QLabel("运动粘度(1.0e-6m^2/s):"), 1, 0)
    edit_visc = QLineEdit("0.479")
    grid.addWidget(edit_visc, 1, 1)
    grid.addWidget(QLabel("密度(kg/m^3):"), 1, 2)
    edit_rho = QLineEdit("983.24")
    grid.addWidget(edit_rho, 1, 3)
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(3, 1)
    right.addWidget(gb_basic, 1, 0, 1, 3)
    right.setColumnStretch(2, 1)

    # ---- 顶部区域组合 ----
    top = QHBoxLayout()
    top.setSpacing(8)
    top.addWidget(left_box)
    top.addLayout(right, 1)
    root.addLayout(top)

    # ---- 结果表 ----
    table = make_table(
        ["序号", "负荷(kW)", "流量(m^3/h)", "管径", "管长(m)", "ν(m/s)",
         "R(Pa/m)", "△Py(Pa)", "ξ", "动压(Pa)", "△Pj(Pa)", "△Py+△Pj(Pa)"],
        [49, 70, 90, 85, 66, 80, 80, 90, 75, 90, 90, 100],
    )
    table.setItemDelegateForColumn(3, DNDelegate(table))
    table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
                          | QAbstractItemView.EditKeyPressed)
    root.addWidget(table, 1)

    # 单位变化时表头随之联动
    load_unit.currentTextChanged.connect(
        lambda t: table.setHorizontalHeaderItem(1, QTableWidgetItem(f"负荷({t})"))
    )
    flow_unit.currentTextChanged.connect(
        lambda t: table.setHorizontalHeaderItem(2, QTableWidgetItem(f"流量({t})"))
    )

    # 两个单选分组互不影响
    grp_ctrl = QButtonGroup(page)
    grp_ctrl.addButton(ctrl_v)
    grp_ctrl.addButton(ctrl_r)
    grp_basis = QButtonGroup(page)
    grp_basis.addButton(basis_load)
    grp_basis.addButton(basis_flow)

    # 三个下拉框的输入区使用白色底
    for cb in (load_unit, flow_unit, cb_temp):
        set_white_field(cb)

    # 选择水温时按物性表更新运动粘度与密度
    def on_temp_changed():
        t = cb_temp.currentIndex() + 1
        visc, rho = calc.water_props(t)
        edit_visc.setText(f"{visc * 1e6:.6g}")
        edit_rho.setText(f"{rho:.6g}")

    cb_temp.currentIndexChanged.connect(lambda _: on_temp_changed())
    on_temp_changed()

    btn_dn.clicked.connect(lambda: show_diameter_dialog(page))

    refs = {
        "mode": cb_mode, "ctrl_v": ctrl_v, "ctrl_r": ctrl_r,
        "basis_load": basis_load, "basis_flow": basis_flow,
        "rmin": edit_rmin, "rmax": edit_rmax,
        "ts": edit_ts, "tr": edit_tr,
        "temp": cb_temp, "rough": cb_rough, "visc": edit_visc, "rho": edit_rho,
        "load_unit": load_unit, "flow_unit": flow_unit, "table": table,
    }
    return page, refs


def build_air_page():
    """风管页：左列为截面与空气状态，右侧为基本参数与单位，下方为结果表。"""
    page = QWidget()
    root = QVBoxLayout(page)
    root.setContentsMargins(10, 10, 10, 10)
    root.setSpacing(8)

    top = QHBoxLayout()
    top.setSpacing(6)
    top.addWidget(QLabel("计算内容:"))
    top.addWidget(make_combo(["风量,管径->流速,阻力"], 0))
    top.addStretch()
    root.addLayout(top)

    body = QHBoxLayout()
    body.setSpacing(8)

    left = QVBoxLayout()
    left.setSpacing(6)

    gb_section = QGroupBox("风管截面")
    lay = QHBoxLayout(gb_section)
    lay.setContentsMargins(9, 6, 9, 6)
    circle_rb = QRadioButton("圆形")
    circle_rb.setAutoExclusive(False)
    rect_rb = QRadioButton("矩形")
    rect_rb.setChecked(True)
    rect_rb.setAutoExclusive(False)
    lay.addWidget(circle_rb)
    lay.addStretch()
    lay.addWidget(rect_rb)
    left.addWidget(gb_section)

    gb_air = QGroupBox("空气状态修正")
    grid = QGridLayout(gb_air)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setSpacing(6)
    grid.addWidget(QLabel("大气压Pa):"), 0, 0)
    edit_p = QLineEdit("101325")
    grid.addWidget(edit_p, 0, 1)
    grid.addWidget(QLabel("温度(℃):"), 1, 0)
    edit_t = QLineEdit("20")
    grid.addWidget(edit_t, 1, 1)
    grid.addWidget(QLabel("相对湿度(%):"), 2, 0)
    edit_rh = QLineEdit("60")
    grid.addWidget(edit_rh, 2, 1)
    grid.setColumnStretch(1, 1)
    left.addWidget(gb_air)
    left.addStretch()

    left_box = QWidget()
    left_box.setLayout(left)
    left_box.setFixedWidth(324)

    right = QVBoxLayout()
    right.setSpacing(6)

    gb_basic = QGroupBox("基本参数")
    grid = QGridLayout(gb_basic)
    grid.setContentsMargins(9, 6, 9, 6)
    grid.setSpacing(6)
    grid.addWidget(QLabel("管壁粗糙度修正系数:"), 0, 0)
    edit_coef = QLineEdit("1")
    grid.addWidget(edit_coef, 0, 1)
    grid.addWidget(QLabel("管壁粗糙度(1.0e-3 m):"), 1, 0)
    cb_rough = make_combo(["0.01", "0.15"], 0, editable=True)
    grid.addWidget(cb_rough, 1, 1)
    grid.addWidget(QLabel("运动粘度(1.0e-6m^2/s)"), 2, 0)
    edit_visc = QLineEdit("15.06")
    grid.addWidget(edit_visc, 2, 1)
    grid.addWidget(QLabel("密度(kg/m^3):"), 2, 2)
    edit_rho = QLineEdit("1.197803")
    grid.addWidget(edit_rho, 2, 3)
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(3, 1)
    right.addWidget(gb_basic)

    right.addStretch()

    right_box = QWidget()
    right_box.setLayout(right)

    body.addWidget(left_box)
    body.addWidget(right_box, 1)
    root.addLayout(body)

    grp_shape = QButtonGroup(page)
    grp_shape.addButton(circle_rb)
    grp_shape.addButton(rect_rb)

    def air_columns():
        if circle_rb.isChecked():
            return (
                ["序号", "风量(m^3/h)", "直径(mm)", "管长(m)", "ν(m/s)",
                 "R(Pa/m)", "△Py(Pa)", "ξ", "动压(Pa)", "△Pj(Pa)", "△Py+△Pj(Pa)"],
                [49, 90, 60, 66, 80, 80, 90, 75, 90, 90, 100],
            )
        return (
            ["序号", "风量(m^3/h)", "管宽(mm)", "管高(mm)", "管长(m)", "ν(m/s)",
             "R(Pa/m)", "△Py(Pa)", "ξ", "动压(Pa)", "△Pj(Pa)", "△Py+△Pj(Pa)"],
            [49, 90, 60, 80, 66, 80, 80, 90, 75, 90, 90, 100],
        )

    def apply_size_delegates():
        """风管尺寸列：内置标准规格下拉，可手工填写。"""
        if circle_rb.isChecked():
            table.setItemDelegateForColumn(2, SizeDelegate(DUCT_ROUND_SIZES, table))
            table.setItemDelegateForColumn(3, QStyledItemDelegate(table))
        else:
            table.setItemDelegateForColumn(2, SizeDelegate(DUCT_RECT_SIZES, table))
            table.setItemDelegateForColumn(3, SizeDelegate(DUCT_RECT_SIZES, table))

    cols, widths = air_columns()
    table = make_table(cols, widths)
    apply_size_delegates()
    root.addWidget(table, 1)

    # 截面形状变化时表头与尺寸下拉随之联动
    def refresh_columns(*_):
        cols, widths = air_columns()
        apply_columns(table, cols, widths)
        apply_size_delegates()

    circle_rb.toggled.connect(refresh_columns)
    rect_rb.toggled.connect(refresh_columns)

    refs = {
        "circle": circle_rb, "table": table,
        "p": edit_p, "t": edit_t, "rh": edit_rh,
        "coef": edit_coef, "rough": cb_rough, "visc": edit_visc, "rho": edit_rho,
    }
    return page, refs


class _CalculationProgress(QProgressDialog):
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.cancel()
            event.accept()
        else:
            super().keyPressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(QIcon(ICON_PATH))

        central = QWidget(self)
        self.setCentralWidget(central)

        self.tab_bar = QTabBar(central)
        self.tab_bar.addTab("水管")
        self.tab_bar.addTab("风管")

        self.stack = QStackedWidget(central)
        water_page, self.water_refs = build_water_page()
        air_page, self.air_refs = build_air_page()
        self.stack.addWidget(water_page)
        self.stack.addWidget(air_page)

        water_page.layout().activate()
        air_page.layout().activate()
        page_w = max(PAGE_W,
                     water_page.layout().minimumSize().width(),
                     air_page.layout().minimumSize().width())
        page_h = max(water_page.sizeHint().height(), air_page.sizeHint().height())

        self.tab_bar.setGeometry(8, 4, page_w, 26)
        self.stack.setGeometry(8, 30, page_w, page_h)

        btn_y = 30 + page_h + 8
        add_button(central, "计算", 12, btn_y, 78, 36).clicked.connect(self.on_calc)
        add_button(central, "导出为Excel...", 98, btn_y, 140, 36).clicked.connect(self.on_export)
        self.setFixedSize(page_w + 16, btn_y + 36 + 8)

        self.tab_bar.currentChanged.connect(self.stack.setCurrentIndex)

        # 结果表的右键菜单；局部阻力系数窗口仅在水管页双击 ξ 打开
        self._bind_table(self.water_refs["table"], xi_dialog=True)
        self._bind_table(self.air_refs["table"], xi_dialog=False)

    # ---------- 结果表：右键菜单 / 局部阻力系数 ----------

    def _bind_table(self, table, xi_dialog):
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(lambda pos, t=table: self._show_table_menu(t, pos))
        if xi_dialog:
            table.viewport().installEventFilter(self)
        # 与菜单提示一致的快捷键（表格获得焦点时生效，避免抢占输入框按键）
        for keys, slot in (
            ("Alt+N", lambda: self._row_op(table, "new")),
            ("Alt+Insert", lambda: self._row_op(table, "insert")),
            ("Alt+Delete", lambda: self._row_op(table, "delete")),
            ("Alt+Up", lambda: self._row_op(table, "up")),
            ("Alt+Down", lambda: self._row_op(table, "down")),
            ("Alt+Home", lambda: self._row_op(table, "top")),
            ("Alt+End", lambda: self._row_op(table, "bottom")),
        ):
            sc = QShortcut(keys, table)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(slot)

    def eventFilter(self, obj, event):
        """双击 ξ 单元格打开「局部阻力系数计算」，同时阻止进入单元格编辑。"""
        if event.type() == QEvent.MouseButtonDblClick:
            table = self.water_refs["table"]
            if obj is table.viewport():
                pos = event.position().toPoint()
                row = table.rowAt(pos.y())
                col = table.columnAt(pos.x())
                if row >= 0 and col >= 0:
                    item = table.horizontalHeaderItem(col)
                    if item and item.text().startswith("ξ"):
                        table.setCurrentCell(row, col)
                        show_local_dialog(self, table, row, col)
                        return True
        return super().eventFilter(obj, event)

    def _show_table_menu(self, table, pos):
        row = table.rowAt(pos.y())
        if row >= 0:
            table.setCurrentCell(row, max(0, table.currentColumn()))
        menu = QMenu(table)
        entries = [
            ("新建(&N)", "Alt+N", "new"),
            None,
            ("插入(&I)", "Alt+Insert", "insert"),
            ("删除(&I)", "Alt+Delete", "delete"),
            None,
            ("上移(&I)", "Alt+Up", "up"),
            ("下移(&I)", "Alt+Down", "down"),
            None,
            ("最上(&I)", "Alt+Home", "top"),
            ("最下(&I)", "Alt+End", "bottom"),
        ]
        for entry in entries:
            if entry is None:
                menu.addSeparator()
                continue
            text, key, op = entry
            act = menu.addAction(f"{text}\t{key}")
            act.triggered.connect(lambda _=False, o=op, t=table: self._row_op(t, o))
        menu.exec(table.mapToGlobal(pos))

    def _row_op(self, table, op):
        """结果表行操作：新建/插入/删除/上移/下移/最上/最下。"""
        cols = table.columnCount()
        rows = []
        for r in range(table.rowCount()):
            first = table.item(r, 0)
            if first and first.text() == "小计":
                continue
            rows.append([table.item(r, c).text() if table.item(r, c) else "" for c in range(cols)])
        if not rows:
            rows = [[""] * cols]

        cur = table.currentRow()
        if cur < 0 or cur >= len(rows):
            cur = len(rows) - 1

        if op == "new":
            rows = [[""] * cols]
            cur = 0
        elif op == "insert":
            rows.insert(cur, [""] * cols)
        elif op == "delete":
            if len(rows) > 1:
                rows.pop(cur)
            else:
                rows[cur] = [""] * cols
        elif op == "up" and cur > 0:
            rows[cur - 1], rows[cur] = rows[cur], rows[cur - 1]
            cur -= 1
        elif op == "down" and cur < len(rows) - 1:
            rows[cur + 1], rows[cur] = rows[cur], rows[cur + 1]
            cur += 1
        elif op == "top" and cur > 0:
            rows.insert(0, rows.pop(cur))
            cur = 0
        elif op == "bottom" and cur < len(rows) - 1:
            rows.append(rows.pop(cur))
            cur = len(rows) - 1

        table.setRowCount(len(rows))
        for r, values in enumerate(rows):
            for c in range(cols):
                table.setItem(r, c, QTableWidgetItem(values[c]))
            table.item(r, 0).setText(str(r + 1))
        table.setCurrentCell(cur, max(0, table.currentColumn()))

    # ---------- 计算 ----------

    def on_calc(self):
        calculate = self.calc_water if self.stack.currentIndex() == 0 else self.calc_air
        table = (self.water_refs if self.stack.currentIndex() == 0 else self.air_refs)["table"]
        progress = _CalculationProgress("正在计算，按 Esc 取消", "取消", 0, table.rowCount(), self)
        progress.setWindowTitle("水力计算")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoReset(False)
        progress.show()
        QApplication.processEvents()
        changes = {}
        try:
            if progress.wasCanceled():
                return
            for row in calculate(changes):
                if row and row % 32 == 0:
                    progress.setValue(row)
                    if progress.wasCanceled():
                        return
            if progress.wasCanceled():
                return
            if changes and max(row for row, _ in changes) >= table.rowCount():
                table.insertRow(table.rowCount())
            for (row, col), value in changes.items():
                table.setItem(row, col, QTableWidgetItem(value))
        finally:
            progress.reset()
            progress.deleteLater()

    def on_export(self):
        """把当前页签的结果表导出为 Excel。"""
        water_tab = self.stack.currentIndex() == 0
        table = self.water_refs["table"] if water_tab else self.air_refs["table"]
        default_name = "水管水力计算.xlsx" if water_tab else "风管水力计算.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出为 Excel", default_name,
                                              "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        headers = [bilingual_header(table.horizontalHeaderItem(col).text())
                   for col in range(table.columnCount())]
        rows = [headers]
        for row in range(table.rowCount()):
            values = [self._text(table, row, col) for col in range(table.columnCount())]
            if values[0] == "小计":
                values[0] = "小计\nSubtotal"
            rows.append(values)
        try:
            if export_file_task(self, "导出水力结果", "hydraulic_xlsx", path, rows=rows) is None:
                return
            QMessageBox.information(self, "导出完成", f"已导出到：\n{path}")
        except (OSError, TaskFailed) as exc:
            QMessageBox.warning(self, "导出失败", chinese_message(exc))

    @staticmethod
    def _text(table, r, c):
        item = table.item(r, c)
        return item.text().strip() if item else ""

    @staticmethod
    def _num(text):
        try:
            return float(text)
        except (TypeError, ValueError):
            return 0.0

    def calc_water(self, changes):
        refs = self.water_refs
        table = refs["table"]
        mode = "v" if refs["mode"].currentIndex() == 0 else "d"
        control = "v" if refs["ctrl_v"].isChecked() else "r"
        by_load = refs["basis_load"].isChecked()
        dt = abs(self._num(refs["ts"].text()) - self._num(refs["tr"].text()))
        visc = self._num(refs["visc"].text()) * 1e-6
        rho = self._num(refs["rho"].text())
        rough = self._num(refs["rough"].currentText()) * 1e-3
        rmax = self._num(refs["rmax"].text())
        load_unit = refs["load_unit"].currentText()
        flow_unit = refs["flow_unit"].currentText()

        sum_load = sum_flow = sum_len = sum_dpy = sum_xi = sum_dpj = sum_total = 0.0
        data_rows = 0

        for r in range(table.rowCount()):
            yield r
            if self._text(table, r, 0) == "小计":
                continue
            c_load = self._text(table, r, 1)
            c_flow = self._text(table, r, 2)
            if not c_load and not c_flow:
                continue
            data_rows += 1
            if not self._text(table, r, 0):
                changes[r, 0] = str(data_rows)

            if by_load:
                load_kw = self._num(c_load) * (0.001 if load_unit == "W" else 1.0)
                flow_kg_h = calc.LOAD_TO_FLOW * load_kw / dt if dt > 0 else 0.0
                changes[r, 2] = f"{calc.kg_h_to_flow(flow_kg_h, flow_unit, rho):.15g}"
            else:
                flow_kg_h = calc.flow_to_kg_h(self._num(c_flow), flow_unit, rho)
                load_kw = flow_kg_h * dt / calc.LOAD_TO_FLOW
                changes[r, 1] = f"{load_kw:.4f}"

            dn_name = self._text(table, r, 3)
            dn_index = 0
            for i, row in enumerate(STEEL_DN):
                if row[0] == dn_name:
                    dn_index = i
                    break

            length = self._num(self._text(table, r, 4))
            xi = self._num(self._text(table, r, 8))

            res = calc.water_row(load_kw, flow_kg_h, dn_index, length, xi, rho, visc,
                                 rough, mode, control, rmax)
            if mode == "d":
                changes[r, 3] = STEEL_DN[res["dn_index"]][0]

            changes[r, 5] = f"{res['v']:.3f}"
            changes[r, 6] = f"{res['r']:.3f}"
            changes[r, 7] = f"{res['dpy']:.3f}"
            changes[r, 9] = f"{res['dyn']:.3f}"
            changes[r, 10] = f"{res['dpj']:.3f}"
            changes[r, 11] = f"{res['total']:.3f}"

            sum_load += load_kw
            sum_flow += calc.kg_h_to_flow(flow_kg_h, flow_unit, rho)
            sum_len += length
            sum_dpy += res["dpy"]
            sum_xi += xi
            sum_dpj += res["dpj"]
            sum_total += res["total"]

        if data_rows:
            self._stage_sum_row(table, changes, [
                "小计", f"{sum_load:.4f}", f"{sum_flow:.15g}", "", f"{sum_len:.3f}",
                "", "", f"{sum_dpy:.3f}", f"{sum_xi:.3f}", "", f"{sum_dpj:.3f}", f"{sum_total:.3f}",
            ])

    def calc_air(self, changes):
        refs = self.air_refs
        table = refs["table"]
        circular = refs["circle"].isChecked()
        visc = self._num(refs["visc"].text()) * 1e-6
        rho = self._num(refs["rho"].text())
        rough = self._num(refs["rough"].currentText()) * 1e-3
        coef = self._num(refs["coef"].text())

        sum_flow = sum_len = sum_dpy = sum_xi = sum_dpj = sum_total = 0.0
        data_rows = 0

        for r in range(table.rowCount()):
            yield r
            if self._text(table, r, 0) == "小计":
                continue
            c_flow = self._text(table, r, 1)
            if not c_flow:
                continue
            data_rows += 1
            if not self._text(table, r, 0):
                changes[r, 0] = str(data_rows)

            flow = self._num(c_flow)
            if circular:
                diameter = self._num(self._text(table, r, 2))
                width = height = 0.0
                length = self._num(self._text(table, r, 3))
                xi = self._num(self._text(table, r, 7))
                base = 4
            else:
                width = self._num(self._text(table, r, 2))
                height = self._num(self._text(table, r, 3))
                diameter = 0.0
                length = self._num(self._text(table, r, 4))
                xi = self._num(self._text(table, r, 8))
                base = 5

            res = calc.air_row(flow, width, height, diameter, length, xi,
                               rho, visc, rough, coef, circular)
            changes[r, base] = f"{res['v']:.3f}"
            changes[r, base + 1] = f"{res['r']:.3f}"
            changes[r, base + 2] = f"{res['dpy']:.3f}"
            changes[r, base + 4] = f"{res['dyn']:.3f}"
            changes[r, base + 5] = f"{res['dpj']:.3f}"
            changes[r, base + 6] = f"{res['total']:.3f}"

            sum_flow += flow
            sum_len += length
            sum_dpy += res["dpy"]
            sum_xi += xi
            sum_dpj += res["dpj"]
            sum_total += res["total"]

        if data_rows:
            flow_text = f"{sum_flow:.15g}"
            if circular:
                values = ["小计", flow_text, "", f"{sum_len:.3f}", "", "",
                          f"{sum_dpy:.3f}", f"{sum_xi:.3f}", "", f"{sum_dpj:.3f}", f"{sum_total:.3f}"]
            else:
                values = ["小计", flow_text, "", "", f"{sum_len:.3f}", "", "",
                          f"{sum_dpy:.3f}", f"{sum_xi:.3f}", "", f"{sum_dpj:.3f}", f"{sum_total:.3f}"]
            self._stage_sum_row(table, changes, values)

    @staticmethod
    def _stage_sum_row(table, changes, values):
        last = table.rowCount() - 1
        row = last if last >= 0 and MainWindow._text(table, last, 0) == "小计" else last + 1
        for col, value in enumerate(values):
            changes[row, col] = value


def main():
    app = QApplication(sys.argv)
    install_chinese(app)
    app.setApplicationName(APP_TITLE)
    app.setWindowIcon(QIcon(ICON_PATH))
    app.setFont(QFont("Microsoft YaHei UI", 9))
    win = MainWindow()
    if "--tab=air" in sys.argv:
        win.tab_bar.setCurrentIndex(1)
        win.stack.setCurrentIndex(1)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
