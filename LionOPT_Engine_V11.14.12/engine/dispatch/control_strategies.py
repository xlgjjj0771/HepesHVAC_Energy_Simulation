"""Interval strategies with shared physical models and real state transitions."""

from datetime import datetime, timedelta
from math import isfinite
from time import perf_counter
import re

import numpy as np
from scipy.optimize import brentq, minimize

from engine.dispatch import normalize_optimizer
from engine.dispatch.chiller_scheduling import interval_details, startup_full_power_kw, startup_multiplier, warning_record
from engine.dispatch.optimize_utils import (candidate_modes, condenser_pump_operation, condenser_tower_operation,
                            required_head, running_load_candidates, spaced, subsets, supply_temperature,
                            terminal_flow, uses_two_eight, tower_bypass_fields, low_load_duty_allowed,
                            large_chiller_duty_allowed, paired_tower_groups, tower_combinations)
from engine.io.config import tower_ids
from engine.dispatch.flow_allocation import (bounded_split, branch_fields, chilled_operation, cooling_machine,
                                              header_chillers, chiller_flow_bounds, note_failure, pump_checks_enabled,
                                              pump_flow_limits, tower_constraints_enabled)
from engine.models.power_models import WATER_FACTOR, chiller_cop, chiller_power, tower_capacity_kw, tower_min_approach_c
from engine.models.pump_lookup import feasible_flow_limits, flow_limits, solve_bank, solve_pump
from engine.io.report_format import format_number, report_json

MODES = {"M0": "人工开机", "M1": "变频自动", "M2": "基础群控", "M3": "组合优化", "M4": "全局寻优"}
M2_RESERVE = .10
OVERLOAD_SUPPLY_LIMIT_C = 13.
CW_INLET_RULE = "湿球温度+最小逼近度"
M0_CONTROL = {'chw_delta_c': None, 'cw_delta_c': 5., 'cw_inlet_rule': CW_INLET_RULE,
              'chw_supply_rule': '固定出水温度', 'chw_supply_fixed_c': 7.,
              'chw_flow_mode': '负荷-流量模型', 'chw_flow_delta_c': None}
KINDS = {"paired_pump": "冷冻水泵", "paired_cw_pump": "冷却水泵", "paired_tower": "冷却塔"}
# 不可运行方案的分级失效环节；仅在候选搜索落空时随告警输出。
FAILURE_LABELS = {
    "REQUIRED_DEVICE_UNAVAILABLE": "最短启停时间内必需的设备不可用",
    "EQUIPMENT_CATEGORY_EMPTY": "主机、冷冻水泵、冷却水泵或冷却塔类别无可用设备",
    "AUX_GROUP_MISSING": "无可用冷却水泵或冷却塔组合",
    "CW_MAX_FLOW_ZERO": "冷却水侧最大允许流量为 0",
    "CHW_SUPPLY_OUT_OF_PLANT_BOUNDS": "冷冻水供水温度超出系统上下限",
    "CHW_SUPPLY_OUTSIDE_CHILLER_BOUNDS": "冷冻水供水温度超出主机运行边界",
    "CW_INLET_OUT_OF_BOUNDS": "冷却水进主机温度超出允许区间",
    "CHILLER_COP_NOT_COMPUTABLE": "主机 COP 在该工况下不可计算",
    "CW_THERMAL_BOUNDS_UNMET": "冷却水侧热力约束不满足（支路温升或进主机温度越界）",
    "CW_FLOW_OUT_OF_BOUNDS": "冷却水总流量超出允许区间",
    "CW_BRANCH_FLOW_OUT_OF_BOUNDS": "冷却水支路流量超出允许区间",
    "CW_BRANCH_DELTA_OUT_OF_BOUNDS": "冷却水支路温升超出允许区间",
    "CW_THERMAL_NOT_CONVERGED": "冷却水支路温升迭代未收敛",
    "CW_HEAT_BALANCE_UNMET": "冷却水支路热平衡残差超限",
    "CHW_PUMP_INFEASIBLE": "冷冻水泵在需求流量与扬程下无可行运行点",
    "CW_PUMP_INFEASIBLE": "冷却水泵在需求流量与扬程下无可行运行点",
    "TOWER_APPROACH_INFEASIBLE": "冷却水进主机温度低于湿球温度加最小逼近度",
    "TOWER_OPERATION_INFEASIBLE": "冷却塔在需求布水量与排热下无可行运行点",
}


def cw_inlet_offset_c(rule):
    """Read a finite temperature offset without evaluating user expressions."""
    if not isinstance(rule, str):
        raise ValueError("冷却水目标温度表达式须为文字")
    text = re.sub(r"\s+", "", rule).translate(str.maketrans({"＋": "+", "－": "-", "−": "-"}))
    match = re.fullmatch(
        re.escape(CW_INLET_RULE) +
        r"(?:([+-](?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)(?:°?[Cc]|℃|摄氏度|度)?)?", text)
    if match is None:
        raise ValueError("冷却水目标温度格式应为湿球温度+最小逼近度+数值°C")
    offset = float(match.group(1) or 0)
    if not isfinite(offset):
        raise ValueError("冷却水目标温度偏移须为有限数")
    return offset


def mode_plant(plant, mode):
    # 按内置规则覆盖直接传入调度的旧版配置。
    if "by_row" in plant and plant["by_row"].get(31) != 0.0:
        plant = {**plant, "by_row": {**plant["by_row"], 31: 0.0}}
    setting = plant.get("strategy_flow_controls", {}).get(mode)
    if mode == 'M0':
        def fixed_devices(devices):
            return {key: {**d, **({'是否采用变频水泵': '否'} if d['kind'] in {'冷冻水泵','冷却水泵'}
                                 else {'风机是否变频': '否'} if d['kind']=='冷却塔' else {})}
                    for key,d in devices.items()}
        flow = {'mode':'负荷-流量模型', 'alpha':(setting or {}).get('alpha', 1.), 'delta_c':None}
        # 正常负荷用用户设定的冷冻水供水温度下限，不再固定 7 ℃。
        control = {**M0_CONTROL, 'chw_supply_fixed_c':
                   plant.get('by_row', {}).get(10, M0_CONTROL['chw_supply_fixed_c'])}
        return {**{k:v for k,v in plant.items() if k not in {'_bank_solver','_cooling_groups'}},
                **{k:fixed_devices(plant[k]) for k in ('equipment','all_equipment','header_equipment') if k in plant},
                'active_mode':mode, 'chw_flow_control':flow,
                'strategy_flow_controls':{**plant.get('strategy_flow_controls',{}), mode:flow},
                'strategy_controls':{**plant.get('strategy_controls',{}),mode:control}}
    return {**plant, "active_mode": mode, "chw_flow_control": setting or plant.get("chw_flow_control", {})}


def overload_setpoints(load, plant):
    """A simulation-only override above all active chillers' rated capacity."""
    chillers = [ch for ch in plant["equipment"].values() if ch["kind"] == "主机"]
    if any("额定制冷量" not in ch for ch in chillers):
        return None  # Lightweight state-transition fixtures have no performance model.
    capacity = sum(ch["额定制冷量"] for ch in chillers)
    if capacity <= 0 or load["load_kw"] <= capacity + 1e-7:
        return None
    factor = load["load_kw"] / capacity
    # No user-supplied condenser-side overload exponent exists. Search to the
    # strictest documented chiller outlet-temperature domain; the full plant
    # candidate checks still enforce flow, head, inlet temperature and tower heat.
    outlet_room = min((ch.get("model_runtime_bounds", {}).get("t2_c", [0., float('inf')])[1]
                       - plant["by_row"][12] for ch in chillers), default=float('inf'))
    cw_delta_max = outlet_room if isfinite(outlet_room) else plant["by_row"][17]
    result = {"available_capacity_kw": capacity, "capacity_shortfall_kw": load["load_kw"] - capacity,
            "overload_factor": factor, "overload_supply_c": plant["by_row"][10] * factor ** 1.5,
            "overload_delta_c": plant["by_row"][15] * factor ** 0.9,
            "overload_cw_delta_max_c": max(plant["by_row"][17], cw_delta_max)}
    return result


