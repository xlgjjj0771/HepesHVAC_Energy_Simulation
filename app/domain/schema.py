"""工程配置 project.json 的建立、校验与读写。"""

import json
import math
from pathlib import Path

from app.domain.categories import ID_PREFIX, KIND_LABELS, engine_chiller_type, is_calculable, split_path
from app.domain.modes import MODE_LABELS, MODE_ORDER

SCHEMA_VERSION = 1

DEFAULT_OPTIMIZER = "lionOPT"

# 负荷-流量指数默认值（与引擎内置口径一致）。
FLOW_ALPHA_DEFAULT = 1.0
WET_BULB_CHW_COEFFICIENT_DEFAULT = 0.0
WET_BULB_CHW_REFERENCE_DEFAULT = 20.0

# 冷却塔性能系数：工程键、显示名、默认值、下限、上限（None 表示不限上限）。
# 仅影响采用 A 级额定点模型的冷却塔（有可辨识性能表的塔按性能表计算）。
TOWER_COEFFICIENTS = (
    ("tower_coefficient_c1", "冷却塔性能系数 c1", 4.2, 1.53, 4.43),
    ("tower_coefficient_c2", "冷却塔性能系数 c2", 1.32, 0.62, 1.32),
    ("tower_coefficient_c3", "冷却塔性能系数 c3", 1.11, 0.0, None),
)

REQUIRED_KIND_KEYS = {
    "chiller": ("额定制冷量", "额定COP", "最小负荷率", "最大负荷率",
                "蒸发器最小流量", "蒸发器最大流量", "冷凝器最小流量", "冷凝器最大流量"),
    "chw_pump": ("额定流量", "额定扬程", "工频最小流量", "工频最大流量"),
    "cw_pump": ("额定流量", "额定扬程", "工频最小流量", "工频最大流量"),
    "tower": ("额定冷却水量", "额定出塔水温", "额定进塔水温", "额定湿球温度",
              "风机风量", "风机功率", "最低布水量比例", "最高布水量比例"),
    "terminal": (),
}

PUMP_FLOW_LIMIT_PRESETS = {
    "工频最小流量": ("额定流量", 0.30),
    "工频最大流量": ("额定流量", 1.30),
}
FLOW_LIMIT_PRESETS = {
    "chiller": {
        "蒸发器最小流量": ("冷冻水额定流量", 0.40),
        "蒸发器最大流量": ("冷冻水额定流量", 1.20),
        "冷凝器最小流量": ("冷却水额定流量", 0.40),
        "冷凝器最大流量": ("冷却水额定流量", 1.20),
    },
    "chw_pump": PUMP_FLOW_LIMIT_PRESETS,
    "cw_pump": PUMP_FLOW_LIMIT_PRESETS,
}

REQUIRED_CONTROL_KEYS = ("chw_flow_mode", "cw_delta_c", "cw_inlet_rule", "chw_supply_rule")


class ProjectError(ValueError):
    """工程配置不满足引擎输入要求。"""


