"""由 project.json 生成引擎审核表与 config/input_paths.json。"""

import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment

from app.domain.categories import KIND_LABELS
from app.domain.modes import mode_label
from app.domain.schema import derived_system_values, normalize, tower_ids, validate
from app.services.xlsx_style import (BORDER, HEADER_FILL, HEADER_FONT, INPUT_FILL,
                                     NOTE_FONT, apply_sheet_style)

CONFIG_NAME = "机房配置审核表.xlsx"
EQUIPMENT_DIR = "input/Equipment Specification Sheet"
LOAD_DIR = "input/Cooling Load"

SYSTEM_SHEET = "系统与运行参数"
EQUIPMENT_SHEET = "设备配置"
CONTROL_SHEET = "控制策略"

PARAM_ROWS = {
    "chiller": [
        ("设备衰减系数", "ratio"),
        ("冷水机组类型", "—"),
        ("额定制冷量", "kW"),
        ("额定COP", "kW/kW"),
        ("冷冻水额定流量", "m³/h"),
        ("冷却水额定流量", "m³/h"),
        ("冷冻水进水额定温度", "°C"),
        ("用户模型工况冷冻水出水温度", "°C"),
        ("冷却水进水额定温度", "°C"),
        ("用户模型工况冷却水出水温度", "°C"),
        ("最小负荷率", "%"),
        ("最大负荷率", "%"),
        ("蒸发器最小流量", "m³/h"),
        ("蒸发器最大流量", "m³/h"),
        ("冷凝器最小流量", "m³/h"),
        ("冷凝器最大流量", "m³/h"),
    ],
    "chw_pump": [
        ("水泵综合效率修正系数", "ratio"),
        ("额定流量", "m³/h"),
        ("额定扬程", "m"),
        ("工频最小流量", "m³/h"),
        ("工频最大流量", "m³/h"),
        ("最低运行频率", "Hz"),
    ],
    "cw_pump": [
        ("水泵综合效率修正系数", "ratio"),
        ("额定流量", "m³/h"),
        ("额定扬程", "m"),
        ("工频最小流量", "m³/h"),
        ("工频最大流量", "m³/h"),
        ("最低运行频率", "Hz"),
    ],
    "tower": [
        ("冷却塔散热能力修正系数", "ratio"),
        ("风-水换热型式", "—"),
        ("额定湿球温度", "°C"),
        ("额定进塔水温", "°C"),
        ("额定出塔水温", "°C"),
        ("额定冷却水量", "m3/h"),
        ("风机风量", "m3/h"),
        ("风机功率", "kW"),
        ("最低布水量比例", "%"),
        ("最高布水量比例", "%"),
        ("最低风机频率", "Hz"),
    ],
}

FLAG_ROWS = {
    "chiller": ("是否变频冷水机组",),
    "chw_pump": ("是否采用变频水泵", "变频专用电机"),
    "cw_pump": ("是否采用变频水泵", "变频专用电机"),
    "tower": ("风机是否变频",),
}


def export(project, root):
    """写出审核表与输入路径，返回审核表路径。"""
    root = Path(root)
    normalize(project)
    # A blank new-project peak is just an automatic sentinel. API/direct
    # audit exports must resolve it from the load table as the UI does, rather
    # than passing a zero design peak to the engine or inventing 1000 kW.
    system = project["system"]
    load_name = (project.get("load") or {}).get("file")
    if system.get("design_peak_load_kw") == 0 and load_name:
        from app.services.load_service import building_load_peak
        if Path(load_name).name == load_name:
            peak = building_load_peak(root / LOAD_DIR / load_name)
            if peak > 0:
                system["design_peak_load_kw"] = peak
                system["design_peak_source"] = "auto"
                normalize(project)
    validate(project, root)
    equipment_dir = root / EQUIPMENT_DIR
    load_dir = root / LOAD_DIR
    equipment_dir.mkdir(parents=True, exist_ok=True)
    load_dir.mkdir(parents=True, exist_ok=True)

    book = Workbook()
    system = book.active
    system.title = SYSTEM_SHEET
    _write_system(system, project)
    _write_equipment(book.create_sheet(EQUIPMENT_SHEET), project)
    _write_control(book.create_sheet(CONTROL_SHEET), project)

    for worksheet in book.worksheets:
        apply_sheet_style(worksheet)

    workbook = equipment_dir / CONFIG_NAME
    book.save(workbook)
    _write_input_paths(project, root)
    return workbook