def overload_search_plant(plant, mode, setpoints):
    """Apply the requested temperature/delta rule without changing user inputs."""
    supply = setpoints["overload_supply_c"]
    if mode == 'M0':
        # M0 在超负荷区间沿用定频辅机与负荷-流量模型，仅按超负荷规则抬升供水温度。
        fixed = mode_plant(plant, mode)
        rows = {**fixed["by_row"], 6: setpoints["available_capacity_kw"],
                10: supply, 11: supply, 17: setpoints["overload_cw_delta_max_c"]}
        control = {**fixed["strategy_controls"]["M0"], "chw_supply_fixed_c": supply}
        return {**fixed, "by_row": rows, "overload_active": True,
                "strategy_controls": {**fixed["strategy_controls"], "M0": control},
                "equipment": {
                    key: ({**device, "最大负荷率": device["最大负荷率"] * setpoints["overload_factor"],
                           "model_runtime_bounds": {**device["model_runtime_bounds"],
                                                    "t1_c": [device["model_runtime_bounds"]["t1_c"][0],
                                                             max(device["model_runtime_bounds"]["t1_c"][1], supply)]}}
                          if device["kind"] == "主机" else device)
                    for key, device in fixed["equipment"].items()}}
    factor, supply, delta = (setpoints[key] for key in
                             ("overload_factor", "overload_supply_c", "overload_delta_c"))
    rows = {**plant["by_row"], 6: setpoints["available_capacity_kw"],
            10: supply, 11: supply, 14: delta, 15: delta,
            17: setpoints["overload_cw_delta_max_c"]}
    flow = {"mode": "温差控制", "alpha": None, "delta_c": delta}
    setting = {**plant.get("strategy_controls", {}).get(mode, {}),
               "chw_supply_rule": "固定出水温度", "chw_supply_fixed_c": supply,
               "chw_delta_c": delta}
    return {**plant, "by_row": rows, "equipment": {
                key: ({**device, "最大负荷率": device["最大负荷率"] * factor,
                       "model_runtime_bounds": {**device["model_runtime_bounds"],
                                                "t1_c": [device["model_runtime_bounds"]["t1_c"][0],
                                                         max(device["model_runtime_bounds"]["t1_c"][1], supply)]}}
                      if device["kind"] == "主机" else device)
                for key, device in plant["equipment"].items()},
            "chw_flow_control": flow, "overload_active": True,
            "strategy_flow_controls": {**plant["strategy_flow_controls"], mode: flow},
            "strategy_controls": {**plant["strategy_controls"], mode: setting}}


def input_issues(plant, mode):
    plant = mode_plant(plant, mode)
    issues = []
    chillers = [d for d in plant["equipment"].values() if d["kind"] == "主机"]
    if mode in {"M0", "M1", "M1A", "M2"}:
        issues += [f"{ch['id']}缺少同一额定工况的额定COP" for ch in chillers if not ch.get("rated_cop")]
    if mode not in {"M4", "M5"}:
        setting = plant.get("strategy_controls", {}).get(mode, {})
        for field, low, high in (("chw_delta_c", 14, 15), ("cw_delta_c", 16, 17)):
            if field == "chw_delta_c" and uses_two_eight(plant):
                continue
            value = setting.get(field)
            valid_lower = (value > 0 if mode in {"M0", "M1", "M1A"} and field == "cw_delta_c"
                           else value >= plant["by_row"][low]) if type(value) in (int, float) else False
            if type(value) not in (int, float) or not isfinite(value) or not valid_lower or value > plant["by_row"][high]:
                issues.append(f"{mode}控制策略的{field}缺失或超出温差边界")
        rule = setting.get("chw_supply_rule", "负荷-温度规则")
        if rule not in {"固定出水温度", "负荷-温度规则"}:
            issues.append(f"{mode}冷冻水出水温度控制方式无效")
        elif rule == "固定出水温度":
            value = setting.get("chw_supply_fixed_c")
            if type(value) not in (int, float) or not isfinite(value):
                issues.append(f"{mode}固定冷冻水出水温度必填且须为有限数")
            elif not plant["by_row"][10] <= value <= plant["by_row"][11]:
                issues.append(f"{mode}固定冷冻水出水温度超出设备安全边界")
        rule = setting.get("cw_inlet_rule")
        try:
            if type(rule) in (int, float):
                if not isfinite(rule):
                    raise ValueError("固定目标温度须为有限数")
            else:
                cw_inlet_offset_c(rule)
        except ValueError:
            issues.append(f"{mode}缺少有效冷却水进主机温度设定")
    if mode in {"M2", "M3"}:
        for key, kind in KINDS.items():
            used = set()
            for ch in chillers:
                value = ch.get("logical_bindings", {}).get(key)
                identifiers = tower_ids(value) if key == "paired_tower" else [value]
                available = [i for i in identifiers if plant["equipment"].get(i, {}).get("kind") == kind]
                if not available:
                    issues.append(f"{ch['id']}缺少有效{kind}逻辑编组ID")
                for identifier in available:
                    if identifier in used:
                        issues.append(f"{kind}逻辑编组ID重复：{identifier}")
                    used.add(identifier)
    return issues


def fixed_supply_temperature(load_kw, chillers, plant, setting, wet_bulb_c=None):
    rule = setting.get("chw_supply_rule", "负荷-温度规则")
    if rule not in {"固定出水温度", "负荷-温度规则"}:
        return None
    supply = (setting.get("chw_supply_fixed_c") if rule == "固定出水温度" else
              supply_temperature(load_kw, plant, wet_bulb_c))
    if type(supply) not in (int, float) or not isfinite(supply):
        return None
    if not plant["by_row"][10] <= supply <= plant["by_row"][11]:
        return note_failure(plant, "CHW_SUPPLY_OUT_OF_PLANT_BOUNDS")
    if any(not ch["model_runtime_bounds"]["t1_c"][0] <= supply <=
           ch["model_runtime_bounds"]["t1_c"][1] for ch in chillers):
        return note_failure(plant, "CHW_SUPPLY_OUTSIDE_CHILLER_BOUNDS")
    return supply


def bounded_loads(chillers, total):
    """Capacity-proportional water filling with both minimum and maximum bounds."""
    rated = np.array([ch["额定制冷量"] for ch in chillers], dtype=float)
    low = rated * np.array([ch["最小负荷率"] / 100 for ch in chillers])
    high = rated * np.array([ch["最大负荷率"] / 100 for ch in chillers])
    if total < sum(low) - 1e-7 or total > sum(high) + 1e-7:
        return None
    a, b = 0.0, float(max(high / rated))
    for _ in range(60):
        middle = (a + b) / 2
        if sum(np.clip(middle * rated, low, high)) < total:
            a = middle
        else:
            b = middle
    result = np.clip((a + b) / 2 * rated, low, high).tolist()
    return result


def initial_states(plant):
    # Known simulation initialization: all off and eligible, not a measured history.
    return {key: {"on": False, "on_hours": 0.0, "off_hours": float(plant["by_row"][31]) if item["kind"] == "主机" else 0.0}
            for key, item in plant["equipment"].items()}


def carry_forward_states(states, hours):
    """Assume the last feasible on/off state persists across an unsolved row."""
    return {key: ({"on": True, "on_hours": value["on_hours"] + hours, "off_hours": 0.}
                  if value["on"] else
                  {"on": False, "on_hours": 0., "off_hours": value["off_hours"] + hours})
            for key, value in states.items()}


def low_load_pump_only(load, plant):
    """Estimate the minimum-frequency duty of the smallest active chilled pump."""
    if not low_load_duty_allowed(load["load_kw"], plant):
        return None
    pumps = sorted((d for d in plant["equipment"].values() if d["kind"] == "冷冻水泵"),
                   key=lambda d: (d["额定流量"], d["id"]))
    if not pumps:
        return None
    pump = pumps[0]
    rows = plant["by_row"]
    speed = pump["最低运行频率"] / 50 if pump["是否采用变频水泵"] == "是" else 1.
    lower = flow_limits(pump)[0]
    upper = min(pump["额定流量"] * speed, pump["points"][-1][0] * speed)
    def operate(flow):
        head = required_head(flow, rows[18], rows[19],
                             1000 * rows[20] / (rows[33] * 9.80665))
        point = solve_pump(pump, flow, head)
        return point if point and abs(point["frequency_hz"] - 50 * speed) < 1e-7 else None
    if upper < lower or operate(lower) is None:
        return None
    if operate(upper) is None:
        for _ in range(35):
            midpoint = (lower + upper) / 2
            if operate(midpoint) is None:
                upper = midpoint
            else:
                lower = midpoint
    point = operate(lower if operate(upper) is None else upper)
    return (pump["id"], point) if point else None


def operation_hours(mode, interval_hours):
    chiller_hours = float(mode.get("duty", 0)) * interval_hours
    result = {key: chiller_hours for key in mode.get("chillers", [])}
    for field in ("chw_pumps", "cw_pumps"):
        result.update({key: chiller_hours for key in mode.get(field, {})})
    # Existing fan cycling model represented as a single early pulse per interval.
    result.update({key: chiller_hours * value.get("fan_duty", 1)
                   for key, value in mode.get("towers", {}).items()})
    return result


def start_delay(states, chiller_ids, minimum_off, active_ids, interval_hours):
    """Wait for the slowest starting chiller in a single-point interval mode."""
    active = set(active_ids)
    delay = max((max(0.0, minimum_off - states[key]["off_hours"])
                 for key in active if key in chiller_ids and not states[key]["on"]), default=0.0)
    if delay > 1e-8 and any(states[key]["on"] for key in active):
        return None
    return delay if delay < interval_hours - 1e-8 else None


