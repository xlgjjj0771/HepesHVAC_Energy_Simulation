"""系统拓扑画布：设备卡片、位置与关系示意线。"""

import copy
import json
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView, QMenu

from app.domain import schema
from app.domain.categories import KIND_LABELS
from app.ui.device_tree import DEVICE_MIME

FILL = {"chiller": "#dbeafe", "chw_pump": "#dcfce7", "cw_pump": "#ccfbf1",
        "tower": "#fef3c7", "terminal": "#fee2e2"}
ACCENT = {"chiller": "#1d4ed8", "chw_pump": "#15803d", "cw_pump": "#0f766e",
          "tower": "#b45309", "terminal": "#dc2626"}
# 设备卡片底图：键为分类路径，值为 app/ui/resources/devices 下的图片文件名。
DEVICE_IMAGES = {
    "水冷|定频|螺杆": "水冷、定频、变频螺杆式冷水机组.png",
    "水冷|定频|离心": "水冷、定频、变频离心式冷水机组.png",
    "水冷|变频|螺杆": "水冷变频螺杆式冷水机组.png",
    "水冷|变频|离心": "水冷变频离心式冷水机组.png",
    "水冷|变频|悬浮": "水冷变频磁悬浮冷水机组.png",
    "立式": "立式水泵.png",
    "卧式": "卧式水泵.png",
    "开式|横流": "开式、闭式横流冷却塔.png",
    "闭式|横流": "开式、闭式横流冷却塔.png",
    "开式|逆流": "开式、闭式逆流冷却塔.png",
    "闭式|逆流": "开式、闭式逆流冷却塔.png",
}
# 底图上的文字遮罩：取卡片原配色 80% 叠加，保留配色同时让底图更淡。
TEXT_MASK_ALPHA = 204
PERFORMANCE_COMMANDS = (("download_template", "下载性能模板"),
                        ("import_performance", "导入设备性能表"),
                        ("export_performance", "导出设备性能"))
LOAD_COMMANDS = (("generate_load", "生成测试负荷"),
                 ("download_load_template", "下载负荷模板"),
                 ("import_load", "导入建筑负荷"),
                 ("export_load", "导出目前建筑负荷"))
ZOOM_STEP = 1.2
MIN_SCALE, MAX_SCALE = 0.4, 3.0
SELECTED_WIDTH = 7.0  # 常态 1.4 的 5 倍，让选中的卡片在画布上明显区分
# 参数完整卡片的光晕：由外向内叠加主题色描边（线宽, 透明度），最细一档紧贴卡片边框。
GLOW_STROKES = ((20, 22), (14, 38), (8, 60))
GLOW_OUTER = max(width for width, _alpha in GLOW_STROKES) / 2
ALIGN_COMMANDS = (("align_left", "左对齐"), ("align_center_x", "水平居中"),
                  ("align_right", "右对齐"), ("align_top", "顶端对齐"),
                  ("align_center_y", "垂直居中"), ("align_bottom", "底端对齐"),
                  ("distribute_x", "横向分布"), ("distribute_y", "纵向分布"))
# 一键整理的列顺序：末端负荷 → 冷冻水泵 → 冷水机组 → 冷却水泵 → 冷却塔。
LAYOUT_COLUMNS = ("terminal", "chw_pump", "chiller", "cw_pump", "tower")
LAYOUT_ORIGIN = 40
LAYOUT_COLUMN_GAP = 135
LAYOUT_ROW_GAP = 45
LINK_LINE_GAP = 12
# 与控制模式选择卡共用色值：冷冻侧绿／深蓝灰，冷却侧深蓝灰／青蓝。
CHW_LINK_COLORS = ("#22c55e", "#475569")
CW_LINK_COLORS = ("#475569", "#06b6d4")
LINK_GROUPS = (("terminal", "chw_pump", None),
               ("chw_pump", "chiller", "chiller_chw_pump_link"),
               ("chiller", "cw_pump", "chiller_cw_pump_link"),
               ("cw_pump", "tower", "chiller_tower_link"))


def device_commands(device):
    """卡片右键菜单里的设备命令（负荷入口与性能入口互斥）。"""
    commands = list(LOAD_COMMANDS if device["kind"] == "terminal" else PERFORMANCE_COMMANDS)
    if (device.get("performance") or {}).get("retained_file"):
        commands.append(("restore_performance", "恢复归档性能"))
    return commands