def _write_input_paths(project, root):
    settings = {
        "equipment_dir": EQUIPMENT_DIR,
        "cooling_load_dir": LOAD_DIR,
        "configuration_workbook": CONFIG_NAME,
        "cooling_load_workbook": project["load"]["file"],
        "model_registry": "models/model_registry.json",
    }
    target = root / "config" / "input_paths.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def _write_system(sheet, project):
    system = project["system"]
    derived = derived_system_values(project)
    rows = [
        (5, "基础", "项目名称", project["project"]["name"], "—", "填写实际项目名称"),
        (6, "基础", "系统设计峰值冷负荷", system["design_peak_load_kw"], "kW",
         "系统负荷率分母；取本值与导入负荷最大值的较大者"),
        (7, "基础", "设计最大设备制冷量", derived["capacity_kw"], "kW", "所有运行设备的制冷量总和"),
        (8, "连接方式", "主机—冷冻水泵连接", system["chiller_chw_pump_link"], "—",
         "一对一按指定ID校验；公共母管保留逻辑编组ID"),
        (9, "连接方式", "主机—冷却水泵连接", system["chiller_cw_pump_link"], "—",
         "一对一按指定ID校验；公共母管保留逻辑编组ID"),
        (10, "连接方式", "主机—冷却塔连接", system["chiller_tower_link"], "—",
         "一对一按指定ID校验；公共母管保留逻辑编组ID"),
        (11, "运行边界", "冷冻水供水温度下限", system["chw_supply_min_c"], "℃", "设备安全运行温度下限"),
        (12, "运行边界", "冷冻水供水温度上限", system["chw_supply_max_c"], "℃", "设备安全运行温度上限"),
        (13, "运行边界", "冷却水进主机温度下限", system["cw_inlet_min_c"], "℃", "模型域边界"),
        (14, "运行边界", "冷却水进主机温度上限", system["cw_inlet_max_c"], "℃", "模型域边界"),
        (15, "运行边界", "冷冻水最小温差", system["chw_delta_min_c"], "℃", "仅温差控制生效"),
        (16, "运行边界", "冷冻水最大温差", system["chw_delta_max_c"], "℃", "仅温差控制生效"),
        (17, "运行边界", "冷却水最小温差", system["cw_delta_min_c"], "℃", "ΔT冷却最小值"),
        (18, "运行边界", "冷却水最大温差", system["cw_delta_max_c"], "℃", "ΔT冷却最大值"),
        (20, "冷冻回路", "设计流量", derived["chw_flow_m3h"], "m³/h", "机房冷冻水系统标定流量"),
        (21, "冷冻回路", "设计温差", system["chw_delta_max_c"], "°C", "保留参考，不用于反算末端流量"),
        (22, "冷冻回路", "设计扬程", system["chw_design_head_m"], "m", "设计流量下的总需求扬程"),
        (23, "冷冻回路", "冷冻水系统设定压差", system["chw_pressure_setpoint_kpa"], "kPa", "换算为固定压差分量"),
        (24, "冷却回路", "设计流量", derived["cw_flow_m3h"], "m³/h", "机房冷却水系统标定流量"),
        (25, "冷却回路", "设计温差", system["cw_delta_max_c"], "°C", "名义工况冷却水温差"),
        (26, "冷却回路", "设计扬程", system["cw_design_head_m"], "m", "设计流量下的总需求扬程"),
        (27, "冷却回路", "冷却水系统静扬程 H₀", system["cw_static_head_m"], "m", "开式回路固定扬程"),
        (28, "旁通", "冷冻侧允许旁通", system["chw_bypass_allowed"], "是／否", "保留水力旁通配置"),
        (29, "旁通", "冷冻侧最大旁通比例", system["chw_bypass_max_percent"], "%", "历史字段；计算不采用此比例上限"),
        (30, "旁通", "冷却侧允许旁通", system["cw_bypass_allowed"], "是／否", "保留水力旁通配置"),
        (31, "旁通", "冷却侧最大旁通比例", system["cw_bypass_max_percent"], "%", "历史字段；计算不采用此比例上限"),
        (32, "启动能耗", "启动参考时长", system["startup_reference_hours"], "h", "每次启动的参考能量系数"),
        (33, "启动能耗", "启动惩罚系数（由逐台内置规则确定）", None, "%", "该行不填写统一系数"),
        (34, "启停约束", "主机最短开机时间", system["min_on_hours"], "h", "仅冷水机组"),
        (35, "启停约束", "主机最短停机时间", system["min_off_hours"], "h", "固定为 0，冷水机组停机后可立即再启动"),
        (36, "冷却塔", "水量分配规则", "按投入塔额定水量比例分配", "—", "按额定水量比例分配"),
        (37, "计算假设", "水密度", system["water_density_kg_m3"], "kg/m³", "单位转换由脚本完成"),
        (38, "计算假设", "空气密度", system["air_density_kg_m3"], "kg/m³", "固定值"),
        (39, "末端流量", "负荷-流量指数 α", system["flow_model_alpha"], "ratio", "V末端=设计流量×L^α"),
        (40, "冷却塔", "冷却塔性能系数 c1", system["tower_coefficient_c1"], "—",
         "Q∝c1·mw^c3/(1+c2·(mw/ma)^c3)·ΔT；减小 c1 降低换热能力"),
        (41, "冷却塔", "冷却塔性能系数 c2", system["tower_coefficient_c2"], "—",
         "水气流量比对换热的影响权重；增大 c2 降低换热量"),
        (42, "冷却塔", "冷却塔性能系数 c3", system["tower_coefficient_c3"], "—",
         "对换热量的影响不确定，需结合实际数据判断"),
        (43, "冷冻水控制", "湿球-冷冻水修正系数", system["wet_bulb_chw_coefficient"], "℃/℃",
         "M3/M4：负荷-温度值+k×(时段湿球温度-参考湿球温度)"),
        (44, "冷冻水控制", "参考湿球温度", system["wet_bulb_chw_reference_c"], "℃",
         "湿球修正为零的基准温度"),
        (50, "基础", "全年谷值负荷", system.get("design_valley_load_kw"), "kW",
         "仅用于负荷-温度模型；留空自动取负荷表最小非零值，填写时取两者较低值，有效谷值最低为有效峰值10%"),
    ]
    sheet["A1"] = "HepesHVAC Plant｜配置审核版（由工程配置派生）"
    sheet["A2"] = "黄色为派生填写值；本表由软件生成，直接修改将在下次生成时被覆盖。"
    for column, title in zip("ABCDE", ("类别\nCategory", "参数\nParameter", "填写值\nInput Value",
                                       "单位\nUnit", "说明／计算口径\nDefinition")):
        cell = sheet[f"{column}4"]
        cell.value = title
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.border = BORDER
    for row, category, label, value, unit, note in rows:
        sheet[f"A{row}"] = category
        sheet[f"B{row}"] = label
        sheet[f"C{row}"] = value
        sheet[f"C{row}"].fill = INPUT_FILL
        sheet[f"D{row}"] = unit
        sheet[f"E{row}"] = note
        sheet[f"E{row}"].font = NOTE_FONT
        for column in "ABCDE":
            sheet[f"{column}{row}"].border = BORDER
    for column, width in {"A": 12, "B": 34, "C": 28, "D": 10, "E": 62}.items():
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A5"


