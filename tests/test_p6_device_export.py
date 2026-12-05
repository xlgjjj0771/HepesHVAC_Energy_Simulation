"""P6 设备配置及性能导出测试。

覆盖：文件命名规则、两个工作表的内容、未导入性能表时性能表工作表为空、
设备卡片右键菜单包含“导出设备性能”。
"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from openpyxl import load_workbook  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.services import device_export  # noqa: E402
from app.ui.canvas import DeviceItem  # noqa: E402


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def make_chiller(model_name="约克YVWH2500", performance=None):
    return {"id": "CHL-01", "kind": "chiller",
            "category_path": "水冷离心式", "model_name": model_name,
            "standby": False,
            "params": {"额定制冷量": 2500.0, "额定COP": 5.5, "最小负荷率": 20.0,
                       "是否变频冷水机组": "是", "备用设备": "否"},
            "performance": performance or {"source": "default", "file": None},
            "bindings": {"chwp": None, "cwp": None, "ct": None}}


def test_suggest_file_name():
    assert device_export.suggest_file_name(make_chiller()) == \
        "CHL-01-约克YVWH2500-设备配置及参数.xlsx"
    assert device_export.suggest_file_name(make_chiller(model_name="")) == \
        "CHL-01-设备配置及参数.xlsx"
    assert device_export.suggest_file_name(make_chiller(model_name='a/b:c')) == \
        "CHL-01-a_b_c-设备配置及参数.xlsx"


def test_export_without_performance_sheet_empty(tmp_path):
    device = make_chiller()
    target = tmp_path / "out" / "x.xlsx"
    result = device_export.export(device, tmp_path, target)
    assert result["performance"] is False
    assert target.is_file()
    book = load_workbook(target)
    try:
        assert book.sheetnames == ["设备配置参数", "设备性能表"]
        sheet = book["设备配置参数"]
        assert sheet["A1"].value == "参数名称"
        rows = {row[0]: row[1] for row in sheet.iter_rows(min_row=2, values_only=True)}
        assert rows["设备编号"] == "CHL-01"
        assert rows["设备型号"] == "约克YVWH2500"
        assert rows["设备类别"] == "冷水机组"
        assert rows["设备分类"] == "水冷离心式"
        assert rows["额定制冷量"] == 2500.0
        assert rows["额定COP"] == 5.5
        # 表头行不自动换行（openpyxl 存盘后 False 序列化为 None）、左对齐；数据行自动换行、水平+垂直居中
        assert sheet["A1"].alignment.wrap_text is not True
        assert sheet["B1"].alignment.wrap_text is not True
        assert sheet["A1"].alignment.horizontal == "left"
        assert sheet["A2"].alignment.wrap_text is True
        assert sheet["A2"].alignment.horizontal == "center"
        assert sheet["A2"].alignment.vertical == "center"
        assert sheet["B5"].alignment.wrap_text is True
        perf = book["设备性能表"]
        assert perf.max_row == 1, "未导入性能表时性能表工作表应为空"
    finally:
        book.close()


def test_export_with_performance_copies_rows(tmp_path):
    folder = tmp_path / "input" / "Equipment Specification Sheet"
    folder.mkdir(parents=True)
    source = folder / "chiller.csv"
    source.write_text(
        "冷冻水出水温度,冷却水进水温度,部分负荷率,制冷量,COP\n"
        "7,30,100,2500,5.5\n7,30,50,1250,5.8\n",
        encoding="utf-8-sig")
    device = make_chiller(performance={"source": "import", "file": source.name})
    target = tmp_path / "out" / "x.xlsx"
    result = device_export.export(device, tmp_path, target)
    assert result["performance"] is True
    book = load_workbook(target)
    try:
        perf = book["设备性能表"]
        values = [row for row in perf.iter_rows(values_only=True)]
        assert values[0] == ("冷冻水出水温度", "冷却水进水温度", "部分负荷率", "制冷量", "COP")
        # CSV 的 _rows() 返回字符串，Excel 原样写入后仍为文本，转为数值比较
        assert float(values[1][0]) == 7.0
        assert float(values[1][2]) == 100.0
        assert float(values[1][-1]) == 5.5
        assert float(values[2][2]) == 50.0
        # 性能表表头行不自动换行、左对齐，数据行自动换行、水平+垂直居中
        assert perf["A1"].alignment.wrap_text is not True
        assert perf["A1"].alignment.horizontal == "left"
        assert perf["A2"].alignment.wrap_text is True
        assert perf["A2"].alignment.horizontal == "center"
        assert perf["A2"].alignment.vertical == "center"
        assert perf["C3"].alignment.wrap_text is True
    finally:
        book.close()


def test_export_missing_performance_file_is_empty(tmp_path):
    # 性能表文件已被移走时按未导入处理，不中断导出
    device = make_chiller(performance={"source": "import", "file": "missing.csv"})
    target = tmp_path / "out" / "x.xlsx"
    result = device_export.export(device, tmp_path, target)
    assert result["performance"] is False
    assert target.is_file()


def test_canvas_menu_has_export_performance(app):
    item = DeviceItem(make_chiller())
    menu = item.build_menu()
    try:
        labels = [action.text() for action in menu.actions()]
        assert "导出设备性能" in labels
    finally:
        menu.deleteLater()