def blank_project(name, design_peak_load_kw=0.0):
    project = {
        "schema_version": SCHEMA_VERSION,
        "project": {"name": name, "created": "", "engine": "V11.11"},
        "system": {
            "design_peak_load_kw": float(design_peak_load_kw),
            "design_peak_source": "auto",
            "design_valley_load_kw": None,
            "chiller_chw_pump_link": "一对一配套",
            "chiller_cw_pump_link": "一对一配套",
            "chiller_tower_link": "公共母管自由组合",
            "chw_supply_min_c": 7.0, "chw_supply_max_c": 9.0,
            "cw_inlet_min_c": 20.0, "cw_inlet_max_c": 35.0,
            "chw_delta_min_c": 3.0, "chw_delta_max_c": 5.0,
            "cw_delta_min_c": 3.0, "cw_delta_max_c": 5.0,
            "chw_design_flow_m3h": 0.0,
            "terminal_resistance_m": 5.0, "network_resistance_m": 8.0,
            "plant_resistance_m": 12.0,
            "pressure_setpoint_kind": "最不利末端",
            "cw_design_flow_m3h": 0.0, "cw_design_head_m": 25.0,
            "cw_static_head_m": 0.0,
            "chw_bypass_allowed": "是", "chw_bypass_max_percent": 50.0,
            "cw_bypass_allowed": "否", "cw_bypass_max_percent": None,
            "startup_reference_hours": 0.25,
            "min_on_hours": 0.25, "min_off_hours": 0.0,
            "water_density_kg_m3": 1000.0, "air_density_kg_m3": 1.2,
            "flow_model_alpha": FLOW_ALPHA_DEFAULT,
            "tower_coefficient_c1": 4.2, "tower_coefficient_c2": 1.32,
            "tower_coefficient_c3": 1.11,
            "wet_bulb_chw_coefficient": WET_BULB_CHW_COEFFICIENT_DEFAULT,
            "wet_bulb_chw_reference_c": WET_BULB_CHW_REFERENCE_DEFAULT,
        },
        "control": {
            "M1": {"chw_flow_mode": "负荷-流量模型", "chw_delta_c": None, "cw_delta_c": 5.0,
                   "cw_inlet_rule": "湿球温度+最小逼近度", "chw_supply_rule": "负荷-温度规则",
                   "chw_supply_fixed_c": None},
            "M2": {"chw_flow_mode": "负荷-流量模型", "chw_delta_c": None, "cw_delta_c": 5.0,
                   "cw_inlet_rule": "湿球温度+最小逼近度", "chw_supply_rule": "负荷-温度规则",
                   "chw_supply_fixed_c": None},
            "M3": {"chw_flow_mode": "负荷-流量模型", "chw_delta_c": None, "cw_delta_c": 5.0,
                   "cw_inlet_rule": "湿球温度+最小逼近度", "chw_supply_rule": "负荷-温度规则",
                   "chw_supply_fixed_c": None},
        },
        "devices": [],
        "load": {"source": "none", "file": None, "generated_at": None, "active": False},
        "run": {"modes": ["M0", "M1", "M2", "M3", "M4"], "optimizer": DEFAULT_OPTIMIZER},
        "ui": {"canvas": {}},
    }
    system = project["system"]
    system["pressure_setpoint_m"] = default_pressure_setpoint(system)
    sync_hydraulic(system)
    return project


def new_device(kind, device_id, category_path="", model_name=""):
    if kind not in KIND_LABELS:
        raise ProjectError(f"未知设备类别：{kind}")
    device = {
        "id": device_id,
        "kind": kind,
        "category_path": category_path,
        "model_name": model_name,
        "standby": False,
        "params": default_params(kind),
        "performance": {"source": "default", "file": None, "sha256": None, "grade": None},
    }
    if kind == "chiller":
        if split_path(category_path)[1:2] == ["定频"]:
            device["params"]["是否变频冷水机组"] = "否"
        device["bindings"] = {"chwp": None, "cwp": None, "ct": None}
    return device


def default_params(kind):
    common = {"备用设备": "否"}
    if kind == "chiller":
        return {**common, "是否变频冷水机组": "是", "设备衰减系数": 0.9,
                "最小负荷率": 20.0, "最大负荷率": 100.0,
                "冷冻水进水额定温度": 12.0, "用户模型工况冷冻水出水温度": 7.0,
                "冷却水进水额定温度": 30.0, "用户模型工况冷却水出水温度": 35.0}
    if kind in ("chw_pump", "cw_pump"):
        return {**common, "是否采用变频水泵": "是", "变频专用电机": "是",
                "水泵综合效率修正系数": 0.85, "最低运行频率": 30.0}
    if kind == "tower":
        return {**common, "风机是否变频": "是", "冷却塔散热能力修正系数": 0.8,
                "最低布水量比例": 30.0, "最高布水量比例": 120.0,
                "最低风机频率": 30.0, "冷却塔静扬程": 5.0}
    if kind == "terminal":
        return {}
    raise ProjectError(f"未知设备类别：{kind}")


def next_device_id(project, kind):
    prefix = ID_PREFIX[kind]
    used = 0
    for device in project.get("devices", []):
        if device.get("kind") != kind:
            continue
        tail = str(device.get("id", "")).split("-")[-1]
        if tail.isdigit():
            used = max(used, int(tail))
    return f"{prefix}-{used + 1:02d}"


