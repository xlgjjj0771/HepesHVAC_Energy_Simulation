"""性能表与冷负荷模板。列名与引擎读取器保持一致。"""

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment

from app.services.xlsx_style import (NOTE_FONT, apply_sheet_style, style_header)

CHILLER_FILE = "冷水机组性能模板.xlsx"
PUMP_FILE = "水泵性能模板.xlsx"
TOWER_FILE = "冷却塔性能模板.xlsx"
LOAD_FILE = "冷负荷计算模板.xlsx"
DOWNLOAD_LOAD_FILE = "建筑冷负荷模板.xltx"

CHILLER_HEADERS = ("型号名称", "冷冻水出水温度(℃)", "冷冻水进水温度(℃)", "冷却水进水温度(℃)",
                   "冷却水出水温度(℃)", "部分负荷率(%)", "制冷量(KW)", "COP(能效比)")
CHILLER_UNITS = ("—", "℃", "℃", "℃", "℃", "%", "kW", "kW/kW")
PUMP_HEADERS = ("序号", "水量比例", "水量", "水泵扬程", "效率")
PUMP_UNITS = ("—", "%", "m³/h", "m", "%")
TOWER_HEADERS = ("序号", "进风湿球温度", "进塔水温", "出塔水温", "冷却水量", "风机风量")
TOWER_UNITS = ("—", "℃", "℃", "℃", "m³/h", "m³/h")
LOAD_HEADERS = ("时间", "冷负荷(kW)", "湿球温度(℃)")
LOAD_UNITS = ("yyyy-mm-dd hh:00", "kW", "℃")

NOTES = {
    CHILLER_FILE: [
        "仅第一张工作表被读取；型号名称列只能出现一个型号。",
        "必填：冷冻水出水温度、冷却水出水温度、部分负荷率、COP；建议同时填写冷却水进水温度与制冷量。",
        "温度须满足 冷却水出水温度 > 冷冻水出水温度；部分负荷率范围 0–100。",
        "≥6 个工况点可进入 B 级；≥54 点且覆盖 3 个以上冷冻水出水温度、每个温度 6 档负荷可进入 C 级。",
    ],
    PUMP_FILE: [
        "仅第一张工作表被读取；水量/扬程/效率为 50 Hz 原始曲线。",
        "效率可填 0–1 小数或百分数；≥3 点为 B 级，≥6 点且效率峰两侧点数足够为 C 级。",
        "水量比例列可省略；填写时 100% 点只能出现一次。",
    ],
    TOWER_FILE: [
        "仅第一张工作表被读取；五列缺一不可。",
        "须满足 进塔水温 > 出塔水温 > 进风湿球温度。",
        "2 档水量 × 2 档风量 × 5 档湿球且 ≥20 点为 B 级；3×3×5 且 ≥45 点为 C 级。",
    ],
    LOAD_FILE: [
        "时间列须严格递增，建议整点逐时；冷负荷不得为负，湿球温度须有效。",
        "也可改用 月/日/时 三列（引擎按 2026 年解析）。",
        "冷负荷为时段平均负荷；不要把开机增项重复加入。",
    ],
}


def write_all(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    return {
        "chiller": _write(directory / CHILLER_FILE, "机组性能", CHILLER_HEADERS, CHILLER_UNITS, 2),
        "pump": _write(directory / PUMP_FILE, "水泵性能", PUMP_HEADERS, PUMP_UNITS, 2),
        "tower": _write(directory / TOWER_FILE, "冷却塔性能", TOWER_HEADERS, TOWER_UNITS, 2),
        "load": _write(directory / LOAD_FILE, "冷负荷", LOAD_HEADERS, LOAD_UNITS, 1),
    }


def _write(path, title, headers, units, header_row):
    book = Workbook()
    sheet = book.active
    sheet.title = title
    for index, label in enumerate(headers, 1):
        style_header(sheet.cell(row=header_row, column=index, value=label))
        if units:
            unit_row = header_row + 1
            unit_cell = sheet.cell(row=unit_row, column=index, value=units[index - 1])
            unit_cell.font = NOTE_FONT
            unit_cell.alignment = Alignment(horizontal="center", vertical="center")
    notes = book.create_sheet("填写说明")
    for line, text in enumerate(NOTES[path.name], 1):
        notes.cell(row=line, column=1, value=text)
    apply_sheet_style(notes)
    notes.column_dimensions["A"].width = 100
    for index, label in enumerate(headers, 1):
        width = max(14, min(30, len(label) * 2 + 4))
        sheet.column_dimensions[sheet.cell(row=header_row, column=index).column_letter].width = width
    sheet.freeze_panes = sheet.cell(row=header_row + 2, column=1).coordinate
    apply_sheet_style(sheet)
    book.save(path)
    return path