def transition(states, mode, load, minimum_on, minimum_off, chiller_ids, plant=None):
    """Track all device events, enforcing minimum on/off times only for chillers."""
    hours = load["hours"]
    if plant is not None and mode.get("chillers") and mode["duty"] < 1 - 1e-8:
        selected = [plant["equipment"][identifier] for identifier in mode["chillers"]]
        if not (low_load_duty_allowed(load["load_kw"], plant) or
                (plant.get("active_mode") == "M3" or
                 "m4_m5_inherited_m3_large_chiller_duty" in mode.get("flags", [])) and
                large_chiller_duty_allowed(selected, load["load_kw"], plant)):
            return None
    active = operation_hours(mode, hours)
    next_states, events = {}, []
    start = datetime.fromisoformat(load["time"])
    delay = start_delay(states, chiller_ids, minimum_off, mode.get("chillers", []), hours)
    if delay is None or (mode.get("chillers") and mode["duty"] * hours + delay > hours + 1e-8):
        return None
    for identifier, state in states.items():
        run = active.get(identifier, 0.0)
        offset = delay if run > 1e-8 else 0.0
        if not -1e-8 <= run <= hours - offset + 1e-8:
            return None
        run = min(hours - offset, max(0.0, run))
        starts = run > 1e-8 and not state["on"]
        stops = offset + run < hours - 1e-8 and (state["on"] or run > 1e-8)
        if identifier in chiller_ids and starts and state["off_hours"] + offset < minimum_off - 1e-8:
            return None
        continuous = (state["on_hours"] if state["on"] else 0.0) + run
        if identifier in chiller_ids and stops and continuous < minimum_on - 1e-8:
            return None
        if starts:
            events.append({"id": identifier, "event": "start", "time": (start + timedelta(hours=offset)).isoformat()})
        if stops:
            events.append({"id": identifier, "event": "stop",
                           "time": (start + timedelta(hours=offset + run)).isoformat()})
        if offset + run >= hours - 1e-8 and run > 0:
            next_states[identifier] = {"on": True, "on_hours": continuous, "off_hours": 0.0}
        else:
            off = hours - offset - run + (state["off_hours"] if not state["on"] and run <= 1e-8 else 0)
            next_states[identifier] = {"on": False, "on_hours": 0.0, "off_hours": off}
    return next_states, events


def constrained_plant(plant, states, load):
    """Apply timing locks only to chillers; auxiliaries retain physical constraints."""
    result = {key: value for key, value in plant.items()
              if key not in {"_cooling_groups", "_bank_solver", "search_statistics", "hybrid_statistics"}}
    minimum_on, minimum_off = plant["by_row"][30], plant["by_row"][31]
    chiller_ids = {key for key, item in plant["equipment"].items() if item["kind"] == "主机"}
    required = {key for key in chiller_ids if states[key]["on"] and states[key]["on_hours"] < minimum_on - 1e-8}
    result["equipment"] = {key: item for key, item in plant["equipment"].items()
                           if key not in chiller_ids or states[key]["on"] or
                           states[key]["off_hours"] + load["hours"] >= minimum_off + minimum_on - 1e-8}
    for key, ch in list(result["equipment"].items()):
        if ch["kind"] == "主机" and any(plant["topology"][binding] == "一对一配套" and
                not any(i in result["equipment"] for i in (
                    tower_ids(ch[binding]) if binding == "paired_tower" else [ch[binding]]))
                for binding in KINDS):
            del result["equipment"][key]
    result["required_devices"] = required
    result["header_equipment"] = plant["equipment"]
    return result


def auxiliary_groups(plant, chillers, kind, mode, states):
    key = next(key for key, value in KINDS.items() if value == kind)
    if (plant.get("overload_active") and kind in {"冷却水泵", "冷却塔"}
            and plant["topology"][key] == "公共母管自由组合"):
        # Extra header auxiliaries can be called when the original logical pair
        # cannot carry the overload. Keep their own flow/head/thermal limits.
        group = sorted((d for d in plant["equipment"].values() if d["kind"] == kind),
                       key=lambda d: d["id"])
        return [group] if group else []
    devices = plant["equipment"]
    required = {i for i in plant.get("required_devices", set()) if devices.get(i, {}).get("kind") == kind}
    logical = mode in {"M2", "M3"}
    dedicated = plant["topology"][key] == "一对一配套"
    if key == "paired_tower" and (logical or dedicated):
        participants = chillers if logical else header_chillers(chillers, plant, "paired_cw_pump")
        groups = [[tower for group in choice for tower in group]
                  for choice in tower_combinations(participants, devices, logical=logical)]
        return sorted((group for group in groups if required <= {d["id"] for d in group}),
                      key=lambda group: (-len(group), tuple(d["id"] for d in group)))
    if logical:
        ids = {ch["logical_bindings"][key] for ch in chillers}
    elif dedicated:
        ids = {ch[key] for ch in chillers}
    else:
        ids = None
    if ids is not None:
        return [[devices[i] for i in sorted(ids)]] if ids <= devices.keys() and required <= ids else []
    if mode in {"M0", "M1", "M1A"}:
        group = sorted((device for device in devices.values() if device["kind"] == kind),
                       key=lambda device: device["id"])
        return [group] if group and required <= {device["id"] for device in group} else []
    groups = [g for g in subsets([d for d in devices.values() if d["kind"] == kind])
              if required <= {d["id"] for d in g}]
    current = {key for key, state in states.items() if state["on"] and devices.get(key, {}).get("kind") == kind}
    return sorted(groups, key=lambda g: (len({d["id"] for d in g} ^ current), len(g),
                                          tuple(d["id"] for d in g)))


def _fixed_thermal_state(inlet, supply, chillers, loads, plant, setting, mode):
    cache = plant.get("_fixed_thermal_cache")
    if cache is None:
        return _fixed_thermal_state_uncached(inlet, supply, chillers, loads, plant, setting, mode)
    key = (inlet, supply, tuple(ch["id"] for ch in chillers), tuple(loads), setting["cw_delta_c"], mode)
    if key not in cache:
        cache[key] = _fixed_thermal_state_uncached(inlet, supply, chillers, loads, plant, setting, mode)
    return cache[key]


def _fixed_thermal_state_uncached(inlet, supply, chillers, loads, plant, setting, mode):
    rows = plant["by_row"]
    if not rows[12] <= inlet <= rows[13]:
        return note_failure(plant, "CW_INLET_OUT_OF_BOUNDS")
    hot = inlet + setting["cw_delta_c"]
    if mode in {"M2", "M3"} or plant["topology"]["paired_cw_pump"] == "公共母管自由组合":
        return cooling_machine(chillers, loads, supply, hot, None, plant,
                               inlet=inlet, target_delta=setting["cw_delta_c"])
    cops = [chiller_cop(ch, q / ch["额定制冷量"], supply, inlet, hot)
            for ch, q in zip(chillers, loads)]
    if any(v is None for v in cops):
        return note_failure(plant, "CHILLER_COP_NOT_COMPUTABLE")
    power = sum(q / v[0] for q, v in zip(loads, cops))
    rejection = sum(loads) + power
    flow = rejection / (WATER_FACTOR * setting["cw_delta_c"])
    weights = ([ch["额定制冷量"] for ch in chillers]
               if mode in {"M0", "M1", "M1A"} and plant["topology"]["paired_cw_pump"] == "公共母管自由组合" else None)
    machine = chiller_power(chillers, loads, supply, hot, flow, (rows[12], rows[13]), weights)
    return machine if machine is not None else note_failure(plant, "CW_THERMAL_BOUNDS_UNMET")


def _tower_maximum_margin(group, chillers, loads, machine, hot, wet, plant, mode):
    """Worst tower heat surplus at its maximum permitted fan speed (kW)."""
    if not tower_constraints_enabled(plant):
        return float("inf")
    if plant["topology"]["paired_tower"] == "公共母管自由组合":
        key = "rated_rejection_kw"
        rated = sum(t[key] for t in group)
        total_flow = machine.get("cw_total_flow_m3h", sum(machine["cw_flows_m3h"]))
        parts = [(t, total_flow * t[key] / rated,
                  machine["rejection_kw"] * t[key] / rated, hot) for t in group]
    else:
        parts = []
        hots = machine.get("cw_outlets_c", [hot] * len(chillers))
        for towers, q, cop, flow, unit_hot in zip(paired_tower_groups(group, chillers), loads,
                                                 machine["cop"], machine["cw_flows_m3h"], hots):
            rated = sum(t["rated_rejection_kw"] for t in towers)
            for tower in towers:
                share = tower["rated_rejection_kw"] / rated
                parts.append((tower, flow * share, q * (1 + 1 / cop) * share, unit_hot))
    if plant["by_row"].get(26) == "是":
        parts = [(t, min(flow, t["rated_water_m3h"] * t["最高布水量比例"] / 100), heat, unit_hot)
                 for t, flow, heat, unit_hot in parts]
    return min(tower_capacity_kw(t, flow, 1., unit_hot, wet, plant["by_row"][33], plant["by_row"][34]) - heat
               for t, flow, heat, unit_hot in parts)