def flow_limit_defaults(kind, params):
    """从有效的额定流量生成设备卡片的预设值，单位 m³/h。"""
    defaults = {}
    for key, (rated_key, ratio) in FLOW_LIMIT_PRESETS.get(kind, {}).items():
        rated = params.get(rated_key)
        if isinstance(rated, (int, float)) and math.isfinite(rated) and rated > 0:
            defaults[key] = round(rated * ratio, 3)
    return defaults


def chiller_flow_rates(params):
    """按额定工况计算冷冻水／冷却水额定流量。

    流量 G = Q × 0.863 / ΔT（0.863 ≈ 1/(ρ·c_p)，ρ·c_p ≈ 1.163 kWh/(m³·K)）；
    冷却水侧取冷凝热 Q_cond = Q×(1 + 1/COP)。
    """
    capacity = float(params.get("额定制冷量") or 0)
    cop = float(params.get("额定COP") or 0)
    chw_in = float(params.get("冷冻水进水额定温度") or 0)
    chw_out = float(params.get("用户模型工况冷冻水出水温度") or 0)
    cw_in = float(params.get("冷却水进水额定温度") or 0)
    cw_out = float(params.get("用户模型工况冷却水出水温度") or 0)
    chw = capacity * 0.863 / (chw_in - chw_out) if chw_in > chw_out else 0.0
    cw = capacity * (1.0 / cop + 1.0) * 0.863 / (cw_out - cw_in) if cop > 0 and cw_out > cw_in else 0.0
    return round(chw, 3), round(cw, 3)


def derived_system_values(project):
    """统计可调用（非备用）冷水机组的制冷量与额定流量。"""
    capacity = chw_flow = cw_flow = 0.0
    for device in project.get("devices", []):
        if device.get("kind") != "chiller" or device.get("standby"):
            continue
        params = device.get("params") or {}
        capacity += float(params.get("额定制冷量") or 0)
        chw_flow += float(params.get("冷冻水额定流量") or 0)
        cw_flow += float(params.get("冷却水额定流量") or 0)
    return {"capacity_kw": round(capacity, 3),
            "chw_flow_m3h": round(chw_flow, 3),
            "cw_flow_m3h": round(cw_flow, 3)}


def tower_static_head(project):
    """塔净水头取各冷却塔静扬程的最大值。"""
    values = [float((device.get("params") or {}).get("冷却塔静扬程") or 0)
              for device in project.get("devices", []) if device.get("kind") == "tower"]
    return round(max(values) if values else 0.0, 3)


def water_resistance_total(system):
    """系统水阻 = 末端 + 冷冻水管网 + 机房。"""
    return round(sum(float(system.get(key) or 0) for key in
                     ("terminal_resistance_m", "network_resistance_m", "plant_resistance_m")), 3)


def default_pressure_setpoint(system):
    terminal = float(system.get("terminal_resistance_m") or 0)
    network = float(system.get("network_resistance_m") or 0)
    if system.get("pressure_setpoint_kind") == "机房供、回水集管间":
        return round(terminal + network, 3)
    return round(terminal, 3)


def sync_hydraulic(system):
    """把系统水阻与设定压差写入引擎使用的设计扬程与 kPa 设定值。

    系统曲线由设计工况点 (Q_设计, H_设计) 与零流量静扬程 H₀（设定压差）唯一确定：
    H(Q) = H₀ + (H_设计 − H₀)·(Q/Q_设计)²。
    """
    total = water_resistance_total(system)
    system["chw_design_head_m"] = total
    system["chw_pressure_setpoint_kpa"] = round(
        float(system.get("pressure_setpoint_m") or 0) * 9.80665, 6)
    return total