def _write_equipment(sheet, project):
    headers = ("设备类别\nEquipment Type", "设备ID\nEquipment ID", "配套冷冻水泵ID\nPaired CHWP ID",
               "指定冷却水泵ID\nPaired CWP ID", "指定冷却塔ID\nPaired CT ID",
               "性能表文件\nPerformance File", "参数／运行边界\nParameter / Limit",
               "填写值\nInput Value", "单位\nUnit")
    sheet["A1"] = "HepesHVAC Plant｜设备配置（由工程配置派生）"
    sheet["A2"] = "C/D/E 为逻辑编组ID，E 列多台冷却塔用分号分隔。独立配套时同时作为物理绑定。"
    for index, title in enumerate(headers, 1):
        cell = sheet.cell(row=4, column=index, value=title)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.border = BORDER
    row = 5
    for device in project["devices"]:
        kind = device["kind"]
        if kind == "terminal":
            continue
        bindings = device.get("bindings") or {}
        table_name = _performance_name(device)
        params = device["params"]
        first = True
        for label, unit in PARAM_ROWS[kind]:
            value = params.get(label)
            if value is None and label == "风-水换热型式":
                value = "横流"
            if value is None:
                continue
            row = _equipment_row(sheet, row, KIND_LABELS[kind], device["id"], bindings,
                                 table_name, label, value, unit, first)
            first = False
        for label in FLAG_ROWS[kind]:
            value = params.get(label)
            if value is None:
                continue
            row = _equipment_row(sheet, row, KIND_LABELS[kind], device["id"], bindings,
                                 table_name, label, value, "—", first)
            first = False
        row = _equipment_row(sheet, row, KIND_LABELS[kind], device["id"], bindings,
                             table_name, "备用设备", "备用设备" if device["standby"] else "运行设备",
                             "—", first)
    for column, width in {"A": 12, "B": 12, "C": 18, "D": 18, "E": 16,
                          "F": 40, "G": 30, "H": 18, "I": 10}.items():
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A5"