def fixed_mode(load, chillers, loads, plant, mode, states):
    """Use the shared delta-T setpoint, or legacy soft targets without the new column."""
    plant = mode_plant(plant, mode)
    # The target check and its feasibility fallback request identical states.
    # Discard this cache when this fixed-mode candidate returns.
    plant["_fixed_thermal_cache"] = {}
    original, rows = plant["strategy_controls"][mode], plant["by_row"]
    shared_delta = plant.get("chw_flow_control", {}).get("delta_c")
    if mode in {"M0", "M1", "M1A"}:
        pump_groups = auxiliary_groups(plant, chillers, "冷却水泵", mode, states)
        tower_groups = auxiliary_groups(plant, chillers, "冷却塔", mode, states)
        if not pump_groups or not tower_groups:
            return note_failure(plant, "AUX_GROUP_MISSING")
        max_flow = min(sum(chiller_flow_bounds(ch, plant, "cw")[1] for ch in header_chillers(chillers, plant, "paired_cw_pump")),
                       sum(pump_flow_limits(p, plant)[1] for p in pump_groups[0]),
                       float("inf") if rows.get(26) == "是" or not tower_constraints_enabled(plant) else
                       sum(t["rated_water_m3h"] * t["最高布水量比例"] / 100 for t in tower_groups[0]))
        if max_flow <= 0:
            return note_failure(plant, "CW_MAX_FLOW_ZERO")
        # There is no M1 condenser delta-T floor. The lower search endpoint
        # follows from cooling load and the equipment's maximum water flow.
        minimum_delta = sum(loads) / (WATER_FACTOR * max_flow)
    axes = [[None] if field == "chw_delta_c" and uses_two_eight(plant) else
            [shared_delta] if field == "chw_delta_c" and shared_delta is not None else
            sorted(set([original[field], *spaced(minimum_delta if mode in {"M0", "M1", "M1A"} and field == "cw_delta_c" else rows[lo],
                                                  rows[hi], 33 if mode in {"M0", "M1", "M1A"} and field == "cw_delta_c" else
                                                  201 if plant.get("overload_active") and field == "cw_delta_c" else 9)]),
                   key=lambda value: abs(value - original[field]))
            for field, lo, hi in (("chw_delta_c", 14, 15), ("cw_delta_c", 16, 17))]
    pairs = sorted(((a, b) for a in axes[0] for b in axes[1]),
                   key=lambda pair: ((0 if uses_two_eight(plant) else abs(pair[0] - original["chw_delta_c"])) +
                                     abs(pair[1] - original["cw_delta_c"]),
                                     0 if uses_two_eight(plant) else abs(pair[0] - original["chw_delta_c"])))
    for chw_delta, cw_delta in pairs:
        setting = {**original, "chw_delta_c": chw_delta, "cw_delta_c": cw_delta}
        trial = {**plant, "strategy_controls": {**plant["strategy_controls"], mode: setting}}
        candidate = _fixed_mode_with_settings(load, chillers, loads, trial, mode, states)
        if candidate is not None:
            for side, actual in (("chw", candidate["chw_terminal_return_c"] - candidate["chw_supply_c"]),
                                 ("cw", candidate["cw_return_c"] - candidate["cw_supply_c"])):
                target = None if side == "chw" and uses_two_eight(plant) else original[f"{side}_delta_c"]
                candidate.update({f"{side}_delta_target_c": target, f"{side}_delta_actual_c": actual,
                                  f"{side}_delta_deviation_c": actual - target if target is not None else None})
                if target is not None and abs(actual - target) > 1e-6:
                    candidate["flags"].append(f"{side}_delta_target_unmet")
            candidate["chiller_chw_inlet_c"] = candidate["chw_return_c"]
            return candidate
    return None


def _fixed_mode_with_settings(load, chillers, loads, plant, mode, states):
    """Prefer the temperature target, then solve a tower-limited thermal balance."""
    setting, rows = plant["strategy_controls"][mode], plant["by_row"]
    target = setting["cw_inlet_rule"]
    if isinstance(target, str):
        target = (load["wet_bulb_c"] + tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"])
                  + cw_inlet_offset_c(target))
    setpoint = max(rows[12], min(rows[13], target))
    candidate = _fixed_mode_at_inlet(load, chillers, loads, plant, mode, states, setpoint)
    status = "target_met"
    if candidate is None:
        supply = fixed_supply_temperature(load["load_kw"], chillers, plant, setting,
                                           load["wet_bulb_c"])
        if supply is None:
            return None
        initial = _fixed_thermal_state(setpoint, supply, chillers, loads, plant, setting, mode)
        if initial is None:
            return None
        for group in auxiliary_groups(plant, chillers, "冷却塔", mode, states):
            def margin(inlet):
                machine = _fixed_thermal_state(inlet, supply, chillers, loads, plant, setting, mode)
                return (_tower_maximum_margin(group, chillers, loads, machine, inlet + setting["cw_delta_c"],
                                              load["wet_bulb_c"], plant, mode) if machine else float("nan"))
            previous, residual = setpoint, margin(setpoint)
            if residual >= -1e-5:
                continue  # Failure is not due to insufficient tower capacity.
            upper = (min(rows[13], *(ch.get("model_runtime_bounds", {}).get("t2_c", [0., float("inf")])[1]
                                      - setting["cw_delta_c"] for ch in chillers)) - 1e-6
                     if mode == "M3" else rows[13])
            for inlet in spaced(setpoint, upper, 17)[1:]:
                current = margin(inlet)
                if isfinite(residual) and isfinite(current) and residual < 0 <= current:
                    try:
                        actual = brentq(margin, previous, inlet, xtol=1e-7)
                    except ValueError:
                        break  # No continuous physical/model domain across this bracket.
                    actual = min(rows[13], actual + 1e-7)
                    candidate = _fixed_mode_at_inlet(load, chillers, loads, plant, mode, states, actual, group)
                    break
                previous, residual = inlet, current
            if candidate:
                status = "tower_capacity_limited"
                break
    if candidate:
        if status == "target_met" and abs(candidate["cw_supply_c"] - target) > 1e-6:
            status = "user_temperature_boundary"
        candidate.update(cw_inlet_target_c=target, cw_inlet_deviation_c=candidate["cw_supply_c"] - target,
                         cw_inlet_control_status=status)
        if status != "target_met":
            candidate["flags"].append("cw_inlet_target_unmet")
    return candidate


def _fixed_mode_at_inlet(load, chillers, loads, plant, mode, states, inlet, tower_group=None):
    """Check the whole plant at one shared tower-outlet/chiller-inlet temperature."""
    rows, setting = plant["by_row"], plant["strategy_controls"][mode]
    supply = fixed_supply_temperature(load["load_kw"], chillers, plant, setting,
                                       load["wet_bulb_c"])
    if supply is None:
        return None
    hot = inlet + setting["cw_delta_c"]
    machine = _fixed_thermal_state(inlet, supply, chillers, loads, plant, setting, mode)
    if machine is None:
        return None
    hot = machine.get("cw_hot_c", hot)
    power, rejection = machine["power_kw"], machine["rejection_kw"]
    flow = machine.get("cw_total_flow_m3h", sum(machine["cw_flows_m3h"]))
    minimum_approach = tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"])
    branch = terminal_flow(sum(loads), plant) if uses_two_eight(plant) else sum(loads) / (WATER_FACTOR * setting["chw_delta_c"])
    weights = ([ch["额定制冷量"] for ch in chillers]
               if plant["topology"]["paired_pump"] == "公共母管自由组合" else loads)
    participants = header_chillers(chillers, plant, "paired_pump")
    total_weight = (sum(ch["额定制冷量"] for ch in participants)
                    if plant["topology"]["paired_pump"] == "公共母管自由组合" else sum(weights))
    branches = [branch * weight / total_weight for weight in weights]
    chilled = None
    pump_checks = pump_checks_enabled(plant)
    for pumps in auxiliary_groups(plant, chillers, "冷冻水泵", mode, states):
        upper = min(float("inf") if rows[24] == "是" else branch,
                    sum(pump_flow_limits(p, plant)[1] for p in pumps),
                    sum(chiller_flow_bounds(ch, plant, "chw")[1] for ch in participants))
        lower = max(branch, sum(chiller_flow_bounds(ch, plant, "chw")[0] for ch in chillers))
        if mode in {"M0", "M1", "M1A"} or plant["topology"]["paired_pump"] == "公共母管自由组合":
            upper = min(upper, *(chiller_flow_bounds(ch, plant, "chw")[1] * branch / q for ch,q in zip(chillers,branches)))
            lower = max(lower, *(chiller_flow_bounds(ch, plant, "chw")[0] * branch / q for ch,q in zip(chillers,branches)))
            upper = min(upper, *(chiller_flow_bounds(ch, plant, "chw")[1] * total_weight / ch["额定制冷量"]
                                 for ch in participants)) if plant["topology"]["paired_pump"] == "公共母管自由组合" else upper
        for pumped in spaced(lower, upper, 12):
            head = required_head(pumped, rows[18], rows[19],
                                 1000 * rows[20] / (rows[33] * 9.80665))
            if mode in {"M2", "M3"} or plant["topology"]["paired_pump"] == "公共母管自由组合":
                operation = chilled_operation(chillers, loads, branch, pumped, pumps, plant)
            elif plant["topology"]["paired_pump"] == "一对一配套":
                points = [solve_pump(plant["equipment"][ch["paired_pump"]], pumped * q / branch, head, pump_checks)
                          for ch, q in zip(chillers, branches)]
                operation = None if any(p is None for p in points) else {
                    "power_kw": sum(p["power_kw"] for p in points),
                    "devices": {ch["paired_pump"]: p for ch, p in zip(chillers, points)}}
            else:
                operation = solve_bank(pumps, pumped, head, check_flow=pump_checks)
            if operation is not None:
                chilled = operation, pumped
                break
        if chilled:
            break
    if chilled is None:
        return note_failure(plant, "CHW_PUMP_INFEASIBLE")
    head = required_head(flow, rows[21], rows[22], rows[23])
    cooling = next((op for group in auxiliary_groups(plant, chillers, "冷却水泵", mode, states)
                    if (op := condenser_pump_operation(group, chillers, machine["cw_flows_m3h"], flow, head, plant)) is not None), None)
    if cooling is None:
        return note_failure(plant, "CW_PUMP_INFEASIBLE")
    if inlet - load["wet_bulb_c"] < minimum_approach - 1e-7:
        return note_failure(plant, "TOWER_APPROACH_INFEASIBLE")
    tower_groups = [tower_group] if tower_group is not None else auxiliary_groups(plant, chillers, "冷却塔", mode, states)
    tower = next((op for group in tower_groups
                  if (op := condenser_tower_operation(group, chillers, machine["cw_flows_m3h"], loads,
                       machine["cop"], flow, rejection, hot, load["wet_bulb_c"], plant,
                       allocation_key="rated_rejection_kw",
                       unit_hots=machine.get("cw_outlets_c"),
                       header_flows=machine.get("chiller_header_flows"))) is not None), None)
    if tower is None:
        return note_failure(plant, "TOWER_OPERATION_INFEASIBLE")
    powers = {"chiller": power, "chw_pump": chilled[0]["power_kw"],
              "cw_pump": cooling["power_kw"], "tower_fan": tower["power_kw"]}
    return {**branch_fields(chilled[0], machine), "chillers": [ch["id"] for ch in chillers], "chiller_loads_kw": loads,
            "instantaneous_cooling_kw": sum(loads), "chiller_cop": machine["cop"],
            "chiller_cw_flows_m3h": machine["cw_flows_m3h"], "duty": load["load_kw"] / sum(loads),
            "on_hours": load["hours"] * load["load_kw"] / sum(loads), "chw_supply_c": supply,
            "chw_return_c": supply + sum(loads) / (WATER_FACTOR * chilled[1]),
            "chw_terminal_return_c": supply + sum(loads) / (WATER_FACTOR * branch), "cw_supply_c": inlet,
            "cw_return_c": hot, "chw_branch_flow_m3h": branch,
            "chw_pump_flow_m3h": chilled[1], "chw_bypass_m3h": chilled[1] - branch,
            "cw_flow_m3h": flow, **tower_bypass_fields(tower), "chw_pumps": chilled[0]["devices"],
            "cw_pumps": cooling["devices"], "towers": tower["devices"], "power_kw": powers,
            "running_energy_kwh": sum(powers.values()) * load["hours"] * load["load_kw"] / sum(loads),
            "flags": tower["flags"] + (["chiller_predictor_estimate"] if machine["model_estimate"] else []) +
                     (["low_load_duty"] if sum(loads) > load["load_kw"] + 1e-7 else []),
            "extrapolated": machine["extrapolated"]}


