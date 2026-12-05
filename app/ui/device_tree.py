"""左侧设备分类树。"""

import json

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QAbstractItemView, QMessageBox, QTreeWidget, QTreeWidgetItem

from app.domain.categories import CHILLER_TREE, PUMP_TREE, TOWER_TREE

DATA_ROLE = Qt.UserRole
DEVICE_MIME = "application/x-lion-device"
# 这些水冷以外的冷源类别尚未参与计算，树上标注“待开发”；分类路径仍用原名。
PENDING_LABELS = {"风冷": "风冷（待开发）", "蒸发冷": "蒸发冷（待开发）",
                  "水地源": "水地源（待开发）"}


class DeviceTree(QTreeWidget):
    add_requested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        # 设备树各级节点统一 11 号字。
        font = self.font()
        font.setPointSize(11)
        self.setFont(font)
        self.setHeaderHidden(True)
        self.setMinimumWidth(150)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)
        self.itemDoubleClicked.connect(self._on_double_click)
        self.reload()

    def reload(self):
        self.clear()
        chiller = QTreeWidgetItem(["冷水机组"])
        self.addTopLevelItem(chiller)
        for first, seconds in CHILLER_TREE.items():
            first_item = QTreeWidgetItem([PENDING_LABELS.get(first, first)])
            chiller.addChild(first_item)
            for second, thirds in seconds.items():
                second_item = QTreeWidgetItem([second])
                first_item.addChild(second_item)
                for third in thirds:
                    leaf = QTreeWidgetItem([third])
                    leaf.setData(0, DATA_ROLE, {
                        "kind": "chiller",
                        "category_path": f"{first}|{second}|{third}",
                        "supported": first == "水冷",
                    })
                    if first != "水冷":
                        leaf.setToolTip(0, "该类别暂不支持计算")
                    second_item.addChild(leaf)
        for title, kind in (("冷冻水泵", "chw_pump"), ("冷却水泵", "cw_pump")):
            top = QTreeWidgetItem([title])
            self.addTopLevelItem(top)
            for leaf_label in PUMP_TREE:
                leaf = QTreeWidgetItem([leaf_label])
                leaf.setData(0, DATA_ROLE, {"kind": kind, "category_path": leaf_label, "supported": True})
                top.addChild(leaf)
        tower = QTreeWidgetItem(["冷却塔"])
        self.addTopLevelItem(tower)
        for first, seconds in TOWER_TREE.items():
            first_item = QTreeWidgetItem([first])
            tower.addChild(first_item)
            for second in seconds:
                leaf = QTreeWidgetItem([second])
                leaf.setData(0, DATA_ROLE, {
                    "kind": "tower", "category_path": f"{first}|{second}", "supported": True})
                first_item.addChild(leaf)
        terminal = QTreeWidgetItem(["末端负荷"])
        terminal.setData(0, DATA_ROLE, {"kind": "terminal", "category_path": "", "supported": True})
        self.addTopLevelItem(terminal)
        self.collapseAll()

    def startDrag(self, supported_actions):
        item = self.currentItem()
        data = item.data(0, DATA_ROLE) if item else None
        if not data or not data.get("supported"):
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(DEVICE_MIME, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)

    def _on_double_click(self, item, column):
        data = item.data(0, DATA_ROLE)
        if not data:
            return
        if not data["supported"]:
            QMessageBox.information(self, "暂不支持",
                                    "风冷 / 蒸发冷 / 水地源设备暂不参与建模计算。")
            return
        self.add_requested.emit(data["kind"], data["category_path"])