def _equipment_row(sheet, row, kind, device_id, bindings, table_name, label, value, unit, first):
    sheet.cell(row=row, column=1, value=kind)
    sheet.cell(row=row, column=2, value=device_id)
    if first:
        sheet.cell(row=row, column=3, value=bindings.get("chwp"))
        sheet.cell(row=row, column=4, value=bindings.get("cwp"))
        sheet.cell(row=row, column=5, value="；".join(tower_ids(bindings.get("ct"))) or None)
    sheet.cell(row=row, column=6, value=table_name)
    sheet.cell(row=row, column=7, value=label)
    cell = sheet.cell(row=row, column=8, value=value)
    cell.fill = INPUT_FILL
    sheet.cell(row=row, column=9, value=unit)
    for column in range(1, 10):
        sheet.cell(row=row, column=column).border = BORDER
    return row + 1


def _performance_name(device):
    performance = device.get("performance") or {}
    if performance.get("source", "default") == "default":
        return "无"
    return performance.get("file") or "无"


def _write_control(sheet, project):
    sheet["A1"] = "变频自动—组合优化 控制目标（由工程配置派生）"
    headers = ("模式\nMode", "名称\nName", "冷冻水末端流量控制方式\nCHW flow control mode",
               "冷冻水设定温差（°C）\nCHW ΔT setpoint", "冷却水目标温差 ℃\nCW target ΔT",
               "冷却水进主机目标温度\nCondenser inlet target",
               "冷冻水出水温度控制方式\nCHWS control mode",
               "固定冷冻水出水温度（°C）\nFixed CHWS temperature")
    for index, title in enumerate(headers, 1):
        cell = sheet.cell(row=4, column=index, value=title)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.border = BORDER
    names = {code: mode_label(code) for code in ("M1", "M2", "M3")}
    for offset, mode in enumerate(("M1", "M2", "M3")):
        setting = project["control"][mode]
        row = 5 + offset
        values = (mode, names[mode], setting["chw_flow_mode"], setting.get("chw_delta_c"),
                  setting["cw_delta_c"], setting["cw_inlet_rule"], setting["chw_supply_rule"],
                  setting.get("chw_supply_fixed_c"))
        for column, value in enumerate(values, 1):
            cell = sheet.cell(row=row, column=column, value=value)
            cell.border = BORDER
            if column >= 3:
                cell.fill = INPUT_FILL
    for column, width in {"A": 10, "B": 18, "C": 26, "D": 18, "E": 18,
                          "F": 28, "G": 26, "H": 22}.items():
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A5"