def _m3_chilled_possible(chillers, pumps, branch, plant):
    """Necessary cold-side flow and head bounds before optimizing the load split."""
    rows = plant["by_row"]
    pump_checks = pump_checks_enabled(plant)
    low = max(branch, sum(chiller_flow_bounds(ch, plant, "chw")[0] for ch in chillers))
    high = min(float("inf") if rows[24] == "是" else branch,
               sum(pump_flow_limits(p, plant)[1] for p in pumps),
               sum(chiller_flow_bounds(ch, plant, "chw")[1] for ch in chillers))
    if low > high + 1e-7:
        return False
    if plant["topology"]["paired_pump"] != "一对一配套":
        return True
    # System head rises with flow, so the envelope at minimum flow covers
    # any possible branch operating point at the higher trial flows.
    head = required_head(low, rows[18], rows[19], 1000 * rows[20] / (rows[33] * 9.80665))
    limits = [feasible_flow_limits(plant["equipment"][ch["paired_pump"]], head, pump_checks)
              for ch in chillers]
    if any(bound is None for bound in limits):
        return False
    lower = [max(chiller_flow_bounds(ch, plant, "chw")[0], bound[0]) for ch, bound in zip(chillers, limits)]
    upper = [min(chiller_flow_bounds(ch, plant, "chw")[1], bound[1]) for ch, bound in zip(chillers, limits)]
    return (all(lo <= hi + 1e-7 for lo, hi in zip(lower, upper)) and
            sum(lower) <= high + 1e-7 and sum(upper) >= low - 1e-7)


def optimized_chiller_mode(load, chillers, plant, states, running_load_kw=None, warm_start=None):
    """Screen COP at the target inlet; refit only when tower capacity requires warming."""
    total = load["load_kw"] if running_load_kw is None else running_load_kw
    initial = bounded_loads(chillers, total)
    if initial is None:
        return None
    lows = [ch["额定制冷量"] * ch["最小负荷率"] / 100 for ch in chillers]
    highs = [ch["额定制冷量"] * ch["最大负荷率"] / 100 for ch in chillers]
    starts = [initial]
    for order in (range(len(chillers)), reversed(range(len(chillers)))):
        point = lows.copy()
        left = total - sum(point)
        for i in order:
            increment = min(left, highs[i] - lows[i])
            point[i] += increment
            left -= increment
        starts.append(point)
    setting = plant["strategy_controls"]["M3"]
    supply = fixed_supply_temperature(load["load_kw"], chillers, plant, setting,
                                       load["wet_bulb_c"])
    if supply is None:
        return None
    target = setting["cw_inlet_rule"]
    if isinstance(target, str):
        target = (load["wet_bulb_c"] + tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"])
                  + cw_inlet_offset_c(target))
    inlet = max(plant["by_row"][12], min(plant["by_row"][13], target))
    deltas = sorted(set([setting["cw_delta_c"], *spaced(plant["by_row"][16], plant["by_row"][17], 9)]),
                    key=lambda delta: abs(delta - setting["cw_delta_c"]))[:2]
    cache = {}
    trials = []
    def evaluate(x):
        values = [float(v) for v in x] + [total - sum(x)]
        if any(q < lo - 1e-7 or q > hi + 1e-7 for q, lo, hi in zip(values, lows, highs)):
            return 1e12
        key = tuple(values)
        if key not in cache:
            cache[key] = next(((delta, machine) for delta in deltas
                               if (machine := _fixed_thermal_state(inlet, supply, chillers, values, plant,
                                                                   {**setting, "cw_delta_c": delta}, "M3")) is not None), None)
        return cache[key][1]["power_kw"] if cache[key] else 1e12
    def solve(start):
        evaluate(start[:-1])
        trials.append([*start[:-1], total - sum(start[:-1])])
        if len(chillers) > 1:
            result = minimize(evaluate, start[:-1], method="SLSQP", bounds=list(zip(lows[:-1], highs[:-1])),
                              constraints=[{"type": "ineq", "fun": lambda x: total - sum(x) - lows[-1]},
                                           {"type": "ineq", "fun": lambda x: highs[-1] - total + sum(x)}],
                              options={"maxiter": 60, "ftol": 1e-7})
            evaluate(result.x)
            trials.append([float(v) for v in result.x] + [total - sum(result.x)])
    checked = set()
    def finish(candidate):
        for side, actual in (("chw", candidate["chw_terminal_return_c"] - candidate["chw_supply_c"]),
                             ("cw", candidate["cw_return_c"] - candidate["cw_supply_c"])):
            requested = None if side == "chw" and uses_two_eight(plant) else setting[f"{side}_delta_c"]
            candidate.update({f"{side}_delta_target_c": requested, f"{side}_delta_actual_c": actual,
                              f"{side}_delta_deviation_c": actual - requested if requested is not None else None})
            if requested is not None and abs(actual - requested) > 1e-6:
                candidate["flags"].append(f"{side}_delta_target_unmet")
        candidate["chiller_chw_inlet_c"] = candidate["chw_return_c"]
        if "cw_inlet_control_status" not in candidate:
            candidate.update(cw_inlet_target_c=target, cw_inlet_deviation_c=inlet-target,
                             cw_inlet_control_status="target_met" if abs(inlet-target) <= 1e-6 else "user_temperature_boundary")
            if abs(inlet-target) > 1e-6:
                candidate["flags"].append("cw_inlet_target_unmet")
        return candidate
    def validate_trials():
        best = None
        ranked = sorted((tuple(values) for values in trials if cache.get(tuple(values))),
                        key=lambda key: (cache[key][1]["power_kw"], key))
        for key in ranked:
            if key in checked:
                continue
            checked.add(key)
            delta, machine = cache[key]
            values = list(key)
            trial = {**plant, "strategy_controls": {**plant["strategy_controls"], "M3": {**setting, "cw_delta_c": delta}},
                     "_fixed_thermal_cache": {(inlet, supply, tuple(ch["id"] for ch in chillers), key, delta, "M3"): machine}}
            candidate = _fixed_mode_at_inlet(load, chillers, values, trial, "M3", states, inlet)
            if candidate is None:
                candidate = _fixed_mode_with_settings(load, chillers, values, trial, "M3", states)
            if candidate and transition(states, candidate, load, plant["by_row"][30], plant["by_row"][31],
                                        {i for i, d in plant["equipment"].items() if d["kind"] == "主机"}, plant):
                if best is None or candidate["power_kw"]["chiller"] < best["power_kw"]["chiller"]:
                    best = candidate
        return best

    best = None
    if warm_start and len(chillers) > 1:
        projected = bounded_split(total, warm_start, zip(lows, highs))
        if projected is not None:
            solve(projected)
            best = validate_trials()
    if best is None:
        for start in starts:
            solve(start)
        best = validate_trials()
    if warm_start is not None:
        # A thermal result can seed the next load even when its pumps or tower failed.
        points = [tuple(values) for values in trials if cache.get(tuple(values))]
        if points:
            warm_start[:] = min(points, key=lambda key: (cache[key][1]["power_kw"], key))
    return finish(best) if best else None


