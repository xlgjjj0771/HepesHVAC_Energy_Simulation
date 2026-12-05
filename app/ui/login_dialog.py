"""登录、注册与用户管理对话框。"""

import sys
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox,
                               QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QMenu, QMenuBar, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QToolBar, QVBoxLayout)

from app.ui.localization import chinese_message
from app.services import login_state, user_service

# 登录窗口顶部镜像主窗口的主菜单与快捷工具栏（登录前仅展示、整体禁用）。
MIRROR_MENUS = (("文件", ("新建工程", "打开工程", "工程管理", "保存", "另存为…", None, "退出")),
                ("冷热源系统", ("系统参数", "预检与审核")),
                ("控制模式", ("控制模式", None,
                              ("运行设置", ("运行参数设置…", "负荷-流量指数设置…",
                                            "冷却塔性能系数设置…")),
                              "运行计算", "结果分析…")),
                ("展示", None),
                ("工具", ("湿空气焓湿计算…", "风管、水管水力计算…")))
MIRROR_TOOLBAR = (("新建工程", "新建工程.svg"), ("打开工程", "打开工程.svg"),
                  ("保存", "保存.svg"), ("另存为", "另存为.svg"),
                  ("系统参数", "系统参数.svg"), ("预检与审核", "预检与审核.svg"),
                  ("运行设置", "运行设置.svg"), ("结果分析", "结果分析.svg"))


def _icon_path(name):
    """图标定位：源码运行取 app/ui/resources，冻结后取可执行文件同级 resources。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "resources" / name
    return Path(__file__).resolve().parent / "resources" / name


class RegisterDialog(QDialog):
    """注册新用户；成功后 username 为注册的用户名。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("注册用户")
        self.setMinimumWidth(340)
        self.username = None

        form = QFormLayout()
        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("2~20 位汉字、字母、数字、下划线或短横线")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.confirm_edit = QLineEdit()
        self.confirm_edit.setEchoMode(QLineEdit.Password)
        form.addRow("用户名", self.username_edit)
        form.addRow("密码", self.password_edit)
        form.addRow("确认密码", self.confirm_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("注册")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._register)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def _register(self):
        username = self.username_edit.text().strip()
        password = self.password_edit.text()
        if password != self.confirm_edit.text():
            QMessageBox.warning(self, "注册失败", "两次输入的密码不一致。")
            return
        try:
            user_service.register(username, password)
        except user_service.UserError as exc:
            QMessageBox.warning(self, "注册失败", chinese_message(exc))
            return
        self.username = username
        self.accept()


