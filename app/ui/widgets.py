"""通用数值输入控件。"""

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtWidgets import QAbstractSpinBox, QDoubleSpinBox


class NumberBox(QDoubleSpinBox):
    """无微调按钮的数值框；点击即全选，输入直接覆盖原值。"""

    inputChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setButtonSymbols(QAbstractSpinBox.NoButtons)
        # 关闭逐键回写，编辑过程中不重排文本，避免无法清空重输
        self.setKeyboardTracking(False)
        self.lineEdit().installEventFilter(self)
        self.lineEdit().textEdited.connect(lambda _: self.inputChanged.emit())
        self.valueChanged.connect(lambda _: self.inputChanged.emit())

    def pending_value(self):
        """读取当前有效输入，保留失焦或确认时才提交数值的行为。"""
        return self.valueFromText(self.text()) if self.hasAcceptableInput() else self.value()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.selectAll()

    def eventFilter(self, obj, event):
        if obj is self.lineEdit() and event.type() == QEvent.MouseButtonPress \
                and event.button() == Qt.LeftButton:
            # 点击发生在内部编辑框上，等它定位光标后再全选，输入即覆盖
            QTimer.singleShot(0, self.selectAll)
        return super().eventFilter(obj, event)


def highlight_input(widget):
    """在白色输入框上显示 10% 绿色叠加后的颜色。"""
    widget.setStyleSheet("background-color: #e6ffe6;")


def track_numeric_changes(button, editors):
    """根据当前输入与初始值的差异更新数值设置对话框的确认键。"""
    editors = tuple(editors)
    initial = tuple(editor.value() for editor in editors)

    def refresh():
        button.setEnabled(tuple(editor.pending_value() for editor in editors) != initial)

    for editor in editors:
        editor.inputChanged.connect(refresh)
    refresh()


class ReadOnlyValue(NumberBox):
    """自动计算值：灰底、只读、不接收焦点。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setStyleSheet("background-color:#e5e7eb;color:#374151;")