def strategy_candidates(load, plant, states, mode, optimizer, previous=None):
    if load["load_kw"] <= 0:
        return [{"chillers": [], "duty": 0.0, "power_kw": {k: 0.0 for k in
                 ("chiller", "chw_pump", "cw_pump", "tower_fan")}, "running_energy_kwh": 0.0,
                 "chw_branch_flow_m3h": 0.0, "chw_pump_flow_m3h": 0.0, "chw_bypass_m3h": 0.0,
                 "flags": [], "chw_pumps": {}, "cw_pumps": {}, "towers": {}}]
    setpoints = overload_setpoints(load, plant)
    if setpoints and setpoints["overload_supply_c"] > OVERLOAD_SUPPLY_LIMIT_C + 1e-7:
        return []
    search = constrained_plant(plant, states, load)
    if setpoints:
        search = overload_search_plant(search, mode, setpoints)
    if not search["required_devices"] <= search["equipment"].keys():
        note_failure(search, "REQUIRED_DEVICE_UNAVAILABLE")
        return []
    # A positive load needs every plant stage. Do not launch a costly grid
    # fallback when there are no available devices for an equipment category.
    if any(not any(d["kind"] == kind for d in search["equipment"].values())
           for kind in ("主机", "冷冻水泵", "冷却水泵", "冷却塔")):
        note_failure(search, "EQUIPMENT_CATEGORY_EMPTY")
        return []
    if mode in {"M4", "M5"}:
        def inherited_m3_duty_candidates():
            """Expose M3's large-chiller duty fallback to M4/M5 selection."""
            if load["load_kw"] <= 0:
                return []
            try:
                candidates = strategy_candidates(load, plant, states, "M3", "grid", previous)
            except (KeyError, TypeError, ValueError):
                # M3 may be unavailable on a legacy/incomplete flow-control row;
                # this optional inherited branch must not invalidate M4/M5.
                return []
            inherited = []
            for candidate in candidates:
                if (candidate.get("duty", 1.) < 1. - 1e-8 and
                        candidate.get("instantaneous_cooling_kw", 0.) > load["load_kw"] + 1e-7):
                    inherited.append({**candidate, "flags": [
                        *candidate.get("flags", []), "m4_m5_inherited_m3_large_chiller_duty"]})
            return inherited

        search["optimizer_method"] = optimizer
        search["_start_states"] = states
        if optimizer == "lionOPT":
            from engine.dispatch.lionopt_optimizer import lionopt_modes
            result = lionopt_modes(load, search, states, previous)
            if result:
                return [*result, *inherited_m3_duty_candidates()]
            search["optimizer_method"] = "grid"
            result = [{**point, "flags": [*point.get("flags", []), "lionOPT_grid_fallback"]}
                      for point in candidate_modes(load, search).values()]
            return [*result, *inherited_m3_duty_candidates()]
        if mode == "M4" and optimizer == "milp_pso":
            search["_m4_warm_start"] = previous
        result = [candidate for candidate in candidate_modes(load, search).values()
                  if transition(states, candidate, load, plant["by_row"][30], plant["by_row"][31],
                                {i for i, d in plant["equipment"].items() if d["kind"] == "主机"}, plant)]
        recoverable_lock = any(not state["on"] and state["off_hours"] < plant["by_row"][31] - 1e-8
                               for key, state in states.items() if plant["equipment"][key]["kind"] == "主机")
        if optimizer == "milp_pso" and (not result or recoverable_lock):
            search["optimizer_method"] = "grid"
            result.extend(candidate_modes(load, search).values())
        current = sorted(key for key, state in states.items() if state["on"] and
                         plant["equipment"][key]["kind"] == "主机")
        if optimizer == "milp_pso" and current and set(current) <= search["equipment"].keys():
            from engine.dispatch.hybrid_optimizer import hybrid_group_mode
            continuity = hybrid_group_mode(load, search, current)
            if continuity is not None:
                result.append(continuity)
        return [*result, *inherited_m3_duty_candidates()]
    chillers = [d for d in search["equipment"].values() if d["kind"] == "主机"]
    required = {i for i in search["required_devices"] if search["equipment"][i]["kind"] == "主机"}
    result = []
    groups = list(subsets(chillers))
    if mode == "M3":
        setting = search["strategy_controls"]["M3"]
        target = setting["cw_inlet_rule"]
        if isinstance(target, str):
            target = (load["wet_bulb_c"] + tower_min_approach_c(load["wet_bulb_c"], search["tower_capacity_ratio"])
                      + cw_inlet_offset_c(target))
        inlet = max(search["by_row"][12], min(search["by_row"][13], target))
        def apparent_power_per_kw(group):
            first = next(running_load_candidates(group, load["load_kw"], search), None)
            loads = bounded_loads(group, first) if first is not None else None
            supply = fixed_supply_temperature(load["load_kw"], group, search, setting,
                                               load["wet_bulb_c"])
            if loads is None or supply is None:
                return float("inf")
            cops = [chiller_cop(ch, q/ch["额定制冷量"], supply, inlet, inlet+setting["cw_delta_c"])
                    for ch, q in zip(group, loads)]
            return (sum(q/cop[0] for q, cop in zip(loads, cops))/sum(loads)
                    if all(cop is not None for cop in cops) else float("inf"))
        groups.sort(key=apparent_power_per_kw)
    for group in groups:
        if not required <= {d["id"] for d in group}:
            continue
        delay = start_delay(states, {ch["id"] for ch in chillers}, plant["by_row"][31],
                            [ch["id"] for ch in group], load["hours"])
        if delay is None:
            continue
        minimum_running = load["load_kw"] * load["hours"] / (load["hours"] - delay)
        warm_start = []
        if mode == "M3":
            pump_groups = auxiliary_groups(search, group, "冷冻水泵", mode, states)
            if (not pump_groups or not auxiliary_groups(search, group, "冷却水泵", mode, states)
                    or not auxiliary_groups(search, group, "冷却塔", mode, states)):
                continue
            load_flow = uses_two_eight(search)
            first_run = next(running_load_candidates(group, load["load_kw"], search), None)
            if load_flow and first_run is not None and not _m3_chilled_possible(
                    group, pump_groups[0], terminal_flow(first_run, search), search):
                continue
        for running_load in running_load_candidates(group, load["load_kw"], search, minimum_running):
            if load["load_kw"] * load["hours"] < running_load * plant["by_row"][30] - 1e-7:
                break
            if mode == "M3":
                if not load_flow:
                    branch = running_load / (WATER_FACTOR * setting["chw_delta_c"])
                    if not _m3_chilled_possible(group, pump_groups[0], branch, search):
                        continue
                candidate = optimized_chiller_mode(load, group, search, states, running_load, warm_start)
            else:
                loads = bounded_loads(group, running_load)
                candidate = fixed_mode(load, group, loads, search, mode, states) if loads else None
            if candidate and transition(states, candidate, load, plant["by_row"][30], plant["by_row"][31],
                                        {i for i, d in plant["equipment"].items() if d["kind"] == "主机"}, plant):
                result.append(candidate)
                break
        if mode == "M3" and result:
            break
    if mode == "M3" and not result:
        # Retry other condenser deltas only after the fast search found no
        # feasible group. This also retains the original first-feasible order.
        for allow_large_duty in (False, True):
            for group in groups:
                if (not required <= {d["id"] for d in group} or
                        allow_large_duty and not large_chiller_duty_allowed(group, load["load_kw"], search)):
                    continue
                delay = start_delay(states, {ch["id"] for ch in chillers}, plant["by_row"][31],
                                    [ch["id"] for ch in group], load["hours"])
                if delay is None:
                    continue
                pump_groups = auxiliary_groups(search, group, "冷冻水泵", mode, states)
                if (not pump_groups or not auxiliary_groups(search, group, "冷却水泵", mode, states)
                        or not auxiliary_groups(search, group, "冷却塔", mode, states)):
                    continue
                minimum_running = load["load_kw"] * load["hours"] / (load["hours"] - delay)
                for running_load in running_load_candidates(group, load["load_kw"], search, minimum_running,
                                                            allow_large_duty=allow_large_duty):
                    if allow_large_duty and running_load <= load["load_kw"] + 1e-7:
                        continue
                    if load["load_kw"] * load["hours"] < running_load * plant["by_row"][30] - 1e-7:
                        break
                    if not uses_two_eight(search) and not _m3_chilled_possible(
                            group, pump_groups[0], running_load / (WATER_FACTOR * setting["chw_delta_c"]), search):
                        continue
                    for cw_delta in spaced(search["by_row"][16], search["by_row"][17], 9):
                        trial = {**search, "strategy_controls": {**search["strategy_controls"],
                                 "M3": {**setting, "cw_delta_c": cw_delta}}}
                        candidate = optimized_chiller_mode(load, group, trial, states, running_load, [])
                        if candidate and transition(states, candidate, load, plant["by_row"][30], plant["by_row"][31],
                                                    {i for i, d in plant["equipment"].items() if d["kind"] == "主机"}, plant):
                            candidate["cw_delta_target_c"] = setting["cw_delta_c"]
                            candidate["cw_delta_deviation_c"] = candidate["cw_delta_actual_c"] - setting["cw_delta_c"]
                            if abs(candidate["cw_delta_deviation_c"]) > 1e-6:
                                candidate["flags"].append("cw_delta_target_unmet")
                            if allow_large_duty:
                                candidate["flags"] = [flag for flag in candidate["flags"] if flag != "low_load_duty"]
                                candidate["flags"].append("m3_large_chiller_duty_fallback")
                            return [candidate]
    return result


