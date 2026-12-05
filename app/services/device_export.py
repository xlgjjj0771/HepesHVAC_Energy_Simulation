"""设备配置及性能导出：把单台设备的配置参数与性能表写入一个 Excel 文件。

- Sheet「设备配置参数」：设备编号／型号／类别／分类＋设备参数全部键值；
- Sheet「设备性能表」：原样搬运已导入的性能表全部行（含表头）；未导入时为空白。

文件命名：设备编号＋设备型号＋“设备配置及参数”（型号为空时省略该段）。
样式与审核表／运行分析报告一致：微软雅黑、垂直居中、深蓝绿表头 1F4E5F、
浅黄填写区 FFF2CC、细边框 BFBFBF。
"""

import re
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.services import performance_service

# 设备类别中文名（categories.KIND_LABELS 中“chiller”为“主机”，此处按设备层面命名）
KIND_LABELS = {"chiller": "冷水机组", "chw_pump": "冷冻水泵",
               "cw_pump": "冷却水泵", "tower": "冷却塔"}

FONT_NAME = "微软雅黑"
HEADER_FILL = PatternFill("solid", fgColor="1F4E5F")
HEADER_FONT = Font(name=FONT_NAME, bold=True, color="FFFFFF")
VALUE_FILL = PatternFill("solid", fgColor="FFF2CC")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

PERFORMANCE_DIR = "input/Equipment Specification Sheet"

_INVALID_CHARS = re.compile(r'[\\/:*?"<>|]')


def suggest_file_name(device):
    """按“设备编号＋设备型号＋设备配置及参数”生成建议文件名；型号无法用于文件名时省略。"""
    model = re.sub(_INVALID_CHARS, "_", (device.get("model_name") or "").strip())
    if not model:
        return f"{device['id']}-设备配置及参数.xlsx"
    return f"{device['id']}-{model}-设备配置及参数.xlsx"


def _header(worksheet, columns):
    worksheet.append(columns)
    for column in range(1, len(columns) + 1):
        cell = worksheet.cell(row=1, column=column)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        # 表头行不自动换行、左对齐
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
        cell.border = BORDER
    worksheet.row_dimensions[1].height = 24
    worksheet.freeze_panes = "A2"


def _style_body(worksheet, fill=True):
    """统一数据区样式：微软雅黑、垂直居中、自动换行、细边框；
    fill 控制是否补浅黄填写色。"""
    for row in worksheet.iter_rows(min_row=2, max_row=worksheet.max_row):
        for cell in row:
            if cell.value is None:
                continue
            cell.font = Font(name=FONT_NAME)
            if fill:
                cell.fill = VALUE_FILL
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = BORDER


def _performance_rows(device, root):
    """已导入性能表的全部行（含表头）；未导入或文件缺失时返回 None。"""
    file_name = (device.get("performance") or {}).get("file")
    if not file_name or root is None:
        return None
    path = Path(root) / PERFORMANCE_DIR / str(file_name)
    if not path.is_file():
        return None
    try:
        return performance_service._rows(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def export(device, root, target):
    """导出设备配置参数与性能表到 target；返回 {"path", "performance"}。

    `performance` 为 True 表示“设备性能表”工作表已写入性能表数据。
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    workbook.properties.creator = "HepesHVAC"

    sheet = workbook.active
    sheet.title = "设备配置参数"
    _header(sheet, ["参数名称", "参数值"])
    fixed = [
        ("设备编号", device.get("id")),
        ("设备型号", device.get("model_name") or ""),
        ("设备类别", KIND_LABELS.get(device["kind"], device["kind"])),
        ("设备分类", device.get("category_path") or ""),
    ]
    for key, value in fixed:
        sheet.append([key, value])
    for key, value in (device.get("params") or {}).items():
        sheet.append([key, value])
    for row in sheet.iter_rows(min_row=2, max_row=sheet.max_row, max_col=1):
        for cell in row:
            cell.font = Font(name=FONT_NAME, bold=True)
    _style_body(sheet)
    sheet.column_dimensions["A"].width = 26
    sheet.column_dimensions["B"].width = 30

    sheet = workbook.create_sheet("设备性能表")
    rows = _performance_rows(device, root)
    if rows is not None:
        for row in rows:
            if any(cell is not None and str(cell).strip() for cell in row):
                sheet.append(list(row))
        if sheet.max_row >= 1 and sheet.cell(row=1, column=1).value is not None:
            # 首行视为表头，与引擎读取口径一致；表头行不自动换行、左对齐
            for column in range(1, sheet.max_column + 1):
                cell = sheet.cell(row=1, column=column)
                cell.fill = HEADER_FILL
                cell.font = HEADER_FONT
                cell.alignment = Alignment(horizontal="left", vertical="center",
                                           wrap_text=False)
                cell.border = BORDER
        # 性能表数据量大，仅统一字体与边框，不补浅黄填充色
        _style_body(sheet, fill=False)
    sheet.freeze_panes = "A2"

    workbook.save(target)
    return {"path": target, "performance": rows is not None}