def _resource_dir():
    """图片资源目录：源码运行取 app/ui/resources/devices，冻结后取可执行文件同级。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "resources" / "devices"
    return Path(__file__).resolve().parent / "resources" / "devices"


_IMAGE_CACHE = {}


def _device_image(device):
    """按设备分类取卡片底图；无对应图片或读取失败时返回 None。"""
    name = DEVICE_IMAGES.get(device.get("category_path") or "")
    if not name:
        return None
    if name not in _IMAGE_CACHE:
        path = _resource_dir() / name
        _IMAGE_CACHE[name] = QPixmap(str(path)) if path.is_file() else QPixmap()
    pixmap = _IMAGE_CACHE[name]
    return None if pixmap.isNull() else pixmap


class DeviceItem(QGraphicsItem):
    WIDTH, HEIGHT = 180, 92
    # 画笔以路径为中心向外扩，选中边框与光晕会溢出卡片本体，重绘区域必须留出余量。
    MARGIN = max(SELECTED_WIDTH / 2, GLOW_OUTER) + 1

    def __init__(self, device, on_open=None, on_delete=None, on_move=None, on_command=None,
                 *, audit_action=None):
        super().__init__()
        self.device = device
        self.on_open = on_open
        self.on_delete = on_delete
        self.on_move = on_move
        self.on_command = on_command
        self.audit_action = audit_action
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable |
                      QGraphicsItem.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setToolTip(self._tooltip())

    def boundingRect(self):
        return QRectF(-self.MARGIN, -self.MARGIN,
                      self.WIDTH + 2 * self.MARGIN, self.HEIGHT + 2 * self.MARGIN)

    def shape(self):
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self.WIDTH, self.HEIGHT), 8, 8)
        return path

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QPainter.Antialiasing)
        device = self.device
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self.WIDTH, self.HEIGHT).adjusted(1, 1, -1, -1), 8, 8)
        if _complete(device):
            # 参数完整：沿卡片外缘绘制主题色光晕；内部被后续底色覆盖。
            glow_color = QColor(ACCENT[device["kind"]])
            for width, alpha in GLOW_STROKES:
                glow_color.setAlpha(alpha)
                painter.setPen(QPen(glow_color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.drawPath(path)
        base = QColor("#f1f5f9" if device.get("standby") else FILL[device["kind"]])
        image = _device_image(device)
        if image is None:
            painter.fillPath(path, QBrush(base))
        else:
            # 底图铺满卡片并裁剪到圆角，再用原配色半透明叠加，保持原有配色。
            painter.save()
            painter.setClipPath(path)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(QRectF(0, 0, self.WIDTH, self.HEIGHT), image,
                               QRectF(image.rect()))
            painter.restore()
            mask = QColor(base)
            mask.setAlpha(TEXT_MASK_ALPHA)
            painter.fillPath(path, QBrush(mask))
        pen = QPen(QColor(ACCENT[device["kind"]]), 1.4)
        if device.get("standby"):
            pen.setStyle(Qt.DashLine)
        if not _complete(device):
            pen = QPen(QColor("#ea580c"), 2.0)
        if self.isSelected():
            pen = QPen(QColor("#111827"), SELECTED_WIDTH)
        painter.setPen(pen)
        painter.drawPath(path)

        painter.setPen(QColor("#111827"))
        font = QFont()
        font.setBold(True)
        font.setPointSize(11)
        painter.setFont(font)
        painter.drawText(QRectF(10, 8, self.WIDTH - 20, 20), Qt.AlignLeft,
                         device["id"] + ("　备用" if device.get("standby") else ""))
        font.setBold(False)
        font.setPointSize(8)
        painter.setFont(font)
        painter.setPen(QColor("#374151"))
        painter.drawText(QRectF(10, 26, self.WIDTH - 20, 16), Qt.AlignLeft,
                         device.get("model_name") or
                         ("冷负荷数据入口" if device["kind"] == "terminal" else "未填写型号"))
        grade = (device.get("performance") or {}).get("grade") or "—"
        painter.drawText(QRectF(10, 42, self.WIDTH - 20, 16), Qt.AlignLeft,
                         f"{device.get('category_path') or '—'}  模型等级：{grade}")
        painter.setPen(QColor("#6b7280"))
        painter.drawText(QRectF(10, 58, self.WIDTH - 20, 16), Qt.AlignLeft,
                         KIND_LABELS[device["kind"]])
        painter.drawText(QRectF(10, 74, self.WIDTH - 20, 16), Qt.AlignLeft,
                         "参数完整" if _complete(device) else "参数待补全")

    def mouseDoubleClickEvent(self, event):
        if self.on_open:
            self.on_open(self.device["id"])
        event.accept()

    def build_menu(self):
        menu = QMenu()
        if self.device["kind"] != "terminal":
            menu.addAction("配置设备参数")
            menu.addAction("复制设备")
            menu.addSeparator()
        for _command, label in device_commands(self.device):
            menu.addAction(label)
        menu.addSeparator()
        menu.addAction("删除设备")
        if self.audit_action is not None:
            menu.addSeparator()
            menu.addAction(self.audit_action)
        return menu

    def build_multi_menu(self, count):
        """多选菜单：对齐（含分布）与批量删除；分布至少需要 3 台。"""
        menu = QMenu()
        align = menu.addMenu("对齐")
        for command, label in ALIGN_COMMANDS:
            action = align.addAction(label)
            action.setEnabled(count >= 3 or not command.startswith("distribute"))
        menu.addSeparator()
        menu.addAction(f"删除选中设备（{count} 台）")
        if self.audit_action is not None:
            menu.addSeparator()
            menu.addAction(self.audit_action)
        return menu

    def selected_siblings(self):
        """同场景内被选中的设备卡片，按编号排序，保证对齐结果可复现。"""
        scene = self.scene()
        if scene is None:
            return [self]
        items = [item for item in scene.selectedItems() if isinstance(item, DeviceItem)]
        return sorted(items, key=lambda item: item.device["id"]) or [self]

    def contextMenuEvent(self, event):
        selected = self.selected_siblings()
        if self not in selected:
            # 右键未选中的卡片：先独占选中它，与 Office 的选择对象行为一致。
            if self.scene() is not None:
                self.scene().clearSelection()
            self.setSelected(True)
            selected = [self]
        if len(selected) > 1:
            menu = self.build_multi_menu(len(selected))
            chosen = menu.exec(event.screenPos())
            if chosen is None:
                return
            label = chosen.text()
            if label.startswith("删除选中"):
                if self.on_command:
                    self.on_command(None, "delete_selected")
                return
            command = {text: name for name, text in ALIGN_COMMANDS}.get(label)
            if command and self.on_command:
                self.on_command(None, command)
            return
        menu = self.build_menu()
        chosen = menu.exec(event.screenPos())
        if chosen is None:
            return
        label = chosen.text()
        if label == "配置设备参数":
            if self.on_open:
                self.on_open(self.device["id"])
            return
        if label == "复制设备":
            if self.on_command:
                self.on_command(self.device["id"], "copy_device")
            return
        if label == "删除设备":
            if self.on_delete:
                self.on_delete(self.device["id"])
            return
        command = {text: name for name, text in device_commands(self.device)}.get(label)
        if command and self.on_command:
            self.on_command(self.device["id"], command)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged and self.on_move:
            self.on_move(self.device["id"], value.x(), value.y())
        return super().itemChange(change, value)

    def _tooltip(self):
        params = self.device.get("params") or {}
        lines = [f"{KIND_LABELS[self.device['kind']]} {self.device['id']}"]
        lines.append(f"分类：{self.device.get('category_path') or '—'}")
        for key in schema.REQUIRED_KIND_KEYS[self.device["kind"]]:
            lines.append(f"{key}：{params.get(key, '—')}")
        return "\n".join(lines)


def _complete(device):
    params = device.get("params") or {}
    for key in schema.REQUIRED_KIND_KEYS[device["kind"]]:
        value = params.get(key)
        if not isinstance(value, (int, float)) or value <= 0:
            return False
    return True


class DeviceCanvas(QGraphicsView):
    def __init__(self, on_open, on_delete, on_drop=None, on_command=None, parent=None,
                 *, audit_action=None):
        super().__init__(parent)
        self.on_open = on_open
        self.on_delete = on_delete
        self.on_drop = on_drop
        self.on_command = on_command
        self.audit_action = audit_action
        self.clipboard = None
        self._links = []
        self._project = None
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setBackgroundBrush(QBrush(QColor("#f8fafc")))
        self.setMinimumSize(520, 420)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_clipboard(self, device):
        """记住一台设备用于粘贴；深拷贝避免剪贴板随原设备后续修改漂移。"""
        self.clipboard = copy.deepcopy(device)

    def build_context_menu(self):
        """画布空白处菜单：保存、粘贴、预检与审核及缩放。"""
        menu = QMenu(self)
        menu.addAction("保存系统配置")
        paste_action = menu.addAction("粘贴设备")
        paste_action.setEnabled(self.clipboard is not None)
        if self.audit_action is not None:
            menu.addAction(self.audit_action)
        menu.addSeparator()
        menu.addAction("放大")
        menu.addAction("缩小")
        return menu

    def contextMenuEvent(self, event):
        # 命中设备卡片时交回场景，由卡片弹出自己的菜单。
        if self.itemAt(event.pos()) is not None:
            super().contextMenuEvent(event)
            return
        menu = self.build_context_menu()
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        label = chosen.text()
        if label == "放大":
            self.zoom_in()
        elif label == "缩小":
            self.zoom_out()
        elif self.on_command and label in {"保存系统配置", "粘贴设备"}:
            self.on_command(None, "save_project" if label == "保存系统配置" else "paste_device")

    def zoom_in(self):
        self._apply_zoom(ZOOM_STEP)

    def zoom_out(self):
        self._apply_zoom(1 / ZOOM_STEP)

    def _apply_zoom(self, factor):
        target = self.transform().m11() * factor
        if MIN_SCALE <= target <= MAX_SCALE:
            self.scale(factor, factor)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            super().wheelEvent(event)
            return
        point = event.position().toPoint()
        scene_point = self.mapToScene(point)
        self._apply_zoom(ZOOM_STEP ** (delta / 120))
        shift = self.mapToScene(point) - scene_point
        scale = self.transform().m11()
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - round(shift.x() * scale))
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() - round(shift.y() * scale))
        event.accept()

    def keyPressEvent(self, event):
        items = self.selected_device_items()
        if event.matches(QKeySequence.Copy) and len(items) == 1 and items[0].device["kind"] != "terminal":
            if self.on_command:
                self.on_command(items[0].device["id"], "copy_device")
                event.accept()
                return
        elif event.matches(QKeySequence.Paste) and self.clipboard is not None:
            if self.on_command:
                self.on_command(None, "paste_device")
                event.accept()
                return
        elif event.key() == Qt.Key_Delete and items:
            if self.on_command:
                self.on_command(None, "delete_selected")
                event.accept()
                return
        super().keyPressEvent(event)

    def auto_layout(self):
        """一键整理：按固定列序把全部卡片排成有序矩阵，各列纵向居中。"""
        items = [item for item in self.scene_.items() if isinstance(item, DeviceItem)]
        columns = []
        for kind in LAYOUT_COLUMNS:
            column = sorted((item for item in items if item.device["kind"] == kind),
                            key=lambda item: item.device["id"])
            if column:
                columns.append(column)
        if not columns:
            return
        row_step = DeviceItem.HEIGHT + LAYOUT_ROW_GAP
        col_step = DeviceItem.WIDTH + LAYOUT_COLUMN_GAP
        rows = max(len(column) for column in columns)
        for index, column in enumerate(columns):
            x = LAYOUT_ORIGIN + index * col_step
            top = LAYOUT_ORIGIN + (rows - len(column)) * row_step / 2
            for row, item in enumerate(column):
                item.setPos(QPointF(x, top + row * row_step))
        self.scene_.setSceneRect(self.scene_.itemsBoundingRect().adjusted(-40, -40, 200, 200))
        self._draw_links()

    def auto_connect(self):
        """整理卡片后，根据工程关系生成拓扑示意线。"""
        if self._project is None:
            return
        self._project.setdefault("ui", {})["show_canvas_links"] = True
        self.auto_layout()
        self._draw_links()

    def clear_links(self):
        if self._project is not None:
            self._project.setdefault("ui", {})["show_canvas_links"] = False
        self._remove_links()

    def _remove_links(self):
        for item in self._links:
            self.scene_.removeItem(item)
        self._links.clear()

    def _draw_links(self):
        self._remove_links()
        if not self._project or not self._project.get("ui", {}).get("show_canvas_links"):
            return
        cards = {item.device["id"]: item for item in self.scene_.items()
                 if isinstance(item, DeviceItem)}
        system = self._project.get("system") or {}
        for left_kind, right_kind, mode_key in LINK_GROUPS:
            colors = CHW_LINK_COLORS if right_kind in ("chw_pump", "chiller") else CW_LINK_COLORS
            left_cards = [item for item in cards.values() if item.device["kind"] == left_kind]
            right_cards = [item for item in cards.values() if item.device["kind"] == right_kind]
            if not left_cards or not right_cards:
                continue
            if mode_key is None or system.get(mode_key) == "公共母管自由组合":
                # 公共节点位于两列设备的水平中点、最低卡片的下方。
                x = (sum(item.pos().x() + DeviceItem.WIDTH / 2 for item in left_cards) / len(left_cards)
                     + sum(item.pos().x() + DeviceItem.WIDTH / 2 for item in right_cards) / len(right_cards)) / 2
                y = max(item.pos().y() + DeviceItem.HEIGHT for item in left_cards + right_cards) + 36
                node = QPointF(x, y)
                for offset, color in ((0, colors[0]), (LINK_LINE_GAP, colors[1])):
                    dot = self.scene_.addEllipse(x + offset - 3, y + offset - 3, 6, 6,
                                                 QPen(QColor(color), 2), QBrush(QColor("#ffffff")))
                    dot.setToolTip(f"{KIND_LABELS[left_kind]}—{KIND_LABELS[right_kind]}公共节点（拓扑示意）")
                    dot.setZValue(-1)
                    self._links.append(dot)
                for card in left_cards + right_cards:
                    start_x = card.pos().x() + (DeviceItem.WIDTH if card in left_cards else 0)
                    start = QPointF(start_x, card.pos().y() + DeviceItem.HEIGHT / 2)
                    self._add_link(start, node, colors,
                                   QPointF(x + LINK_LINE_GAP, y + LINK_LINE_GAP))
            else:
                for chiller in (item for item in cards.values() if item.device["kind"] == "chiller"):
                    bindings = chiller.device.get("bindings") or {}
                    if right_kind == "tower":
                        source = cards.get(bindings.get("cwp"))
                        identifiers = schema.tower_ids(bindings.get("ct"))
                    else:
                        source = chiller if left_kind == "chiller" else cards.get(bindings.get("chwp"))
                        identifiers = ([chiller.device["id"]] if right_kind == "chiller"
                                       else [bindings.get("cwp")])
                    if source is None or source.device["kind"] != left_kind:
                        continue
                    for identifier in identifiers:
                        target = cards.get(identifier)
                        if target is None or target.device["kind"] != right_kind:
                            continue
                        self._add_link(QPointF(source.pos().x() + DeviceItem.WIDTH,
                                               source.pos().y() + DeviceItem.HEIGHT / 2),
                                       QPointF(target.pos().x(),
                                               target.pos().y() + DeviceItem.HEIGHT / 2), colors)
        self.scene_.setSceneRect(self.scene_.itemsBoundingRect().adjusted(-40, -40, 200, 200))

    def _add_link(self, start, end, colors, offset_end=None):
        path = QPainterPath(start)
        middle_x = (start.x() + end.x()) / 2
        path.lineTo(middle_x, start.y())
        path.lineTo(middle_x, end.y())
        path.lineTo(end)
        item = self.scene_.addPath(path, QPen(QColor(colors[0]), 1))
        item.setZValue(-2)
        self._links.append(item)
        # 第二条平行线：横段向下，转折处的垂段向连线行进方向的外侧偏移。
        outer_x = middle_x + (LINK_LINE_GAP if end.x() >= start.x() else -LINK_LINE_GAP)
        second_end = offset_end or QPointF(end.x(), end.y() + LINK_LINE_GAP)
        path = QPainterPath(QPointF(start.x(), start.y() + LINK_LINE_GAP))
        path.lineTo(outer_x, start.y() + LINK_LINE_GAP)
        path.lineTo(outer_x, second_end.y())
        path.lineTo(second_end)
        item = self.scene_.addPath(path, QPen(QColor(colors[1]), 1))
        item.setZValue(-2)
        self._links.append(item)

    def mousePressEvent(self, event):
        # Qt 的卡片只认 Ctrl 多选，这里补上 Shift 点选（切换该卡片的选中状态）。
        if event.modifiers() & Qt.ShiftModifier:
            item = self.itemAt(event.position().toPoint())
            if isinstance(item, DeviceItem):
                item.setSelected(not item.isSelected())
                event.accept()
                return
        super().mousePressEvent(event)

    def selected_device_items(self):
        return sorted((item for item in self.scene_.selectedItems() if isinstance(item, DeviceItem)),
                      key=lambda item: item.device["id"])

    def selected_device_ids(self):
        return [item.device["id"] for item in self.selected_device_items()]

    def align_selected(self, command):
        """按 Office 口径对齐选中卡片；横向／纵向分布要求至少 3 台。"""
        items = self.selected_device_items()
        if len(items) < 2:
            return
        width, height = DeviceItem.WIDTH, DeviceItem.HEIGHT
        spans = [(item.pos().x(), item.pos().y()) for item in items]
        left = min(x for x, _ in spans)
        right = max(x for x, _ in spans)
        top = min(y for _, y in spans)
        bottom = max(y for _, y in spans)
        positions = list(spans)
        if command == "align_left":
            positions = [(left, y) for _, y in spans]
        elif command == "align_right":
            positions = [(right, y) for _, y in spans]
        elif command == "align_center_x":
            center = (left + right + width) / 2
            positions = [(center - width / 2, y) for _, y in spans]
        elif command == "align_top":
            positions = [(x, top) for x, _ in spans]
        elif command == "align_bottom":
            positions = [(x, bottom) for x, _ in spans]
        elif command == "align_center_y":
            center = (top + bottom + height) / 2
            positions = [(x, center - height / 2) for x, _ in spans]
        elif command == "distribute_x":
            if len(items) < 3:
                return
            ordered = sorted(range(len(items)), key=lambda index: spans[index][0])
            first, last = spans[ordered[0]][0], spans[ordered[-1]][0]
            step = (last - first) / (len(items) - 1)
            for rank, index in enumerate(ordered):
                positions[index] = (first + step * rank, spans[index][1])
        elif command == "distribute_y":
            if len(items) < 3:
                return
            ordered = sorted(range(len(items)), key=lambda index: spans[index][1])
            first, last = spans[ordered[0]][1], spans[ordered[-1]][1]
            step = (last - first) / (len(items) - 1)
            for rank, index in enumerate(ordered):
                positions[index] = (spans[index][0], first + step * rank)
        else:
            return
        for item, (x, y) in zip(items, positions):
            item.setPos(QPointF(x, y))
        self.scene_.setSceneRect(self.scene_.itemsBoundingRect().adjusted(-40, -40, 200, 200))

    def dragEnterEvent(self, event):
        if self.on_drop and event.mimeData().hasFormat(DEVICE_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self.on_drop and event.mimeData().hasFormat(DEVICE_MIME):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if not self.on_drop or not event.mimeData().hasFormat(DEVICE_MIME):
            super().dropEvent(event)
            return
        data = json.loads(bytes(event.mimeData().data(DEVICE_MIME)).decode("utf-8"))
        point = self.mapToScene(event.position().toPoint())
        self.on_drop(data["kind"], data["category_path"],
                     point.x() - DeviceItem.WIDTH / 2, point.y() - DeviceItem.HEIGHT / 2)
        event.acceptProposedAction()

    def reload(self, project):
        self.scene_.clear()
        self._links.clear()
        self._project = project
        self._positions = project.setdefault("ui", {}).setdefault("canvas", {})
        for index, device in enumerate(project.get("devices", [])):
            item = DeviceItem(device, self.on_open, self.on_delete, self._remember_position,
                              self.on_command, audit_action=self.audit_action)
            position = self._positions.get(device["id"])
            if position:
                x, y = position
            else:
                x = 40 + (index % 4) * 210
                y = 40 + (index // 4) * 130
                self._positions[device["id"]] = [x, y]
            item.setPos(QPointF(x, y))
            self.scene_.addItem(item)
        self.scene_.setSceneRect(self.scene_.itemsBoundingRect().adjusted(-40, -40, 200, 200))
        self._draw_links()

    def _remember_position(self, device_id, x, y):
        self._positions[device_id] = [x, y]
        self._draw_links()

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        painter.setPen(QPen(QColor("#e5e7eb"), 1))
        step = 40
        left = int(rect.left()) - int(rect.left()) % step
        top = int(rect.top()) - int(rect.top()) % step
        x = left
        while x < rect.right():
            painter.drawLine(x, rect.top(), x, rect.bottom())
            x += step
        y = top
        while y < rect.bottom():
            painter.drawLine(rect.left(), y, rect.right(), y)
            y += step