def choose(candidates, plant, states, load, mode):
    minimum_on, minimum_off = plant["by_row"][30], plant["by_row"][31]
    rated_order = sorted((d for d in plant["equipment"].values() if d["kind"] == "主机"),
                         key=lambda d: (-d.get("rated_cop", 0), d["id"]))
    rank = {d["id"]: i for i, d in enumerate(rated_order)}
    current = {i for i, s in states.items() if s["on"] and i in rank}
    choices = []
    setpoints = overload_setpoints(load, plant) if "load_kw" in load else None
    for candidate in candidates:
        shifted = transition(states, candidate, load, minimum_on, minimum_off, rank.keys(), plant)
        if shifted is None:
            continue
        if setpoints:
            candidate = {**candidate, "overload_factor": setpoints["overload_factor"]}
        active = set(candidate["chillers"])
        started = sorted(active - current)
        startup = sum(startup_full_power_kw(plant["equipment"][i], candidate) *
                      plant["by_row"][28] * startup_multiplier(plant["equipment"][i]) for i in started)
        energy = candidate["running_energy_kwh"] + startup
        priority = tuple(sorted(rank[i] for i in active))
        reason = "strategy_selection"
        if mode == "M1A":
            key = (len(active ^ current), len(current - active),
                   tuple(sorted(rank[i] for i in active - current)),
                   tuple(sorted(-rank[i] for i in current - active)), priority)
            reason = "maintain_current" if active == current else "required_capacity_or_boundary_change"
        elif mode in {"M0", "M1"}:
            if not current:
                key = (-len(active), priority)
                reason = "initial_maximum_feasible" if active else "maintain_current"
            else:
                key = (len(active ^ current), len(current - active),
                       tuple(sorted(rank[i] for i in active - current)),
                       tuple(sorted(-rank[i] for i in current - active)), priority)
                reason = "maintain_current" if active == current else "required_capacity_or_boundary_change"
        elif mode == "M2":
            if active and len(active) < len(current):
                current_feasible = any(set(c["chillers"]) == current and transition(states, c, load, minimum_on, minimum_off, rank.keys(), plant)
                                       for c in candidates)
                group = [plant["equipment"][i] for i in candidate["chillers"]]
                margin_load = {**load, "load_kw": load["load_kw"] / (1 - M2_RESERVE)}
                margin_values = bounded_loads(group, max(margin_load["load_kw"],
                                                        candidate.get("instantaneous_cooling_kw", load["load_kw"])))
                margin_mode = fixed_mode(margin_load, group, margin_values, plant, mode, states) if margin_values else None
                if current_feasible and margin_mode is None:
                    continue
                reason = "normal_reduction_with_reserve" if margin_mode else "physical_feasibility_reduction"
            key = (len(active), priority)
        elif mode == "M3":
            key = (candidate["power_kw"]["chiller"] * candidate["duty"], priority)
        else:
            key = (energy, priority)
        candidate = {**candidate, "start_delay_hours": start_delay(states, rank.keys(), minimum_off,
                                                                     candidate["chillers"], load["hours"])}
        if candidate["start_delay_hours"] > 1e-8:
            candidate["flags"] = [*candidate.get("flags", []), "delayed_start"]
        choices.append((key, candidate, shifted, started, startup, energy, reason))
    return min(choices, key=lambda item: item[0]) if choices else None