class LoginDialog(QDialog):
    """登录窗口；登录成功后 username 为当前用户。

    整窗登录页：尺寸与主界面等大，灰色主色调（与标题栏一致），顶端镜像主窗口的
    主菜单与快捷工具栏（登录前禁用），中央登录卡片沿用原有登录控件与逻辑。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("用户登录")
        self.resize(1400, 860)  # 与主界面（MainWindow 1400×860）等大
        self.username = None
        # 灰色主色调取 Windows 标题栏默认灰 #f0f0f0；登录卡片为白色圆角框。
        self.setStyleSheet("QDialog { background: #f0f0f0; }"
                           "QFrame#loginCard { background: #ffffff;"
                           "border: 1px solid #d1d5db; border-radius: 8px; }")

        self._build_chrome()

        form = QFormLayout()
        self.username_edit = QLineEdit()
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.returnPressed.connect(self._login)
        form.addRow("用户名", self.username_edit)
        form.addRow("密码", self.password_edit)
        self.remember_box = QCheckBox("记住我")
        form.addRow("", self.remember_box)
        remembered = login_state.load_state()
        if remembered:
            self.username_edit.setText(remembered["username"])
            self.password_edit.setText(remembered["password"])
            self.remember_box.setChecked(True)

        self.hint = QLabel("请使用已注册账号登录；新用户可点击“注册用户”创建账号。")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#6b7280;")

        self.login_button = QPushButton("登录")
        self.register_button = QPushButton("注册用户…")
        self.quit_button = QPushButton("退出")
        self.login_button.setDefault(True)
        self.login_button.clicked.connect(self._login)
        self.register_button.clicked.connect(self._register)
        self.quit_button.clicked.connect(self.reject)

        row = QHBoxLayout()
        row.addWidget(self.login_button)
        row.addWidget(self.register_button)
        row.addWidget(self.quit_button)

        card = QFrame()
        card.setObjectName("loginCard")
        card.setFixedWidth(420)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(28, 24, 28, 20)
        card_layout.setSpacing(10)
        self.logo_label = QLabel()
        icon = QIcon(str(_icon_path("Lion_Plant_Optimizer.ico")))
        if not icon.isNull():
            self.logo_label.setPixmap(icon.pixmap(QSize(64, 64)))
            self.logo_label.setAlignment(Qt.AlignCenter)
            card_layout.addWidget(self.logo_label)
        card_layout.addLayout(form)
        card_layout.addWidget(self.hint)
        card_layout.addLayout(row)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.menu_bar)
        layout.addWidget(self.tool_bar)
        layout.addStretch(1)
        center = QHBoxLayout()
        center.addStretch(1)
        center.addWidget(card)
        center.addStretch(1)
        layout.addLayout(center)
        layout.addStretch(1)

    def _build_chrome(self):
        """顶端主菜单与快捷工具栏：镜像主窗口结构，登录前仅展示、整体禁用。"""
        self.menu_bar = QMenuBar(self)
        self.menu_bar.addAction(QAction(QIcon(str(_icon_path("Lion_Plant_Optimizer.ico"))),
                                        "", self.menu_bar))
        for title, items in MIRROR_MENUS:
            if items is None:
                self.menu_bar.addAction(QAction(title, self.menu_bar))
            else:
                self.menu_bar.addMenu(self._mirror_menu(title, items))
        self.menu_bar.setEnabled(False)

        self.tool_bar = QToolBar(self)
        self.tool_bar.setMovable(False)
        self.tool_bar.setFloatable(False)
        for text, icon_name in MIRROR_TOOLBAR:
            self.tool_bar.addAction(QAction(QIcon(str(_icon_path(icon_name))), text, self.tool_bar))
        self.tool_bar.setEnabled(False)

    def _mirror_menu(self, title, items):
        menu = QMenu(title, self.menu_bar)
        for item in items:
            if item is None:
                menu.addSeparator()
            elif isinstance(item, tuple):
                menu.addMenu(self._mirror_menu(item[0], item[1]))
            else:
                menu.addAction(QAction(item, menu))
        return menu

    def _login(self):
        username = self.username_edit.text().strip()
        if not username:
            QMessageBox.warning(self, "登录失败", "请输入用户名。")
            return
        if not user_service.authenticate(username, self.password_edit.text()):
            QMessageBox.warning(self, "登录失败", "用户名或密码不正确。")
            self.password_edit.clear()
            self.password_edit.setFocus()
            return
        self.username = username
        if self.remember_box.isChecked():
            try:
                login_state.save_state(username, self.password_edit.text())
            except OSError:
                pass
        else:
            login_state.clear_state()
        self.accept()

    def _register(self):
        dialog = RegisterDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.username_edit.setText(dialog.username)
            self.password_edit.setFocus()
            self.hint.setText(f"已注册用户 {dialog.username}，请输入密码登录。")


class UserAdminDialog(QDialog):
    """超级管理员：查看账号列表，新增用户、重置密码、删除用户。"""

    HEADERS = ("用户名", "创建日期", "类型")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("用户管理")
        self.setMinimumSize(520, 320)

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(list(self.HEADERS))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)

        add_button = QPushButton("新增用户")
        reset_button = QPushButton("重置密码")
        delete_button = QPushButton("删除用户")
        close_button = QPushButton("关闭")
        add_button.clicked.connect(self._add_user)
        reset_button.clicked.connect(self._reset_password)
        delete_button.clicked.connect(self._delete_user)
        close_button.clicked.connect(self.accept)

        row = QHBoxLayout()
        for button in (add_button, reset_button, delete_button):
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("内置超级管理员 hongtaoliu 不能重置密码或删除。"))
        layout.addWidget(self.table, 1)
        layout.addLayout(row)
        self.reload()

    def reload(self):
        users = user_service.list_users()
        self.table.setRowCount(len(users))
        for index, user in enumerate(users):
            self.table.setItem(index, 0, QTableWidgetItem(user["username"]))
            self.table.setItem(index, 1, QTableWidgetItem(user["created"] or "—"))
            kind = QTableWidgetItem("超级管理员" if user["admin"] else "普通用户")
            self.table.setItem(index, 2, kind)
        if users:
            self.table.selectRow(0)

    def _selected_username(self):
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.text() if item is not None else None

    def _add_user(self):
        if RegisterDialog(self).exec() == QDialog.DialogCode.Accepted:
            self.reload()

    def _reset_password(self):
        username = self._selected_username()
        if not username:
            return
        if user_service.is_admin(username):
            QMessageBox.information(self, "重置密码", "内置超级管理员密码固定，不能重置。")
            return
        password, ok = QInputDialog.getText(self, "重置密码", f"{username} 的新密码：",
                                            QLineEdit.Password)
        if not ok:
            return
        try:
            user_service.reset_password(username, password)
        except user_service.UserError as exc:
            QMessageBox.warning(self, "重置失败", chinese_message(exc))
            return
        QMessageBox.information(self, "重置密码", f"已重置 {username} 的密码。")

    def _delete_user(self):
        username = self._selected_username()
        if not username:
            return
        if user_service.is_admin(username):
            QMessageBox.information(self, "删除用户", "内置超级管理员不能删除。")
            return
        answer = QMessageBox.question(self, "删除用户",
                                      f"删除账号 {username}？其工程目录会保留。",
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            user_service.delete_user(username)
        except user_service.UserError as exc:
            QMessageBox.warning(self, "删除失败", chinese_message(exc))
            return
        self.reload()


def login_user(parent=None):
    """弹出登录窗口；登录成功返回用户名，取消或关闭返回 None。"""
    dialog = LoginDialog(parent)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.username
    return None
