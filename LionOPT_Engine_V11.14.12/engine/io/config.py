"""Resolve input paths and read the plant configuration workbook."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook
from engine.io.report_format import format_number


ROOT = Path(__file__).resolve().parents[2]
PATH_SETTINGS = ROOT / "config" / "input_paths.json"

# Stable internal keys; workbook row positions and display labels may change.
PARAMETER_ALIASES = {
    "是否备用设备": "备用设备",
    "冷冻水出水额定温度": "用户模型工况冷冻水出水温度",
    "冷却水出水额定温度": "用户模型工况冷却水出水温度",
    "最小布水量比例": "最低布水量比例", "最大布水量比例": "最高布水量比例",
    "名义工况制冷量": "额定制冷量", "名义工况额定制冷量": "额定制冷量",
    "名义工况制额定制冷量": "额定制冷量",
    "名义工况COP": "额定COP", "名义工况制额定COP": "额定COP",
    "名义工况冷冻水出水温度": "用户模型工况冷冻水出水温度",
    "名义工况制冷冻水出水温度": "用户模型工况冷冻水出水温度",
    "名义工况冷却水出水温度": "用户模型工况冷却水出水温度",
    "名义工况制冷却水出水温度": "用户模型工况冷却水出水温度",
    **{f"{side}{bound}允许流量": f"{side}{bound}流量"
       for side in ("蒸发器", "冷凝器") for bound in ("最小", "最大")},
    "最小允许负荷率": "最小负荷率", "最大允许负荷率": "最大负荷率",
}


def tower_ids(value):
    return [value] if isinstance(value, str) and value else list(value or [])


def equipment_value(parameter, value):
    if parameter == "备用设备":
        return {"运行设备": "否", "备用设备": "是"}.get(value, value)
    if parameter in {"是否变频冷水机组", "是否采用变频水泵", "风机是否变频"}:
        return {"变频": "是", "定频": "否"}.get(value, value)
    if parameter == "变频专用电机":
        return {"专用变频电机": "是", "普通定频电机": "否"}.get(value, value)
    return value


def system_values(sheet):
    """Resolve system parameters by label, retaining the legacy internal indices."""
    system = {sheet[f"B{r}"].value: sheet[f"C{r}"].value for r in range(5, 43)
              if sheet[f"B{r}"].value and sheet[f"A{r}"].value != "内置规则"}
    # 新增可选字段位于原系统参数行之后；按表头读取，不改变旧索引。
    for row in sheet.iter_rows(min_row=5, max_col=3, values_only=True):
        if row[1] == "全年谷值负荷" and row[0] == "基础":
            value = row[2]
            if value not in (None, ""):
                from math import isfinite
                if isinstance(value, bool) or not isinstance(value, (float, int)) or not isfinite(value) or value < 0:
                    raise ValueError("全年谷值负荷须为非负有限数")
                system["全年谷值负荷"] = float(value)
            break
    # 兼容采用 V0.22.112 名称导出的审核表。
    for legacy, current in (("蒸发器出水温度", "冷冻水供水温度"),
                            ("冷凝器进水温度", "冷却水进主机温度")):
        for bound in ("下限", "上限"):
            if legacy + bound in system:
                system.setdefault(current + bound, system.pop(legacy + bound))
    # 兼容旧审核表，调度统一允许停机后立即启动。
    system["主机最短停机时间"] = 0.0
    names = {5: "项目名称", 6: "系统设计峰值冷负荷", 7: "主机—冷冻水泵连接",
             8: "主机—冷却水泵连接", 9: "主机—冷却塔连接",
             10: "冷冻水供水温度下限", 11: "冷冻水供水温度上限",
             12: "冷却水进主机温度下限", 13: "冷却水进主机温度上限",
             14: "冷冻水最小温差", 15: "冷冻水最大温差",
             16: "冷却水最小温差", 17: "冷却水最大温差",
             20: "冷冻水系统设定压差", 23: "冷却水系统静扬程 H₀",
             24: "冷冻侧允许旁通", 25: "冷冻侧最大旁通比例",
             26: "冷却侧允许旁通", 27: "冷却侧最大旁通比例",
             28: "启动参考时长", 29: "启动惩罚系数（由逐台内置规则确定）",
             30: "主机最短开机时间", 31: "主机最短停机时间",
             32: "水量分配规则", 33: "水密度", 34: "空气密度"}
    values = {key: system.get(name) for key, name in names.items()}
    for r in range(5, 40):
        category, parameter = sheet[f"A{r}"].value, sheet[f"B{r}"].value
        if category in {"冷冻回路", "冷却回路"} and parameter in {"设计流量", "设计扬程"}:
            key = {( "冷冻回路", "设计流量"): 18, ("冷冻回路", "设计扬程"): 19,
                   ("冷却回路", "设计流量"): 21, ("冷却回路", "设计扬程"): 22}[(category, parameter)]
            values[key] = sheet[f"C{r}"].value
    return system, values


def tower_coefficients(system):
    """读取 A 级冷却塔换热公式系数；缺省时沿用内置值，与既有结果一致。"""
    from math import isfinite
    result = []
    for label, default, low, high in (
            ("冷却塔性能系数 c1", 4.2, 1.53, 4.43),
            ("冷却塔性能系数 c2", 1.32, 0.62, 1.32),
            ("冷却塔性能系数 c3", 1.11, None, None)):
        value = system.get(label)
        try:
            number = default if value in (None, "") else float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} 必须为数值") from exc
        if not isfinite(number) or number <= 0:
            raise ValueError(f"{label} 必须为正有限数")
        if low is not None and not low <= number <= high:
            raise ValueError(f"{label} 须在 {low:g}~{high:g} 之间")
        result.append(number)
    return result


@dataclass(frozen=True)
class InputPaths:
    root: Path
    equipment_dir: Path
    cooling_load_dir: Path
    configuration_workbook: Path
    cooling_load_workbook: Path
    chiller_model: Path
    model_registry: Path

    @classmethod
    def from_project(cls, root: Path = ROOT) -> "InputPaths":
        settings = json.loads((root / "config" / "input_paths.json").read_text(encoding="utf-8"))

        def within_root(value: str) -> Path:
            path = (root / value).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError(f"Input path leaves the project: {value!r}")
            return path

        equipment = within_root(settings["equipment_dir"])
        cooling = within_root(settings["cooling_load_dir"])
        return cls(
            root=root,
            equipment_dir=equipment,
            cooling_load_dir=cooling,
            configuration_workbook=within_root(settings["equipment_dir"] + "/" + settings["configuration_workbook"]),
            cooling_load_workbook=within_root(settings["cooling_load_dir"] + "/" + settings["cooling_load_workbook"]),
            chiller_model=within_root(settings.get("chiller_model", "models/TWSFV0210.1GC1H_eir_poly4.json")),
            model_registry=within_root(settings.get("model_registry", "models/model_registry.json")),
        )

    def performance(self, reference: str) -> Path:
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("Empty performance-table reference")
        name = reference.strip()
        if "/" in name or "\\" in name or name in {".", ".."}:
            raise ValueError(f"Invalid performance-table filename: {reference!r}")
        if not name.lower().endswith((".xlsx", ".csv")):
            name += ".xlsx"
        target = self.equipment_dir / name
        if not target.is_file():
            raise FileNotFoundError(f"Performance table not found: {target}")
        return target

    def optional_performance(self, reference):
        if isinstance(reference, str):
            reference = reference.strip()
        if reference in (None, "", "无", "无性能表"):
            return None
        try:
            return self.performance(reference)
        except FileNotFoundError:
            return None

    def model_for(self, source: Path) -> Path:
        if not self.model_registry.is_file():
            return self.chiller_model  # V2.0 migration; the loader still checks the source.
        registry = json.loads(self.model_registry.read_text(encoding="utf-8"))
        if registry.get("schema_version") != 1:
            raise ValueError("Invalid model registry schema")
        entry = registry.get("models", {}).get(source.name)
        if entry is None:
            raise ValueError(f"Unregistered chiller source: {source.name}; run py scripts/train_chiller_models.py")
        target = (self.root / entry["model_file"]).resolve()
        if not target.is_relative_to(self.root.resolve()):
            raise ValueError("Model path leaves the project")
        return target


def equipment_references(paths: InputPaths) -> dict:
    if not paths.configuration_workbook.is_file():
        raise FileNotFoundError(paths.configuration_workbook)
    book = load_workbook(paths.configuration_workbook, read_only=True, data_only=True)
    if {"系统与运行参数", "设备配置"} - set(book.sheetnames):
        raise ValueError("Configuration workbook lacks a required sheet")
    sheet = book["设备配置"]
    columns = equipment_columns(sheet)
    references = {}
    for row in sheet.iter_rows(min_row=5, values_only=True):
        if len(row) <= columns["parameter"]:
            continue
        category, equipment_id = row[:2]
        table_name, parameter = row[columns["table"]], row[columns["parameter"]]
        if PARAMETER_ALIASES.get(parameter, parameter) != "备用设备":
            continue
        if equipment_id in references:
            raise ValueError(f"Duplicate equipment ID: {equipment_id}")
        references[equipment_id] = {"kind": category, "file": paths.optional_performance(table_name)}
    for row in sheet.iter_rows(min_row=5, values_only=True):
        if len(row) > columns["value"] and row[1] in references:
            parameter = PARAMETER_ALIASES.get(row[columns["parameter"]], row[columns["parameter"]])
            if parameter not in {"最高运行频率", "最高风机频率"}:
                references[row[1]][parameter] = row[columns["value"]]
    if not references:
        raise ValueError("Configuration has no equipment references")
    book.close()
    return references


def chiller_startup_mode(value: str) -> str:
    if value not in {"是", "否"}:
        raise ValueError("是否变频冷水机组 must be 是 or 否 for every chiller")
    return value


def equipment_columns(sheet) -> dict:
    """The adjacent binding columns were added after C in V3.2."""
    headers = [cell.value or "" for cell in sheet[4]]
    def position(name):
        return next((i for i, label in enumerate(headers) if label.startswith(name)), None)
    result = {"table": position("性能表文件"), "parameter": position("参数／运行边界"),
              "value": position("填写值"), "paired_pump": position("配套冷冻水泵ID"),
              "paired_cw_pump": position("指定冷却水泵ID"),
              "paired_tower": position("指定冷却塔ID")}
    if any(result[key] is None for key in ("table", "parameter", "value", "paired_pump")):
        raise ValueError("Equipment configuration has missing column headers")
    return result


def read_model_reference_conditions(book) -> dict:
    """Read per-chiller model reference temperatures from 设备配置."""
    fields = {}
    sheet = book["设备配置"]
    columns = equipment_columns(sheet)
    parameter, value = columns["parameter"], columns["value"]
    for row in sheet.iter_rows(min_row=5, values_only=True):
        name = PARAMETER_ALIASES.get(row[parameter], row[parameter]) if len(row) > parameter else None
        if len(row) > value and row[0] == "主机" and name in {
                "用户模型工况冷冻水出水温度", "用户模型工况冷却水出水温度"}:
            item = fields.setdefault(row[1], {})
            if name in item:
                raise ValueError(f"Duplicate model reference parameter: {row[1]} {row[parameter]}")
            item[name] = row[value]
    result = {}
    for identifier, item in fields.items():
        t1 = item.get("用户模型工况冷冻水出水温度")
        t2 = item.get("用户模型工况冷却水出水温度")
        if t1 in (None, "") and t2 in (None, ""):
            result[identifier] = None
            continue
        from math import isfinite
        try:
            t1, t2 = float(t1), float(t2)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Reference temperatures must both be numeric: {identifier}") from exc
        if not isfinite(t1) or not isfinite(t2) or t1 <= -273.15 or t2 <= t1:
            raise ValueError(f"Invalid reference temperatures for {identifier}: require T2 > T1 > -273.15°C")
        result[identifier] = {"t1_c": t1, "t2_c": t2}
    return result


def load_plant(paths: InputPaths) -> dict:
    """Load the two-sheet project configuration and its performance sources."""
    from math import isfinite
    book = load_workbook(paths.configuration_workbook, read_only=True, data_only=True)
    system_sheet = book["系统与运行参数"]
    system, by_row = system_values(system_sheet)
    tower_coefs = tower_coefficients(system)
    if by_row[26] in (None, ""):
        by_row[26] = "否"
    if by_row[24] not in {"是", "否"} or by_row[26] not in {"是", "否"}:
        raise ValueError("冷冻侧和冷却侧旁通开关必须为是/否")
    fixed_chw = 1000 * by_row[20] / (by_row[33] * 9.80665)
    if any(not isinstance(by_row[k], (int, float)) or not isfinite(by_row[k]) or by_row[k] <= 0
           for k in (18, 21)):
        raise ValueError("Design flows must be positive finite numbers")
    if by_row[19] < fixed_chw or by_row[22] < by_row[23]:
        raise ValueError("Design head must be at least the fixed/static head; check m versus kPa")
    equipment = {}
    configuration_notes = []
    reference_conditions = read_model_reference_conditions(book)
    controls = {}
    mode_flow_column = ("控制策略" in book.sheetnames and
                        book["控制策略"]["C4"].value == "冷冻水末端流量控制方式\nCHW flow control mode")
    if "控制策略" in book.sheetnames:
        for row in book["控制策略"].iter_rows(min_row=5, values_only=True):
            if row and row[0] in {"M1", "M2", "M3"}:
                if row[0] in controls:
                    raise ValueError(f"Duplicate control strategy: {row[0]}")
                shift = 1 if mode_flow_column else 0
                controls[row[0]] = {"chw_delta_c": row[2 + shift], "cw_delta_c": row[3 + shift],
                                    "cw_inlet_rule": row[4 + shift],
                                    "chw_supply_rule": row[5 + shift] if len(row) > 5 + shift and row[5 + shift] not in (None, "") else "负荷-温度规则",
                                    "chw_supply_fixed_c": row[6 + shift] if len(row) > 6 + shift else None,
                                    "chw_flow_mode": row[2] if mode_flow_column else None,
                                    "chw_flow_delta_c": row[3] if mode_flow_column else None}
    flow_rule = system.get("冷冻水末端流量控制方式") or "温差控制"
    # V6.1 uses one setpoint beside the global selector. Old workbooks without
    # the new column retain their per-strategy C5:C7 temperature targets.
    shared_delta_column = (system_sheet["F4"].value == "冷冻水设定温差值（°C）\nCHW ΔT setpoint"
                           and system.get("冷冻水末端流量控制方式") not in (None, ""))
    shared_delta = system_sheet["F18"].value if shared_delta_column else None
    if not mode_flow_column and flow_rule not in {"负荷-流量模型", "温差控制"}:
        raise ValueError("冷冻水末端流量控制方式必须为负荷-流量模型或温差控制")
    if not mode_flow_column and shared_delta_column:
        if flow_rule == "负荷-流量模型":
            if shared_delta not in (None, ""):
                raise ValueError("负荷-流量模型时设定温差值 F18 必须留空")
        elif (type(shared_delta) not in (int, float) or not isfinite(shared_delta) or
              shared_delta <= 0):
            raise ValueError("温差控制时设定温差值 F18 必填，且须为正有限数")
        else:
            for control in controls.values():
                control["chw_delta_c"] = shared_delta
    alpha = system.get("负荷-流量指数 α")
    if alpha in (None, ""):
        alpha = 1.
    strategy_flow_controls = {}
    if mode_flow_column:
        for mode in ("M1", "M2", "M3"):
            if mode not in controls:
                raise ValueError(f"控制策略缺少 {mode} 行")
            setting = controls[mode]
            choice, delta = setting["chw_flow_mode"], setting["chw_flow_delta_c"]
            if choice not in {"负荷-流量模型", "温差控制"}:
                raise ValueError(f"{mode} 冷冻水末端流量控制方式必须为负荷-流量模型或温差控制")
            if choice == "负荷-流量模型" and delta not in (None, ""):
                raise ValueError(f"{mode} 负荷-流量模型时 D 列设定温差必须留空")
            if choice == "温差控制" and (type(delta) not in (int, float) or
                                         not isfinite(delta) or delta <= 0 or
                                         not by_row[14] <= delta <= by_row[15]):
                raise ValueError(f"{mode} 温差控制时 D 列设定温差必须在冷冻水温差边界内")
            setting["chw_delta_c"] = delta if choice == "温差控制" else None
            strategy_flow_controls[mode] = {"mode": choice, "alpha": alpha if choice == "负荷-流量模型" else None,
                                            "delta_c": delta if choice == "温差控制" else None}
        strategy_flow_controls["M4"] = {"mode": "温差寻优", "alpha": None, "delta_c": None}
        flow_rule = "温差寻优"
    else:
        strategy_flow_controls = {mode: {"mode": flow_rule, "alpha": alpha, "delta_c": shared_delta}
                                  for mode in ("M1", "M2", "M3")}
        strategy_flow_controls["M4"] = {"mode": "温差寻优", "alpha": None, "delta_c": None}
    from engine.dispatch.control_strategies import M0_CONTROL
    controls['M0'] = dict(M0_CONTROL)
    strategy_flow_controls['M0'] = {'mode':'负荷-流量模型','alpha':alpha,'delta_c':None}
    if any(flow["mode"] == "负荷-流量模型" for flow in strategy_flow_controls.values()) and (type(alpha) not in (int, float) or not isfinite(alpha) or alpha <= 0):
        raise ValueError("负荷-流量指数 α 必须为正有限数")
    sheet = book["设备配置"]
    columns = equipment_columns(sheet)
    declared_kinds = {row[1]: row[0] for row in sheet.iter_rows(min_row=5, values_only=True)
                      if len(row) > columns["parameter"] and
                      PARAMETER_ALIASES.get(row[columns["parameter"]], row[columns["parameter"]]) == "备用设备"}
    for row in sheet.iter_rows(min_row=5, values_only=True):
        if len(row) <= columns["value"]:
            continue
        kind, identifier = row[:2]
        file_stem, parameter, value = (row[columns[key]] for key in ("table", "parameter", "value"))
        parameter = PARAMETER_ALIASES.get(parameter, parameter)
        if parameter in {"最高运行频率", "最高风机频率"}:
            continue  # Legacy settings are ignored; all pump/fan ceilings are 50 Hz.
        declared = declared_kinds.get(identifier, kind)
        if kind != declared and {kind, declared} == {"冷冻水泵", "冷却水泵"} and parameter in {
                "额定流量", "额定扬程", "工频最大流量", "工频最小流量"}:
            configuration_notes.append(f"{identifier} 的 {parameter} 行类别 {kind} 按备用设备行 {declared} 归并")
            kind = declared
        value = equipment_value(parameter, value)
        if not identifier or not parameter:
            continue
        item = equipment.setdefault(identifier, {"id": identifier, "kind": kind,
                                                  "paired_pump": None, "table": file_stem,
                                                  "paired_cw_pump": None, "paired_tower": None})
        if item["kind"] != kind or item["table"] != file_stem:
            raise ValueError(f"Inconsistent equipment rows for {identifier}")
        if kind == "主机":
            for key in ("paired_pump", "paired_cw_pump", "paired_tower"):
                column = columns[key]
                binding = row[column] if column is not None and len(row) > column else None
                if binding not in (None, ""):
                    if key == "paired_tower":
                        identifiers = [part.strip() for part in re.split(r"[;,；，、\n]", str(binding)) if part.strip()]
                        binding = identifiers if len(identifiers) > 1 else next(iter(identifiers), None)
                    if item[key] not in (None, binding):
                        raise ValueError(f"Inconsistent {key} for {identifier}")
                    item[key] = binding
        if parameter in item:
            raise ValueError(f"Duplicate equipment parameter: {identifier} {parameter}")
        item[parameter] = value
        if kind == "主机" and parameter == "是否变频冷水机组":
            item[parameter] = chiller_startup_mode(value)
    for item in equipment.values():
        item["file"] = paths.optional_performance(item["table"])
        item["model_selection_reason"] = ("读取性能表，先检查现有充分数据路径，再检查稀疏数据路径"
            if item["file"] else "未提供性能表，采用A级额定点模型" if item["table"] in (None, "", "无", "无性能表")
            else f"性能表 {item['table']} 不存在，采用A级额定点模型")
        if item.get("备用设备") not in {"是", "否"}:
            raise ValueError(f"Invalid standby flag: {item['id']}")
        if item["kind"] == "主机" and item.get("是否变频冷水机组") not in {"是", "否"}:
            raise ValueError(f"Missing or invalid 是否变频冷水机组 row: {item['id']}")
        parameter, key = {
            "主机": ("设备衰减系数", "cop_multiplier"),
            "冷冻水泵": ("水泵综合效率修正系数", "pump_efficiency_factor"),
            "冷却水泵": ("水泵综合效率修正系数", "pump_efficiency_factor"),
            "冷却塔": ("冷却塔散热能力修正系数", "tower_capacity_factor"),
        }[item["kind"]]
        value = item.get(parameter)
        try:
            factor = 1.0 if value in (None, "") else float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {parameter}: {item['id']}") from exc
        if not isfinite(factor) or not 0 < factor <= 2:
            raise ValueError(f"{parameter} must be in (0, 2]: {item['id']}")
        item[key] = factor
        if item["kind"] == "主机" and item.get("额定COP") not in (None, ""):
            try:
                item["rated_cop"] = float(item["额定COP"])
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid 额定COP: {item['id']}") from exc
            if not isfinite(item["rated_cop"]) or item["rated_cop"] <= 0:
                raise ValueError(f"额定COP must be positive: {item['id']}")
        if item["kind"] != "主机" and item["id"] in reference_conditions:
            raise ValueError(f"Model reference temperatures may only be assigned to chillers: {item['id']}")
    unknown_references = set(reference_conditions) - set(equipment)
    if unknown_references:
        raise ValueError(f"Model reference temperatures reference unknown equipment: {sorted(unknown_references)}")
    active = {key: value for key, value in equipment.items() if value["备用设备"] == "否"}
    t1_bounds = sorted((float(by_row[10]), float(by_row[11])))
    if (by_row[10] > by_row[11] or by_row[12] > by_row[13] or
            (type(by_row[14]) not in (int, float) or
             type(by_row[15]) not in (int, float) or not isfinite(by_row[14]) or
             not isfinite(by_row[15]) or by_row[14] <= 0 or by_row[14] > by_row[15]) or
            by_row[16] <= 0 or by_row[16] > by_row[17]):
        raise ValueError("Invalid chilled/condenser water temperature limits in the configuration workbook")
    if not mode_flow_column and flow_rule == "温差控制" and shared_delta_column and not by_row[14] <= shared_delta <= by_row[15]:
        raise ValueError("设定温差值 F18 超出冷冻水温差上下限 C14:C15")
    t2_bounds = [float(by_row[12] + by_row[16]), float(by_row[13] + by_row[17])]
    runtime_bounds = {"t1_c": t1_bounds, "t2_c": t2_bounds}
    from engine.models.train_chiller_models import build_models
    model_actions = build_models(paths, {"t1_c": t1_bounds,
                                        "cw_inlet_c": [by_row[12], by_row[13]]})
    from engine.models.model_interface import ChillerPredictor
    model_cache = {}
    topology = {
        "paired_pump": (system.get("主机—冷冻水泵连接", system.get("冷冻水侧连接")), "冷冻水泵"),
        "paired_cw_pump": (system.get("主机—冷却水泵连接", "公共母管自由组合"), "冷却水泵"),
        "paired_tower": (system.get("主机—冷却塔连接", "公共母管自由组合"), "冷却塔"),
    }
    for mode, _ in topology.values():
        if mode not in {"一对一配套", "公共母管自由组合"}:
            raise ValueError(f"Invalid equipment connection mode: {mode!r}")
    paired_devices = {key: set() for key in topology}
    for item in equipment.values():
        if item["kind"] == "主机":
            item["logical_bindings"] = {key: item[key] for key in topology}
            for key, (mode, kind) in topology.items():
                if key == "paired_tower":
                    identifiers = tower_ids(item[key])
                    for identifier in identifiers:
                        if equipment.get(identifier, {}).get("kind") != kind:
                            raise ValueError(f"{item['id']} 关联的冷却塔 {identifier} 不存在或类别不符")
                        if identifier in paired_devices[key]:
                            raise ValueError(f"冷却塔 {identifier} 被重复绑定")
                        paired_devices[key].add(identifier)
                    available = [identifier for identifier in identifiers if identifier in active]
                    if item["备用设备"] == "否" and not available:
                        raise ValueError(f"{item['id']} 至少需要一台可用冷却塔")
                    item[key] = None
                    if mode == "一对一配套" and available:
                        item[key] = available if len(available) > 1 else available[0]
                    continue
                if item["备用设备"] == "是":
                    continue
                identifier = item[key]
                if mode == "公共母管自由组合":
                    item[key] = None  # C/D/E remain logical IDs; no physical branch binding.
                    continue
                device = active.get(identifier)
                if device is None or device["kind"] != kind:
                    raise ValueError(f"Missing paired {kind} for {item['id']}: {identifier!r}")
                if identifier in paired_devices[key]:
                    raise ValueError(f"Paired {kind} used twice: {identifier}")
                paired_devices[key].add(identifier)
            for low, high in (("最小负荷率", "最大负荷率"), ("蒸发器最小流量", "蒸发器最大流量"),
                              ("冷凝器最小流量", "冷凝器最大流量")):
                if not 0 < float(item[low]) <= float(item[high]) or not isfinite(float(item[high])):
                    raise ValueError(f"Invalid {low}/{high}: {item['id']}")
            if not isfinite(float(item["额定制冷量"])) or item["额定制冷量"] <= 0:
                raise ValueError(f"Invalid rated capacity: {item['id']}")
        if item["kind"] in {"冷冻水泵", "冷却水泵"}:
            from engine.models.pump_lookup import (read_pump_data, fit_pump_model,
                                                   pump_grade_for_points, set_operating_flow_range)
            points, source_metadata = read_pump_data(item["file"]) if item["file"] else ([], {})
            item.update(source_metadata)
            if pump_grade_for_points(points) != 'A':
                if any(min(point) <= 0 for point in points) or any(b[0] <= a[0]
                                                                           for a, b in zip(points, points[1:])):
                    raise ValueError(f"Pump curve must have positive data and unique flows: {item['id']}")
                from engine.models.rated_models import calibrate_pump_points
                points = calibrate_pump_points(item, points)
                operating_range = set_operating_flow_range(item, points)
                item["model_grade"] = pump_grade_for_points(points)
                item['curve_model'] = fit_pump_model(points, item['额定流量'], item['额定扬程'],
                                                     item['model_grade'], operating_range)
                item['model_calibration']['predicted_head_m'] = item['额定扬程']
                item['model_calibration']['curve_fit'] = item['curve_model']['source_fit']
                item["model_selection_reason"] = (f"{len(points)}组Q-H-η，"
                    f"{item['curve_model']['method']}系数辨识；配置额定Q/H校准；泵轴效率独立建模")
            else:
                from engine.models.rated_models import build_pump
                build_pump(item)
                if item["file"]:
                    item["model_selection_reason"] = "Q-H-η有效组数少于3或缺少必要参数，按配置额定点建立A级"
                points = item["points"]
            if item["是否采用变频水泵"] not in {"是", "否"} or item["变频专用电机"] not in {"是", "否"}:
                raise ValueError(f"Invalid pump control flag: {item['id']}")
            if item["是否采用变频水泵"] == "是" and not 0 < item["最低运行频率"] <= 50:
                raise ValueError(f"Invalid pump frequency limits: {item['id']}")
            item["points"] = points
            set_operating_flow_range(item, points)
            item["efficiency_points"] = [
                (flow, 1000 * 9.80665 * flow * head / 3600000 / shaft,
                 1000 * 9.80665 * flow * head / 3600000 / shaft)
                for flow, head, shaft in points
            ]
        if item["kind"] == "冷却塔":
            rating_fields = {"rated_water_m3h": "额定冷却水量", "rated_cw_outlet_c": "额定出塔水温",
                             "rated_hot_c": "额定进塔水温", "rated_wet_bulb_c": "额定湿球温度",
                             "rated_air_m3h": "风机风量", "rated_fan_kw": "风机功率"}
            source_ratings = {}
            if item["file"]:
                if item["file"].suffix.lower() == ".csv":
                    import csv
                    source_rows = list(csv.reader(item["file"].read_text(encoding="utf-8-sig").splitlines()))
                else:
                    source_book = load_workbook(item["file"], read_only=True, data_only=True)
                    source_rows = list(source_book.active.values)
                    source_book.close()
                source_ratings = {str(row[0]): row[2] for row in source_rows if len(row) >= 3}
            legacy_labels = {"额定冷却水量": "冷却水量", "额定出塔水温": "出塔水温",
                             "额定进塔水温": "进塔水温", "额定湿球温度": "湿球温度",
                             "风机风量": "风机风量", "风机功率": "输入功率"}
            for key, field in rating_fields.items():
                value = item.get(field)
                if value in (None, ""):
                    value = source_ratings.get(legacy_labels[field])
                try:
                    item[key] = float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{item['id']}: A级冷却塔缺少 {field}") from exc
            item["rated_rejection_kw"] = 1.163 * item["rated_water_m3h"] * (
                item["rated_hot_c"] - item["rated_cw_outlet_c"])
            from engine.models.tower_models import read_tower_points, tower_grade, fit_tower_model
            tower_points = read_tower_points(item['file']) if item['file'] else []
            grade = tower_grade(tower_points)
            reason = f'{len(tower_points)}组有效塔工况，水量×风量×湿球覆盖'
            for candidate in (['C', 'B'] if grade == 'C' else ['B'] if grade == 'B' else []):
                try:
                    item['tower_model'] = fit_tower_model(tower_points, item, by_row[34], candidate)
                    item['model_grade'] = candidate
                    break
                except (ValueError, OverflowError) as exc:
                    reason += f'；{candidate}级辨识失败：{exc}'
            item['model_selection_reason'] = (reason + f"；采用{item.get('model_grade', 'A')}级"
                                             if tower_points else '无多工况塔性能表，采用A级额定点模型')
            item['tower_c1'], item['tower_c2'], item['tower_c3'] = tower_coefs
            from engine.models.rated_models import calibrate_tower
            calibrate_tower(item, by_row[33], by_row[34])
            if item.get('tower_model'):
                item['model_calibration']['source_fit'] = item['tower_model']['source_fit']
            if any(not isfinite(item[key]) or item[key] <= 0 for key in
                   ("rated_water_m3h", "rated_air_m3h", "rated_rejection_kw", "rated_fan_kw")):
                raise ValueError(f"Invalid tower specification: {item['id']}")
            if not 0 < item["最低布水量比例"] <= item["最高布水量比例"]:
                raise ValueError(f"Invalid tower water limits: {item['id']}")
            if item["风机是否变频"] not in {"是", "否"}:
                raise ValueError(f"Invalid tower control flag: {item['id']}")
            if item["风机是否变频"] == "是" and not 0 < item["最低风机频率"] <= 50:
                raise ValueError(f"Invalid tower frequency limits: {item['id']}")
        if item["kind"] == "主机":
            key = item["file"]
            from engine.models.chiller_coefficients import chiller_class
            item['chiller_class'] = chiller_class(item)
            item["model_reference_conditions"] = reference_conditions.get(item["id"])
            action = next((a for a in model_actions if a["source"] == key.name), None) if key else None
            if action is None or action["predictor_type"] == "single_point_peak":
                from engine.models.rated_models import build_chiller
                build_chiller(item, item["model_reference_conditions"], runtime_bounds, paths.root)
                if key:
                    item["model_selection_reason"] = action.get("reason", "单点性能表不满足B/C入口，按审核表额定点建立A级") if action else "性能数据不足，按审核表建立A级"
            else:
                if key not in model_cache:
                    model_cache[key] = ChillerPredictor.load(paths.model_for(key), key)
                item["power_model"] = model_cache[key]
                item["model_grade"] = "C" if action["predictor_type"] in {
                    "eir_poly2+calibrated_carnot", "eir_poly4+calibrated_carnot",
                    "piecewise_quadratic_rsm", "c_anchored_interpolation"} else "B"
                item["model_file"] = str(paths.model_for(key).relative_to(paths.root))
            if item["power_model"].predictor_type in {"calibrated_carnot", "single_point_peak"} and item["model_reference_conditions"] is None:
                raise ValueError(f"Missing reference temperatures for sparse estimator: {item['id']} in sheet 设备配置")
            if item["model_grade"] != "A":
                from engine.models.rated_models import calibrate_chiller
                calibrate_chiller(item)
            item["model_runtime_bounds"] = runtime_bounds
            item["plr_axis"] = list(item["power_model"].bounds["plr"])
    if float(system["系统设计峰值冷负荷"]) <= 0:
        raise ValueError("Design peak cooling load must be positive")
    towers = [item for item in active.values() if item["kind"] == "冷却塔"]
    chillers = [item for item in active.values() if item["kind"] == "主机"]
    check_chiller_flow_limits = all(item["model_grade"] == "C" for item in active.values()
                                    if item["kind"] == "主机")
    for item in equipment.values():
        if item["kind"] == "主机":
            item["check_chiller_flow_limits"] = check_chiller_flow_limits
    if not towers or not chillers or not any(item["kind"] == "冷却水泵" for item in active.values()):
        raise ValueError("Active chillers, cooling-water pumps and towers must exist")
    rated_cw_inlet_c = sum(t["rated_water_m3h"] * t["rated_cw_outlet_c"] for t in towers) / sum(t["rated_water_m3h"] for t in towers)
    rated_chiller_rejection_kw = 0.0
    for chiller in chillers:
        rated_cop = chiller.get("rated_cop")
        if rated_cop is None:
            raise ValueError(f"Configuration must provide 名义工况COP: {chiller['id']}")
        rated_kw = float(chiller["额定制冷量"])
        rated_chiller_rejection_kw += rated_kw * (1 + 1 / (rated_cop * chiller["cop_multiplier"]))
    tower_capacity_ratio = rated_chiller_rejection_kw / sum(tower["rated_rejection_kw"] for tower in towers)
    if any(not isfinite(float(by_row[r])) or by_row[r] < 0 for r in (30, 31)):
        raise ValueError("Minimum on/off hours must be finite and nonnegative")
    book.close()
    return {"system": system, "by_row": by_row, "equipment": active, "all_equipment": equipment,
            "check_chiller_flow_limits": check_chiller_flow_limits,
            "chw_flow_control": {"mode": flow_rule, "alpha": alpha if flow_rule == "负荷-流量模型" else None,
                                 "delta_c": shared_delta if not mode_flow_column and shared_delta_column and flow_rule == "温差控制" else None},
            "strategy_flow_controls": strategy_flow_controls,
            "configuration_notes": configuration_notes, "model_actions": model_actions, "runtime_bounds": runtime_bounds, "strategy_controls": controls,
            "topology": {key: value[0] for key, value in topology.items()},
            "tower_capacity_ratio": tower_capacity_ratio, "rated_cw_reference_c": rated_cw_inlet_c,
            "hydraulic_coefficients": {
                "chw": {"h0_m": fixed_chw, "s": (by_row[19] - fixed_chw) / by_row[18] ** 2},
                "cw": {"h0_m": by_row[23], "s": (by_row[22] - by_row[23]) / by_row[21] ** 2}}}
