"""Validate project parameters against the user's Excel boundary workbook."""

import ast
import math
import re
from pathlib import Path

from openpyxl import load_workbook

from app.domain import schema
from app.services import load_service

WORKBOOK_NAMES = ("预检与审核参数清单261204.xlsx", "预检与审核参数清单.xlsx")
SHEETS = {
    "冷水机组": "chiller",
    "冷冻水泵": "chw_pump",
    "冷却水泵": "cw_pump",
    "冷却塔": "tower",
}


def _boundary(expression, context):
    if expression in (None, ""):
        return None
    if isinstance(expression, (int, float)):
        return float(expression)
    names = {key: float(value) for key, value in context.items()
             if isinstance(value, (int, float)) and math.isfinite(value)}
    names.update({"额定流量": names.get("额定流量", 0),
                  "冷冻水额定流量": names.get("冷冻水额定流量", 0),
                  "冷却水额定流量": names.get("冷却水额定流量", 0),
                  "水量": names.get("额定冷却水量", 0)})
    source = re.sub(r"(\d+(?:\.\d+)?)%", r"(\1/100)", str(expression).replace(" ", ""))
    tree = ast.parse(source, mode="eval")

    def evaluate(node):
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in (ast.Add, ast.Sub, ast.Mult, ast.Div):
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            return left / right
        raise ValueError(f"无法识别的边界表达式：{expression}")

    return evaluate(tree)


def _read_rules(path):
    book = load_workbook(path, read_only=True, data_only=True)
    rules = {}
    for sheet in book.worksheets:
        for row in sheet.iter_rows(min_row=7, values_only=True):
            if len(row) < 7 or not row[1]:
                continue
            rules.setdefault(sheet.title, {})[str(row[1]).strip()] = (row[6], row[7] if len(row) > 7 else None)
    book.close()
    return rules


def _check(label, value, bounds, context):
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return []
    low = _boundary(bounds[0], context)
    high = _boundary(bounds[1], context)
    issues = []
    if low is not None and value < low:
        issues.append(f"{label}低于下限")
    if high is not None and value > high:
        issues.append(f"{label}高于上限")
    return issues


def _workbook_path(root, workbook_path):
    if workbook_path:
        return Path(workbook_path)
    directories = (Path(root), Path.home() / "Desktop")
    return next((directory / name for name in WORKBOOK_NAMES for directory in directories
                 if (directory / name).is_file()), None)


def audit(project, root, workbook_path=None):
    """Return boundary violations from the workbook, including equipment IDs."""
    path = _workbook_path(root, workbook_path)
    if path is None or not path.is_file():
        return []
    rules = _read_rules(path)
    findings = []
    for sheet_name, kind in SHEETS.items():
        parameter_rules = rules.get(sheet_name, {})
        for device in project.get("devices", []):
            if device.get("kind") != kind:
                continue
            params = device.get("params") or {}
            context = dict(params)
            context.setdefault("冷冻水额定流量", params.get("冷冻水额定流量", 0))
            context.setdefault("冷却水额定流量", params.get("冷却水额定流量", 0))
            context.setdefault("额定流量", params.get("额定流量", 0))
            param_keys = {
                "额定冷冻水流量": "冷冻水额定流量",
                "额定冷却水流量": "冷却水额定流量",
                "综合效率修正系数": "水泵综合效率修正系数",
                "散热能力修正系数": "冷却塔散热能力修正系数",
                "是否变频": "是否变频冷水机组" if kind == "chiller" else
                    "是否采用变频水泵" if kind in {"chw_pump", "cw_pump"} else "风机是否变频",
                "专用变频电机": "变频专用电机",
                "风机变频": "风机是否变频",
            }
            for parameter, bounds in parameter_rules.items():
                key = param_keys.get(parameter, parameter)
                if key not in params:
                    continue
                findings.extend(f"{device['id']} {issue}" for issue in
                                _check(parameter, params[key], bounds, context))

    system = project.get("system") or {}
    derived = schema.derived_system_values(project)
    values = {
        "额定冷冻水流量": derived["chw_flow_m3h"],
        "水系统水阻": system.get("chw_design_head_m", 0),
        "设定压差": system.get("chw_pressure_setpoint_kpa", 0),
        "设计扬程": system.get("cw_design_head_m", 0),
        "塔净水头": schema.tower_static_head(project),
        "供水温度下限": system.get("chw_supply_min_c"),
        "供水温度上限": system.get("chw_supply_max_c"),
        "冷冻水最小温差": system.get("chw_delta_min_c"),
        "冷冻水最大温差": system.get("chw_delta_max_c"),
        "额定冷却水流量": derived["cw_flow_m3h"],
        "进主机温度下限": system.get("cw_inlet_min_c"),
        "进主机温度上限": system.get("cw_inlet_max_c"),
        "冷却水最小温差": system.get("cw_delta_min_c"),
        "冷却水最大温差": system.get("cw_delta_max_c"),
        "冷却塔性能系数 c1": system.get("tower_coefficient_c1"),
        "冷却塔性能系数 c2": system.get("tower_coefficient_c2"),
        "冷却塔性能系数 c3": system.get("tower_coefficient_c3"),
        "工程设计峰值负荷": system.get("design_peak_load_kw"),
        "运行设备总制冷量": derived["capacity_kw"],
        "设定压差水头": system.get("pressure_setpoint_m", 0),
        "末端水阻": system.get("terminal_resistance_m", 0),
        "冷冻水管网水阻": system.get("network_resistance_m", 0),
        "机房水阻": system.get("plant_resistance_m", 0),
    }
    pump_heads = [d["params"].get("额定扬程", 0) for d in project.get("devices", [])
                  if d.get("kind") == "cw_pump" and not d.get("standby")]
    towers = [d["params"].get("冷却塔静扬程", 0) for d in project.get("devices", [])
              if d.get("kind") == "tower"]
    contexts = {
        "冷冻水系统": {},
        "冷却水系统": {"冷却水泵额定扬程": max(pump_heads, default=0)},
    }
    contexts["冷冻水系统"]["末端水阻"] = system.get("terminal_resistance_m", 0)
    contexts["冷冻水系统"]["冷冻水管网水阻"] = system.get("network_resistance_m", 0)
    contexts["冷冻水系统"]["管网水阻"] = system.get("network_resistance_m", 0)
    contexts["冷冻水系统"]["机房水阻"] = system.get("plant_resistance_m", 0)
    contexts["冷冻水系统"]["设定压差水头"] = system.get("pressure_setpoint_m", 0)
    contexts["冷冻水系统"]["水系统水阻"] = system.get("chw_design_head_m", 0)
    for sheet_name, context in contexts.items():
        for parameter, bounds in rules.get(sheet_name, {}).items():
            if parameter in values:
                findings.extend(_check(f"{sheet_name} {parameter}", values[parameter], bounds, context))
    load_file = (project.get("load") or {}).get("file")
    if load_file:
        try:
            values["负荷表峰值"] = load_service.building_load_peak(
                Path(root) / "input" / "Cooling Load" / load_file)
        except (OSError, ValueError):
            pass
    values["计算使用的峰值"] = max(float(system.get("design_peak_load_kw") or 0),
                              float(values.get("负荷表峰值") or 0))
    for parameter, bounds in rules.get("峰值负荷", {}).items():
        if parameter in values:
            findings.extend(_check(f"峰值负荷 {parameter}", values[parameter], bounds,
                                   {"运行设备总制冷量": derived["capacity_kw"]}))
    return findings