def normalize(project):
    """补齐可省略的默认值，并写入由分类与设备参数推导的引擎参数。"""
    project.setdefault("schema_version", SCHEMA_VERSION)
    project.setdefault("project", {})["engine"] = "V11.11"
    project.setdefault("ui", {}).setdefault("canvas", {})
    run = project.setdefault("run", {"modes": ["M1", "M2", "M3", "M4"]})
    if run.get("optimizer") in (None, "", "twincool"):
        run["optimizer"] = DEFAULT_OPTIMIZER
    # 旧工程迁移：控制方式旧名统一到现行名称
    for setting in (project.get("control") or {}).values():
        if not isinstance(setting, dict):
            continue
        if setting.get("chw_flow_mode") == "二八特征模型":
            setting["chw_flow_mode"] = "负荷-流量模型"
        if setting.get("chw_supply_rule") == "内置温度规则":
            setting["chw_supply_rule"] = "负荷-温度规则"
    system = project.setdefault("system", {})
    system["min_off_hours"] = 0.0
    # 峰值负荷来源：auto（随负荷表峰值自动更新）或 manual（手工填写）。
    system.setdefault("design_peak_source", "auto")
    system.setdefault("design_valley_load_kw", None)
    # 旧工程迁移：冷却塔性能系数缺省时沿用引擎内置值。
    for key, _label, default, _low, _high in TOWER_COEFFICIENTS:
        system.setdefault(key, default)
    system.setdefault("wet_bulb_chw_coefficient", WET_BULB_CHW_COEFFICIENT_DEFAULT)
    system.setdefault("wet_bulb_chw_reference_c", WET_BULB_CHW_REFERENCE_DEFAULT)
    for device in project.get("devices", []):
        device.setdefault("model_name", "")
        device.setdefault("category_path", "")
        device.setdefault("standby", False)
        device.setdefault("performance", {"source": "default", "file": None,
                                          "sha256": None, "grade": None})
        if device["kind"] == "terminal":
            device.setdefault("params", {})
            continue
        params = device.setdefault("params", default_params(device["kind"]))
        params.setdefault("备用设备", "是" if device["standby"] else "否")
        if device["kind"] == "chiller":
            device.setdefault("bindings", {"chwp": None, "cwp": None, "ct": None})
            params.setdefault("设备衰减系数", 0.9)
            if not params.get("冷冻水额定流量") or not params.get("冷却水额定流量"):
                chw, cw = chiller_flow_rates(params)
                if not params.get("冷冻水额定流量"):
                    params["冷冻水额定流量"] = chw
                if not params.get("冷却水额定流量"):
                    params["冷却水额定流量"] = cw
            if is_calculable("chiller", device["category_path"]):
                params["冷水机组类型"] = engine_chiller_type(device["category_path"])
        elif device["kind"] in ("chw_pump", "cw_pump"):
            params.setdefault("水泵综合效率修正系数", 0.85)
            params.pop("最高运行频率", None)
        elif device["kind"] == "tower":
            params.setdefault("冷却塔散热能力修正系数", 0.8)
            params.pop("最高风机频率", None)
            # 旧工程迁移：缺少塔静扬程时沿用原系统静扬程，保持引擎输入不变
            params.setdefault("冷却塔静扬程", float(system.get("cw_static_head_m") or 0))
        for key, value in flow_limit_defaults(device["kind"], params).items():
            params.setdefault(key, value)
    if "terminal_resistance_m" not in system:
        # 旧工程迁移：保留原设计扬程与设定压差，拆分为水阻三项
        setpoint_m = round(float(system.get("chw_pressure_setpoint_kpa") or 0) / 9.80665, 3)
        head = float(system.get("chw_design_head_m") or 0)
        system["terminal_resistance_m"] = setpoint_m
        system["network_resistance_m"] = 0.0
        system["plant_resistance_m"] = max(0.0, round(head - setpoint_m, 3))
        system["pressure_setpoint_kind"] = "最不利末端"
        system["pressure_setpoint_m"] = setpoint_m
    system.setdefault("terminal_resistance_m", 0.0)
    system.setdefault("network_resistance_m", 0.0)
    system.setdefault("plant_resistance_m", 0.0)
    system.setdefault("pressure_setpoint_kind", "最不利末端")
    if "pressure_setpoint_m" not in system:
        system["pressure_setpoint_m"] = default_pressure_setpoint(system)
    derived = derived_system_values(project)
    system["chw_design_flow_m3h"] = derived["chw_flow_m3h"]
    system["cw_design_flow_m3h"] = derived["cw_flow_m3h"]
    system["cw_static_head_m"] = tower_static_head(project)
    sync_hydraulic(system)
    return project


def load(path):
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    return normalize(data)