def schedule_strategy(segments, plant, mode, optimizer="milp_pso", *, on_interval=None):
    if mode not in MODES:
        raise ValueError(f"未知运行模式：{mode}")
    optimizer = normalize_optimizer(optimizer)
    plant = mode_plant(plant, mode)
    if mode == "M5":
        # Evaluate M5 with the established M4 physical topology; the old M5
        # special branch-flow allocation must never participate in MPC.
        plant = {**plant, "active_mode": "M4"}
        from engine.dispatch.mpc_optimizer import MPCPlanner
        planner = MPCPlanner(plant)
    issues = input_issues(plant, mode)
    if issues:
        return {"status": "input_required", "mode": mode, "mode_name": MODES[mode],
                "fixed_frequency_forced": mode == "M0", "segments": [],
                "warnings": [], "input_issues": issues, "total_energy_kwh": None}
    states = initial_states(plant)
    history, warnings, alerts, state_assumptions = [], [], [], []
    for segment_index, segment in enumerate(segments):
        records = []
        previous = None
        if segment_index:
            previous_load = segments[segment_index - 1][-1]
            gap_hours = (datetime.fromisoformat(segment[0]["time"]) -
                         datetime.fromisoformat(previous_load["time"]) -
                         timedelta(hours=previous_load["hours"])).total_seconds() / 3600
            states = {key: {"on": False, "on_hours": 0.0,
                            "off_hours": gap_hours + (state["off_hours"] if not state["on"] else 0.0)}
                      for key, state in states.items()}
            state_assumptions.append({"row": segment[0]["row"], "time": segment[0]["time"],
                                      "unrecorded_hours": gap_hours,
                                      "basis": "gap_all_off",
                                      "assumption": "模拟假设：空缺区间所有设备停机；不补负荷或能耗，停机时长取空缺时长"})
        for interval_index, load in enumerate(segment):
            calculation_start = perf_counter()
            plant["_diagnosis"] = []
            setpoints = overload_setpoints(load, plant)
            if setpoints:
                alerts.append({**interval_details(load), "code": "CHILLER_CAPACITY_SHORTFALL",
                               "message": "主机制冷量不足；按超负荷简化工况试算",
                               **setpoints})
            if mode == "M5":
                first, mpc_info = planner.decide(segment, interval_index, states)
                candidates = [first] if first is not None else []
                if not candidates:
                    # 超低/超高负荷：MPC 无可行解时沿用 M1~M4 的强制运行方案
                    # （同一工况枚举与固定出水温度规则）。
                    candidates = [{**point, "flags": [*point.get("flags", []),
                                                      "m5_extreme_load_forced_fallback"]}
                                  for point in strategy_candidates(load, plant, states, "M4", "grid", previous)]
            else:
                candidates = strategy_candidates(load, plant, states, mode, optimizer, previous)
            selected = choose(candidates, plant, states, load, mode) if candidates else None
            if selected is None:
                code, message = "NO_STRATEGY_FEASIBLE_MODE", "没有同时满足控制设定、物理边界和主机最短启停时间的方案"
                if setpoints:
                    if setpoints["overload_supply_c"] > OVERLOAD_SUPPLY_LIMIT_C + 1e-7:
                        code, message = "OVERLOAD_SUPPLY_TEMPERATURE_LIMIT", "超负荷供水温度超过13℃上限"
                    else:
                        towers = [d for d in plant["equipment"].values() if d["kind"] == "冷却塔"]
                        hot_max = plant["by_row"][13] + plant["by_row"][17]
                        upper = sum(tower_capacity_kw(t, t["rated_water_m3h"] * t["最高布水量比例"] / 100,
                                    1., hot_max, load["wet_bulb_c"],
                                    plant["by_row"][33], plant["by_row"][34]) for t in towers)
                        if tower_constraints_enabled(plant) and upper < load["load_kw"] - 1e-7:
                            code, message = "TOWER_REJECTION_INSUFFICIENT", "无可行方案：冷却塔排热能力不足"
                        else:
                            code, message = "OVERLOAD_OTHER_PHYSICAL_LIMIT", "超负荷方案未满足水力、温度或排热边界"
                pump_only = low_load_pump_only(load, plant) if not setpoints and not any(
                    state["on"] and plant["equipment"][key]["kind"] == "主机" and
                    state["on_hours"] < plant["by_row"][30] - 1e-8
                    for key, state in states.items()) else None
                if pump_only:
                    previous = None
                    code, message = "LOW_LOAD_PUMP_ONLY_UNSERVED", "低负荷无可行供冷方案；最小额定流量冷冻泵以最低频率运行，负荷未被满足"
                diagnosis = list(plant.get("_diagnosis", []))
                if diagnosis:
                    message = f"{message}；失效环节：" + "、".join(
                        FAILURE_LABELS.get(item, item) for item in diagnosis)
                warning = {**interval_details(load), "code": code, "message": message,
                           **(setpoints or {})}
                if diagnosis:
                    warning["diagnosis"] = diagnosis
                if pump_only:
                    identifier, point = pump_only
                    warning["pump_only_id"] = identifier
                    warning["pump_only_power_kw"] = point["power_kw"]
                warnings.append(warning)
                record = warning_record(load, warning)
                if pump_only:
                    identifier, point = pump_only
                    record.update(chillers=[], chw_pumps={identifier: point}, cw_pumps={}, towers={},
                                  power_kw={"chiller": 0., "chw_pump": point["power_kw"],
                                            "cw_pump": 0., "tower_fan": 0.},
                                  duty=1., running_energy_kwh=point["power_kw"] * load["hours"],
                                  startup_energy_kwh=0., interval_energy_kwh=point["power_kw"] * load["hours"],
                                  chw_pump_flow_m3h=point["flow_m3h"],
                                  flags=[code, "unserved_load", "minimum_frequency_pump_estimate"])
                records.append(record)
                if pump_only:
                    identifier, _ = pump_only
                    states = {key: ({"on": True,
                                     "on_hours": load["hours"] + (state["on_hours"] if state["on"] else 0.),
                                     "off_hours": 0.} if key == identifier else
                                    {"on": False, "on_hours": 0.,
                                     "off_hours": load["hours"] + (state["off_hours"] if not state["on"] else 0.)})
                              for key, state in states.items()}
                else:
                    states = carry_forward_states(states, load["hours"])
                state_assumptions.append({"row": load["row"], "time": load["time"],
                                          "hours": load["hours"],
                                          "basis": ("low_load_pump_only" if pump_only else
                                                    "infeasible_interval_previous_feasible_state"),
                                          "assumption": ("低负荷无可行供冷方案：仅运行指定冷冻泵，其余设备停机；负荷未满足"
                                                         if pump_only else
                                                         "模拟假设：不可运行时段延续上一可运行时段的设备开停状态并累计该状态时长；不推断主机供冷或电耗")})
                records[-1]["device_states"] = states
                if mode == "M5":
                    records[-1].update(mpc_info)
                records[-1]["calculation_time_s"] = perf_counter() - calculation_start
                if on_interval is not None:
                    on_interval(records[-1])
                continue
            _, candidate, (states, events), started, startup, energy, reason = selected
            if mode == "M4":
                previous = candidate if candidate["chillers"] else None
            if setpoints:
                rejection = sum(candidate["chiller_loads_kw"]) + candidate["power_kw"]["chiller"]
                tower_max = sum(tower_capacity_kw(
                    plant["equipment"][identifier], data["flow_m3h"],
                    1.,
                    candidate["cw_return_c"], load["wet_bulb_c"],
                    plant["by_row"][33], plant["by_row"][34])
                    for identifier, data in candidate["towers"].items())
                candidate = {**candidate, **setpoints, "rejection_kw": rejection,
                             "tower_capacity_kw": tower_max,
                             "tower_margin_kw": tower_max - rejection,
                             "extrapolated": True,
                             "flags": [*candidate.get("flags", []), "CHILLER_CAPACITY_SHORTFALL",
                                       "overload_model_extrapolation"] +
                                      (["overload_header_auxiliaries_expanded"] if mode in {"M2", "M3"} else [])}
            assumption_flags = (["gap_restart_assumption"] if segment_index and not records else [])
            if records and records[-1].get("warning"):
                assumption_flags.append("low_load_pump_only_restart_assumption" if
                                        records[-1]["warning"]["code"] == "LOW_LOAD_PUMP_ONLY_UNSERVED" else
                                        "infeasible_state_carryover_assumption")
            if assumption_flags:
                candidate = {**candidate, "flags": [*candidate.get("flags", []), *assumption_flags]}
            two_eight = uses_two_eight(plant)
            flow_control = ("温差控制" if setpoints and not two_eight
                            else plant.get("chw_flow_control", {}).get("mode", "温差控制"))
            shared_delta = setpoints["overload_delta_c"] if setpoints else plant.get("chw_flow_control", {}).get("delta_c")
            if (mode in {"M4", "M5"} and shared_delta is not None and not uses_two_eight(plant)
                    and candidate.get("chw_terminal_return_c") is not None
                    and candidate.get("chw_supply_c") is not None):
                actual_delta = candidate["chw_terminal_return_c"] - candidate["chw_supply_c"]
                candidate = {**candidate, "chw_delta_target_c": shared_delta,
                             "chw_delta_deviation_c": actual_delta - shared_delta}
            temperature_control = ("超负荷供水温度规则" if setpoints else
                                   plant.get("strategy_controls", {}).get(mode, {}).get("chw_supply_rule", "负荷-温度规则")
                                   if mode not in {"M4", "M5"} else
                                   "自动寻优" if mode == "M5" or optimizer in {"milp_pso", "lionOPT"}
                                   and "lionOPT_grid_fallback" not in candidate.get("flags", [])
                                   else "负荷-温度规则")
            records.append({**load, **candidate, "chw_flow_control_mode": flow_control,
                            "chw_flow_alpha": plant.get("chw_flow_control", {}).get("alpha") if two_eight else None,
                            "system_load_ratio": load["load_kw"] / plant["by_row"][6] if plant["by_row"].get(6) else None,
                            "chw_supply_control_mode": temperature_control,
                            "chw_delta_control_status": "inactive_two_eight" if two_eight else
                                                        "active" if setpoints else
                                                        "optimized" if mode in {"M4", "M5"} and flow_control == "温差寻优" else "active",
                            "chw_delta_actual_c": (candidate["chw_terminal_return_c"] - candidate["chw_supply_c"])
                            if candidate.get("chw_terminal_return_c") is not None and candidate.get("chw_supply_c") is not None else None,
                            "chiller_chw_inlet_c": candidate.get("chw_return_c"),
                            "started_chillers": started,
                            "startup_energy_kwh": startup, "interval_energy_kwh": energy,
                            "cycle_phase": "off" if not candidate["chillers"] else
                                           "delayed" if candidate["start_delay_hours"] > 1e-8 else
                                           "continuous" if candidate["duty"] >= 1 - 1e-8 else "early",
                            "device_states": states, "device_events": events,
                            "decision_reason": reason,
                            "group_cop": candidate.get("instantaneous_cooling_kw", load["load_kw"]) / candidate["power_kw"]["chiller"]
                            if candidate["power_kw"]["chiller"] else None})
            records[-1]["calculation_time_s"] = perf_counter() - calculation_start
            if mode == "M5":
                records[-1].update(mpc_info)
            if on_interval is not None:
                on_interval(records[-1])
        history.append({"rows": records, "status": "partial" if any(r.get("warning") for r in records)
                        and any(not r.get("warning") for r in records) else
                        "infeasible" if any(r.get("warning") for r in records) else "complete"})
    records = [r for segment in history for r in segment["rows"]]
    valid = [r for r in records if not r.get("warning")]
    auxiliary_only = [r for r in records if r.get("warning", {}).get("code") == "LOW_LOAD_PUMP_ONLY_UNSERVED"]
    accounted = valid + auxiliary_only
    result = {"status": "partial" if warnings and valid else "infeasible" if warnings else "complete",
              "mode": mode, "mode_name": MODES[mode],
              "fixed_frequency_forced": mode == "M0",
              "segments": history, "warnings": warnings, "alerts": alerts, "input_issues": [],
              "state_assumptions": state_assumptions,
              "valid_intervals": len(valid), "excluded_intervals": len(warnings),
              "auxiliary_only_intervals": len(auxiliary_only),
              "calculation_time_s": sum(r["calculation_time_s"] for r in records),
              "total_energy_kwh": sum(r["interval_energy_kwh"] for r in accounted) if accounted else None}
    if mode == "M5":
        result["mpc_diagnostics"] = {"horizon_hours": 4., "approximate": True,
                                     "beam_width": 4, "max_ranked_groups": 4,
                                     "prediction_windows": planner.windows,
                                     "candidate_evaluations": planner.evaluations,
                                     "cache_hits": planner.hits,
                                     "chilled_cache_hits": planner.chilled_hits,
                                     "evaluation_cache_hits": planner.evaluation_hits}
    if accounted:
        result.update(running_energy_kwh=sum(r["running_energy_kwh"] for r in accounted),
                      startup_energy_kwh=sum(r["startup_energy_kwh"] for r in valid),
                      served_cooling_kwh=sum(r["load_kw"] * r["hours"] for r in valid))
        result["scop"] = result["served_cooling_kwh"] / result["total_energy_kwh"] if result["total_energy_kwh"] else None
        result["energy_by_equipment_kind"] = {kind: sum(r["power_kw"][kind] * r["duty"] * r["hours"] for r in accounted)
                                               for kind in ("chiller", "chw_pump", "cw_pump", "tower_fan")}
    return result