def save(path, project):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalize(project)
    validate(project, strict=False)
    path.write_text(json.dumps(project, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def validate(project, root=None, strict=True):
    """校验工程配置。

    strict=False 用于保存草稿：允许尚无设备、尚无负荷文件；
    strict=True 用于生成引擎输入，要求设备、关联与负荷齐备。
    """
    if project.get("schema_version") != SCHEMA_VERSION:
        raise ProjectError(f"工程文件版本不受支持：{project.get('schema_version')!r}")
    name = str(project.get("project", {}).get("name") or "").strip()
    if not name:
        raise ProjectError("工程名称为空")
    system = project.get("system") or {}
    for key in ("design_peak_load_kw", "chw_supply_min_c", "chw_supply_max_c",
                "cw_inlet_min_c", "cw_inlet_max_c", "chw_delta_min_c", "chw_delta_max_c",
                "cw_delta_min_c", "cw_delta_max_c", "chw_design_flow_m3h", "chw_design_head_m",
                "cw_design_flow_m3h", "cw_design_head_m", "cw_static_head_m",
                "water_density_kg_m3", "air_density_kg_m3"):
        _number(system, key, "系统参数")
    if float(system["design_peak_load_kw"]) < 0:
        raise ProjectError("系统设计峰值冷负荷不能为负")
    if system.get("design_valley_load_kw") is not None and _number(system, "design_valley_load_kw", "系统参数") < 0:
        raise ProjectError("全年谷值负荷不能为负")
    coefficient = _number(system, "wet_bulb_chw_coefficient", "系统参数")
    reference = _number(system, "wet_bulb_chw_reference_c", "系统参数")
    if not 0 <= coefficient <= 0.5:
        raise ProjectError("湿球-冷冻水修正系数须在 0~0.5 之间")
    if not 18 <= reference <= 32:
        raise ProjectError("参考湿球温度须在 18~32℃ 之间")
    for key, label, _default, low, high in TOWER_COEFFICIENTS:
        value = _number(system, key, "系统参数")
        if high is None:
            if value <= 0:
                raise ProjectError(f"{label} 须大于 0")
        elif not low <= value <= high:
            raise ProjectError(f"{label} 须在 {low:g}~{high:g} 之间")
    if strict:
        if float(system["chw_design_flow_m3h"]) <= 0:
            raise ProjectError("运行中的冷水机组缺少额定冷冻水流量")
        if float(system["cw_design_flow_m3h"]) <= 0:
            raise ProjectError("运行中的冷水机组缺少额定冷却水流量")
        if float(system["chw_design_head_m"]) <= 0:
            raise ProjectError("请先在左侧“系统水阻”填写末端水阻、冷冻水管网水阻与机房水阻")
        if float(system.get("pressure_setpoint_m") or 0) > float(system["chw_design_head_m"]) + 1e-9:
            raise ProjectError("设定压差不得大于系统水阻")
    for key in ("chiller_chw_pump_link", "chiller_cw_pump_link", "chiller_tower_link"):
        if system.get(key) not in ("一对一配套", "公共母管自由组合"):
            raise ProjectError(f"{key} 必须为“一对一配套”或“公共母管自由组合”")
    devices = project.get("devices") or []
    if strict and not devices:
        raise ProjectError("工程内没有设备")
    seen = set()
    for device in devices:
        device_id = str(device.get("id") or "").strip()
        kind = device.get("kind")
        if kind not in KIND_LABELS:
            raise ProjectError(f"设备 {device_id!r} 类别无效")
        if not device_id:
            raise ProjectError("存在未编号的设备")
        if device_id in seen:
            raise ProjectError(f"设备ID重复：{device_id}")
        seen.add(device_id)
        prefix = f"{ID_PREFIX[kind]}-"
        if not device_id.startswith(prefix):
            raise ProjectError(f"设备ID {device_id} 应以 {prefix} 开头")
        if device.get("standby") not in (True, False):
            raise ProjectError(f"{device_id} 的备用标记无效")
        _validate_params(device)
        _validate_performance(device, root)
        if kind == "chiller":
            if not is_calculable("chiller", device.get("category_path")):
                raise ProjectError(
                    f"{device_id} 的分类 {device.get('category_path') or '未设置'} 暂不支持计算，"
                    "当前版本不能加入工程")
            _validate_bindings(device, devices)
    _validate_topology(project, system, strict)
    _validate_control(project)
    if strict:
        _validate_load(project, root)
    modes = (project.get("run") or {}).get("modes") or []
    if not modes or any(mode not in MODE_ORDER for mode in modes):
        raise ProjectError("运行模式必须从 " + "、".join(MODE_LABELS[mode] for mode in MODE_ORDER)
                           + " 中选择")


def _number(mapping, key, owner):
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProjectError(f"{owner}缺少有效数值：{key}")
    return float(value)


def _positive(mapping, key, owner):
    value = _number(mapping, key, owner)
    if value <= 0:
        raise ProjectError(f"{owner}的 {key} 必须大于 0")
    return value


def _validate_params(device):
    device_id, kind = device["id"], device["kind"]
    if kind == "terminal":
        return
    params = device.get("params") or {}
    if params.get("备用设备") not in ("是", "否"):
        raise ProjectError(f"{device_id} 的备用设备必须为是/否")
    for key in REQUIRED_KIND_KEYS[kind]:
        _positive(params, key, device_id)
    if kind == "chiller":
        if params.get("是否变频冷水机组") not in ("是", "否"):
            raise ProjectError(f"{device_id} 缺少是否变频冷水机组")
        if float(params["最小负荷率"]) > float(params["最大负荷率"]):
            raise ProjectError(f"{device_id} 的最小负荷率不得大于最大负荷率")
        try:
            engine_chiller_type(device.get("category_path"))
        except ValueError as exc:
            raise ProjectError(str(exc)) from exc
    elif kind in ("chw_pump", "cw_pump"):
        for key in ("是否采用变频水泵", "变频专用电机"):
            if params.get(key) not in ("是", "否"):
                raise ProjectError(f"{device_id} 的 {key} 必须为是/否")
        if params["是否采用变频水泵"] == "是":
            if not 0 < float(params.get("最低运行频率", 0)) <= 50:
                raise ProjectError(f"{device_id} 的最低运行频率须大于0且不超过50Hz")
    elif kind == "tower":
        if params.get("风机是否变频") not in ("是", "否"):
            raise ProjectError(f"{device_id} 的风机是否变频必须为是/否")
        if float(params["最低布水量比例"]) > float(params["最高布水量比例"]):
            raise ProjectError(f"{device_id} 的布水量比例下限不得大于上限")
        if params["风机是否变频"] == "是" and not 0 < float(params.get("最低风机频率", 0)) <= 50:
            raise ProjectError(f"{device_id} 的最低风机频率须大于0且不超过50Hz")


def _validate_performance(device, root):
    performance = device.get("performance") or {}
    source = performance.get("source", "default")
    # 旧工程曾使用 library 标记；库性能表当时已复制到工程输入目录。
    if source == "library":
        performance["source"] = source = "import"
    if source not in ("default", "import"):
        raise ProjectError(f"{device['id']} 的性能来源无效：{source!r}")
    file_name = performance.get("file")
    if source == "default":
        return
    if not file_name:
        raise ProjectError(f"{device['id']} 已选择导入性能，但未指定性能表文件")
    if "/" in str(file_name) or "\\" in str(file_name):
        raise ProjectError(f"{device['id']} 的性能表文件名不得包含路径")
    if root is not None:
        target = Path(root) / "input" / "Equipment Specification Sheet" / file_name
        if not target.is_file():
            raise ProjectError(f"{device['id']} 的性能表不存在：{target}")


def tower_ids(value):
    return [value] if isinstance(value, str) and value else list(value or [])


def set_tower_ids(bindings, identifiers):
    bindings["ct"] = identifiers if len(identifiers) > 1 else next(iter(identifiers), None)


def _validate_bindings(device, devices):
    bindings = device.get("bindings") or {}
    for key in ("chwp", "cwp", "ct"):
        value = bindings.get(key)
        if key == "ct" and value is not None and not (
                isinstance(value, str) or isinstance(value, list) and
                all(isinstance(identifier, str) and identifier for identifier in value)):
            raise ProjectError(f"{device['id']} 的冷却塔编号格式无效")
        identifiers = tower_ids(value) if key == "ct" else [value] if value not in (None, "") else []
        expected = {"chwp": "chw_pump", "cwp": "cw_pump", "ct": "tower"}[key]
        for identifier in identifiers:
            target = next((d for d in devices if d["id"] == identifier), None)
            if target is None:
                raise ProjectError(f"{device['id']} 关联的设备不存在：{identifier}")
            if target["kind"] != expected:
                raise ProjectError(f"{device['id']} 关联的 {identifier} 类别不匹配")


def _validate_topology(project, system, strict=True):
    devices = project.get("devices") or []
    by_id = {device["id"]: device for device in devices}
    if not strict:
        return
    links = (("chwp", "chiller_chw_pump_link", "chw_pump"),
             ("cwp", "chiller_cw_pump_link", "cw_pump"))
    for key, link_key, kind in links:
        if system.get(link_key) != "一对一配套":
            continue
        used = set()
        for chiller in devices:
            if chiller["kind"] != "chiller" or chiller.get("standby"):
                continue
            identifier = (chiller.get("bindings") or {}).get(key)
            target = by_id.get(identifier)
            if target is None or target["kind"] != kind:
                raise ProjectError(f"{chiller['id']} 缺少一对一配套的 {KIND_LABELS[kind]}")
            if target.get("standby"):
                raise ProjectError(f"{chiller['id']} 配套的 {identifier} 为备用设备，不能作为物理绑定")
            if identifier in used:
                raise ProjectError(f"{KIND_LABELS[kind]} {identifier} 被重复绑定")
            used.add(identifier)
    active = [device for device in devices if not device.get("standby")]
    used = set()
    for chiller in (device for device in devices if device["kind"] == "chiller"):
        identifiers = tower_ids((chiller.get("bindings") or {}).get("ct"))
        if not chiller.get("standby") and not any(not by_id[i].get("standby") for i in identifiers):
            raise ProjectError(f"{chiller['id']} 至少需要一台可用冷却塔")
        for identifier in identifiers:
            if identifier in used:
                raise ProjectError(f"冷却塔 {identifier} 被重复绑定")
            used.add(identifier)
    for kind in ("chiller", "cw_pump", "tower"):
        if not any(device["kind"] == kind for device in active):
            raise ProjectError(f"至少需要一台运行中的{KIND_LABELS[kind]}")


def _validate_control(project):
    controls = project.get("control") or {}
    for mode in ("M1", "M2", "M3"):
        setting = controls.get(mode)
        if not isinstance(setting, dict):
            raise ProjectError(f"缺少 {mode} 控制策略")
        for key in REQUIRED_CONTROL_KEYS:
            if key not in setting:
                raise ProjectError(f"{mode} 控制策略缺少 {key}")
        flow_mode = setting.get("chw_flow_mode")
        # 旧工程兼容：历史名称仍可通过校验，加载时由 normalize 归一为现行名称。
        if flow_mode not in ("负荷-流量模型", "温差控制", "二八特征模型"):
            raise ProjectError(f"{mode} 的冷冻水流量控制方式无效")
        if flow_mode == "温差控制":
            _positive(setting, "chw_delta_c", f"{mode} 控制策略")
        elif setting.get("chw_delta_c") not in (None, ""):
            raise ProjectError(f"{mode} 采用负荷-流量模型时设定温差必须留空")
        rule = setting.get("chw_supply_rule")
        if rule not in ("固定出水温度", "负荷-温度规则", "内置温度规则"):
            raise ProjectError(f"{mode} 的冷冻水出水温度控制方式无效")
        if rule == "固定出水温度":
            _number(setting, "chw_supply_fixed_c", f"{mode} 控制策略")
        if setting.get("cw_inlet_rule") in (None, ""):
            raise ProjectError(f"{mode} 缺少冷却水进主机温度规则")


def _validate_load(project, root):
    load = project.get("load") or {}
    file_name = load.get("file")
    if not file_name:
        raise ProjectError("尚未设置末端冷负荷文件")
    if root is not None:
        target = Path(root) / "input" / "Cooling Load" / file_name
        if not target.is_file():
            raise ProjectError(f"冷负荷文件不存在：{target}")
