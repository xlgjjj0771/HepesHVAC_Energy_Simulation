"""Enumerate FCG device combinations and bounded water-side operating points."""

from itertools import combinations, product
from functools import lru_cache

from engine.io.config import tower_ids
from engine.models.power_models import WATER_FACTOR, chiller_cop, chiller_power, condenser_flows, tower_dispatch, tower_min_approach_c
from engine.dispatch.flow_allocation import (enabled, proportional_interval, chilled_operation, cooling_machine,
                                             cw_total_interval, cw_flow_candidates, branch_fields, header_chillers,
                                             chiller_flow_bounds, pump_checks_enabled, pump_flow_limits,
                                             tower_constraints_enabled, tower_flow_interval)
from engine.models.pump_lookup import solve_bank, solve_pump


def uses_two_eight(plant):
    return plant.get("chw_flow_control", {}).get("mode") == "负荷-流量模型"


def terminal_flow(load_kw, plant):
    """Shared on-state terminal demand, normalized by input average load."""
    if load_kw <= 0:
        return 0.0
    return plant["by_row"][18] * (load_kw / plant["by_row"][6]) ** plant["chw_flow_control"]["alpha"]


def cooling_ceiling(chiller, plant):
    ceiling = chiller["额定制冷量"] * chiller["最大负荷率"] / 100
    return ceiling if uses_two_eight(plant) or not plant.get("check_chiller_flow_limits", True) else min(
        ceiling, WATER_FACTOR * plant["by_row"][15] * chiller["蒸发器最大流量"])


def subsets(devices):
    for count in range(1, len(devices) + 1):
        for group in combinations(devices, count):
            yield list(group)


def tower_combinations(chillers, devices, logical=False):
    # Choose at least one available tower per participating chiller.
    choices = []
    for chiller in chillers:
        bindings = chiller.get("logical_bindings", {}) if logical else chiller
        towers = [devices[i] for i in tower_ids(bindings.get("paired_tower")) if i in devices]
        if not towers:
            return
        choices.append(list(subsets(towers)))
    for groups in product(*choices):
        yield groups


def cooling_groups(plant, chillers=None):
    if "_cooling_groups" not in plant:
        devices = list(plant["equipment"].values())
        pumps = []
        for group in subsets([d for d in devices if d["kind"] == "冷却水泵"]):
            bounds = [pump_flow_limits(d, plant) for d in group]
            pumps.append((group, sum(b[0] for b in bounds), sum(b[1] for b in bounds)))
        plant["_cooling_groups"] = pumps, None
    pumps, towers = plant["_cooling_groups"]
    required = plant.get("required_devices", set())
    required_pumps = {i for i in required if plant["equipment"][i]["kind"] == "冷却水泵"}
    required_towers = {i for i in required if plant["equipment"][i]["kind"] == "冷却塔"}
    pumps = [entry for entry in pumps if required_pumps <= {d["id"] for d in entry[0]}]
    if chillers is not None and plant["topology"]["paired_cw_pump"] == "一对一配套":
        paired_pumps = {ch["paired_cw_pump"] for ch in chillers}
        pumps = [entry for entry in pumps if {d["id"] for d in entry[0]} == paired_pumps]
    if chillers is not None and plant["topology"]["paired_tower"] == "一对一配套":
        towers = []
        for groups in tower_combinations(chillers, plant["equipment"]):
            intervals = [tower_flow_interval(group, check_water_distribution=tower_constraints_enabled(plant))
                         for group in groups]
            if all(interval is not None for interval in intervals):
                towers.append(([tower for group in groups for tower in group],
                               sum(interval[0] for interval in intervals),
                               sum(interval[1] for interval in intervals)))
    elif towers is None:
        available_towers = [d for d in plant["equipment"].values() if d["kind"] == "冷却塔"]
        towers = [(group, *bounds) for group in subsets(available_towers)
                  if (bounds := tower_flow_interval(
                      group, check_water_distribution=tower_constraints_enabled(plant))) is not None]
        plant["_cooling_groups"] = plant["_cooling_groups"][0], towers
    return pumps, [entry for entry in towers if required_towers <= {d["id"] for d in entry[0]}]


def cooling_bank(group, flow, head, plant):
    if "_bank_solver" not in plant:
        @lru_cache(maxsize=65536)
        def pump_solver(identifier, total_flow, required_head, check_flow):
            return solve_pump(plant["equipment"][identifier], total_flow, required_head, check_flow)

        def bank_pump_solver(device, total_flow, required_head, check_flow):
            return pump_solver(device["id"], total_flow, required_head, check_flow)

        @lru_cache(maxsize=4096)
        def solve(identifiers, total_flow, required_head, check_flow):
            return solve_bank([plant["equipment"][key] for key in identifiers], total_flow, required_head,
                              pump_solver=bank_pump_solver, check_flow=check_flow)
        plant["_bank_solver"] = solve
        plant["_pump_solver"] = pump_solver
    return plant["_bank_solver"](tuple(d["id"] for d in group), flow, head, pump_checks_enabled(plant))


def condenser_pump_operation(group, chillers, unit_flows, flow, head, plant):
    if plant["topology"]["paired_cw_pump"] == "公共母管自由组合":
        return cooling_bank(group, flow, head, plant)
    if "_pump_solver" not in plant:
        @lru_cache(maxsize=65536)
        def pump_solver(identifier, total_flow, required_head, check_flow):
            return solve_pump(plant["equipment"][identifier], total_flow, required_head, check_flow)
        plant["_pump_solver"] = pump_solver
    check_flow = pump_checks_enabled(plant)
    points = [plant["_pump_solver"](ch["paired_cw_pump"], q, head, check_flow)
              for ch, q in zip(chillers, unit_flows)]
    if any(point is None for point in points):
        return None
    return {"power_kw": sum(point["power_kw"] for point in points),
            "devices": {ch["paired_cw_pump"]: point for ch, point in zip(chillers, points)}}


def paired_tower_groups(group, chillers):
    selected = {tower["id"]: tower for tower in group}
    return [[selected[i] for i in tower_ids(chiller["paired_tower"]) if i in selected] for chiller in chillers]


def condenser_tower_operation(group, chillers, unit_flows, loads, cops, flow, rejection,
                              hot, wet, plant, allocation_key="rated_rejection_kw", unit_hots=None, header_flows=None):
    rows = plant["by_row"]
    if not group or flow <= 0 or rejection <= 0:
        return None
    check_tower_constraints = tower_constraints_enabled(plant)
    shared = plant["topology"]["paired_tower"] == "公共母管自由组合"
    if shared:
        interval = tower_flow_interval(group, allocation_key, check_tower_constraints)
        if interval is None:
            return None
        lower, upper = interval
    else:
        paired = paired_tower_groups(group, chillers)
        intervals = [tower_flow_interval(towers, allocation_key, check_tower_constraints) for towers in paired]
        if any(interval is None for interval in intervals) or any(q <= 0 for q in unit_flows):
            return None
        lower = max(interval[0] * flow / q for interval, q in zip(intervals, unit_flows))
        upper = min(interval[1] * flow / q for interval, q in zip(intervals, unit_flows))
    stopped_flows = {}
    if header_flows and not shared:
        running = {ch["id"] for ch in chillers}
        stopped = [ch for ch in header_chillers(chillers, plant, "paired_cw_pump") if ch["id"] not in running]
        for ch, towers in zip(stopped, paired_tower_groups(group, stopped)):
            if not towers:
                return None
            total_weight = sum(t[allocation_key] for t in towers)
            branch_flow = header_flows[ch["id"]]["cw_flow_m3h"]
            for tower in towers:
                q = branch_flow * tower[allocation_key] / total_weight
                if q > 0:
                    if check_tower_constraints:
                        maximum = tower["rated_water_m3h"] * tower["最高布水量比例"] / 100
                        upper = min(upper, maximum * flow / q)
                stopped_flows[tower["id"]] = q
    upper = min(upper, flow)
    if lower > upper + 1e-7:
        return None
    candidates = [flow] if lower <= flow <= upper else []
    if check_tower_constraints and rows.get(26) == "是":
        candidates += [upper - (upper - lower) * i / 12 for i in range(13)]
    for tower_flow in candidates:
        if tower_flow <= 0 or tower_flow > flow + 1e-7:
            continue
        if shared:
            if check_tower_constraints:
                part = tower_dispatch(group, tower_flow, rejection, hot, wet, rows[33], rows[34], allocation_key)
            else:
                part = tower_dispatch(group, tower_flow, rejection, hot, wet, rows[33], rows[34], allocation_key,
                                      check_constraints=False)
        else:
            parts = [tower_dispatch(towers, q * tower_flow / flow, load * (1 + 1 / cop),
                                    unit_hot, wet, rows[33], rows[34], allocation_key) if check_tower_constraints else
                     tower_dispatch(towers, q * tower_flow / flow, load * (1 + 1 / cop),
                                    unit_hot, wet, rows[33], rows[34], allocation_key,
                                    check_constraints=False)
                     for towers, q, load, cop, unit_hot in zip(paired, unit_flows, loads, cops,
                                                           unit_hots or [hot] * len(chillers))]
            part = None if any(x is None for x in parts) else {
                "power_kw": sum(x["power_kw"] for x in parts),
                "devices": {key: value for x in parts for key, value in x["devices"].items()},
                "flags": [flag for x in parts for flag in x["flags"]]}
        if part is None:
            continue
        tower_out = hot - rejection / (WATER_FACTOR * tower_flow)
        if tower_out < wet - 1e-7:
            continue
        part["devices"].update({
            identifier: {"flow_m3h": q * tower_flow / flow, "frequency_hz": 0., "fan_duty": 0.,
                         "rejection_kw": 0., "power_kw": 0.}
            for identifier, q in stopped_flows.items()
        })
        part.update(cw_tower_flow_m3h=tower_flow,
                    cw_tower_bypass_m3h=max(0., flow - tower_flow),
                    cw_tower_outlet_c=tower_out,
                    cw_mixed_inlet_c=hot - rejection / (WATER_FACTOR * flow))
        if flow - tower_flow > 1e-7:
            part["flags"] = sorted(set(part["flags"] + ["cooling_tower_bypass_estimate"]))
        return part
    return None


def tower_bypass_fields(tower):
    return {key: tower[key] for key in ("cw_tower_flow_m3h", "cw_tower_bypass_m3h",
                                        "cw_tower_outlet_c", "cw_mixed_inlet_c") if key in tower}


def spaced(low: float, high: float, count: int) -> list[float]:
    if low > high + 1e-7:
        return []
    if high - low < 1e-6:
        return [low]
    return [low + (high - low) * index / (count - 1) for index in range(count)]


def calculation_profile(plant: dict) -> dict:
    """Select calculation precision from the active chiller model grades."""
    grades = [
        str(device.get("model_grade", "A")).upper()
        for device in plant.get("equipment", {}).values()
        if device.get("kind") == "主机" and device.get("备用设备") != "是"
    ]
    if grades and all(grade == "A" for grade in grades):
        profile = {"group": "全部A级", "calculation_class": "1类计算",
                "flow_points": 3, "hot_points": 3,
                "refine": False, "label": "简化计算", "tower_checks": False, "pump_checks": False}
    elif grades and all(grade == "C" for grade in grades):
        profile = {"group": "全部C级", "calculation_class": "3类计算",
                "flow_points": 11, "hot_points": 8,
                "refine": True, "label": "详细计算", "tower_checks": True, "pump_checks": True}
    else:
        profile = {"group": "不含C且包含B", "calculation_class": "2类计算",
                "flow_points": 11, "hot_points": 8,
                "refine": False, "label": "中等精度计算", "tower_checks": False, "pump_checks": True}
    plant["_calculation_profile"] = profile
    return profile


def supply_temperature_rule_cap(load_kw: float, plant: dict,
                                wet_bulb_c: float | None = None) -> float:
    """Return the load-temperature rule's upper bound for M4/M5 search."""
    rows = plant["by_row"]
    peak = rows[6]
    # Building-side anchors only. Runner resolves the effective valley once
    # from the entire input. The 10% lower anchor applies only to the
    # temperature curve, not to the actual cooling load or equipment staging.
    valley = min(peak, max(.1 * peak, float(plant.get("effective_valley_load_kw",
                                                    plant.get("system", {}).get("全年谷值负荷") or 0.))))
    if load_kw >= peak:
        supply = float(rows[10])
    elif load_kw <= valley:
        supply = float(rows[11])
    else:
        supply = rows[10] + (rows[11] - rows[10]) * (peak - load_kw) / (peak - valley)
    system = plant.get("system", {})
    coefficient = float(system.get("湿球-冷冻水修正系数") or 0)
    reference = float(system.get("参考湿球温度") or 20)
    if wet_bulb_c is not None and plant.get("active_mode") in {"M3", "M4", "M5"}:
        supply += coefficient * (wet_bulb_c - reference)
    return min(float(rows[11]), max(float(rows[10]), supply))


def supply_temperature(load_kw: float, plant: dict, wet_bulb_c: float | None = None) -> float:
    """Return the operating-point temperature used by fixed strategies."""
    return supply_temperature_rule_cap(load_kw, plant, wet_bulb_c)


def required_head(flow: float, design_flow: float, design_head: float, fixed_head: float) -> float:
    if design_flow <= 0 or design_head < fixed_head:
        raise ValueError("Invalid system resistance calibration")
    return fixed_head + (design_head - fixed_head) * (flow / design_flow) ** 2


def minimum_running_load(chillers: list[dict], load_kw: float, plant: dict) -> float:
    """Lowest instantaneous cooling allowed by chiller and evaporator limits."""
    total = sum(chiller["额定制冷量"] for chiller in chillers)
    bypass_enabled = plant["by_row"][24] == "是" or not plant.get("check_chiller_flow_limits", True)
    minimum = load_kw
    if enabled(plant):
        floors = [max(ch["额定制冷量"]*ch["最小负荷率"]/100,
                      0 if bypass_enabled or uses_two_eight(plant) else WATER_FACTOR*plant["by_row"][14]*ch["蒸发器最小流量"])
                  for ch in chillers]
        if any(q > ch["额定制冷量"]*ch["最大负荷率"]/100+1e-7 for ch,q in zip(chillers,floors)):
            return float("inf")
        return max(load_kw, sum(floors))
    for chiller in chillers:
        share = chiller["额定制冷量"] / total
        minimum = max(minimum,
                      chiller["额定制冷量"] * chiller["最小负荷率"] / (100 * share),
                      0 if bypass_enabled or uses_two_eight(plant) else WATER_FACTOR * plant["by_row"][14] * chiller["蒸发器最小流量"] / share)
    if any(minimum * ch["额定制冷量"] / total > ch["额定制冷量"] * ch["最大负荷率"] / 100 + 1e-7 for ch in chillers):
        requirements = [max(ch["额定制冷量"] * ch["最小负荷率"] / 100,
                            0 if bypass_enabled or uses_two_eight(plant) else WATER_FACTOR * plant["by_row"][14] * ch["蒸发器最小流量"]) for ch in chillers]
        low = max(load_kw, sum(requirements))
        high = sum(ch["额定制冷量"] * ch["最大负荷率"] / 100 for ch in chillers)
        if low > high or any(q > ch["额定制冷量"] * ch["最大负荷率"] / 100 + 1e-7 for ch, q in zip(chillers, requirements)):
            return float("inf")
        for _ in range(45):
            mid = (low + high) / 2
            allocated = allocate_running_load(chillers, mid)
            if all(q >= floor for q, floor in zip(allocated, requirements)):
                high = mid
            else:
                low = mid
        minimum = high
    return minimum


def low_load_duty_allowed(load_kw: float, plant: dict) -> bool:
    """Cycle only below the smallest active chiller's stable cooling output."""
    smallest = min((d for d in plant.get("header_equipment", plant["equipment"]).values()
                    if d["kind"] == "主机"), key=lambda ch: ch["额定制冷量"], default=None)
    threshold = smallest["额定制冷量"] * smallest["最小负荷率"] / 100 if smallest else 0.
    return 0 < load_kw < threshold


def large_chiller_duty_allowed(chillers: list[dict], load_kw: float, plant: dict) -> bool:
    """Permit a larger single chiller below its own minimum, after continuous M3 fails."""
    if len(chillers) != 1 or load_kw <= 0:
        return False
    smallest = min((d["额定制冷量"] for d in plant.get("header_equipment", plant["equipment"]).values()
                    if d["kind"] == "主机"), default=float("inf"))
    unit = chillers[0]
    return (unit["额定制冷量"] > smallest and
            load_kw < unit["额定制冷量"] * unit["最小负荷率"] / 100)


def running_load_candidates(chillers: list[dict], load_kw: float, plant: dict,
                            minimum_kw: float | None = None, *, allow_large_duty: bool = False):
    """Search upward from the water-side minimum when the condenser also limits output."""
    floor = max(minimum_running_load(chillers, load_kw, plant), minimum_kw or 0.0)
    ceiling = sum(chiller["额定制冷量"] * chiller["最大负荷率"] / 100
                  for chiller in chillers)
    if floor > ceiling + 1e-7:
        return
    if not (low_load_duty_allowed(load_kw, plant) or
            (allow_large_duty and large_chiller_duty_allowed(chillers, load_kw, plant))):
        if floor <= load_kw + 1e-7:
            yield load_kw
        return
    yield floor
    offsets = list(range(1, 13)) + list(range(14, 32, 2)) + list(range(35, 76, 5))
    offsets += list(range(90, int(ceiling - floor) + 21, 20))
    last = floor
    for offset in offsets:
        if floor + offset <= ceiling + 1e-7:
            yield floor + offset
            last = floor + offset
    if ceiling > last + 1e-7:
        yield ceiling


def allocate_running_load(chillers: list[dict], total_load: float) -> list[float] | None:
    """Split by rated capacity; redistribute only shares above a unit ceiling."""
    loads = [0.0] * len(chillers)
    available = list(range(len(chillers)))
    remaining = total_load
    while available:
        rated = sum(chillers[i]["额定制冷量"] for i in available)
        capped = [i for i in available if remaining * chillers[i]["额定制冷量"] / rated >
                  chillers[i]["额定制冷量"] * chillers[i]["最大负荷率"] / 100 + 1e-7]
        if not capped:
            for i in available:
                loads[i] = remaining * chillers[i]["额定制冷量"] / rated
            return loads
        for i in capped:
            loads[i] = chillers[i]["额定制冷量"] * chillers[i]["最大负荷率"] / 100
            remaining -= loads[i]
            available.remove(i)
    return loads if remaining <= 1e-7 else None


def _chilled_side(chillers: list[dict], load_kw: float, supply_c: float,
                  plant: dict, running_load_kw: float | None = None,
                  run_loads_override: list[float] | None = None, *, coarse: bool = False):
    def flow_points(low, high, count):
        points = spaced(low, high, count)
        if coarse and len(points) > 3:
            return [points[0], points[(len(points) - 1) // 2], points[-1]]
        return points

    rows = plant["by_row"]
    running_load_kw = minimum_running_load(chillers, load_kw, plant) if running_load_kw is None else running_load_kw
    if running_load_kw < load_kw - 1e-7 or running_load_kw <= 0:
        return None
    duty = load_kw / running_load_kw
    if enabled(plant):
        from engine.dispatch.control_strategies import bounded_loads
        allocator = bounded_loads
    else:
        allocator = allocate_running_load
    run_loads = (list(run_loads_override) if run_loads_override is not None
                 else allocator(chillers, running_load_kw))
    if run_loads is None or abs(sum(run_loads) - running_load_kw) > 1e-5:
        return None
    for chiller, demand in zip(chillers, run_loads):
        minimum = chiller["额定制冷量"] * chiller["最小负荷率"] / 100
        maximum = chiller["额定制冷量"] * chiller["最大负荷率"] / 100
        if demand < minimum - 1e-7 or demand > maximum + 1e-7:
            return None
    total_run = sum(run_loads)
    dedicated = plant["topology"]["paired_pump"] == "一对一配套"
    pump_groups = [[plant["equipment"][chiller["paired_pump"]] for chiller in chillers]] if dedicated else list(
        subsets([d for d in plant["equipment"].values() if d["kind"] == "冷冻水泵"]))
    required = {i for i in plant.get("required_devices", set()) if plant["equipment"][i]["kind"] == "冷冻水泵"}
    pump_groups = [group for group in pump_groups if required <= {d["id"] for d in group}]
    if uses_two_eight(plant):
        low = high = terminal_flow(total_run, plant)
    else:
        low = total_run / (WATER_FACTOR * rows[15]) if rows[15] > 0 else float("inf")
        high = total_run / (WATER_FACTOR * rows[14]) if rows[14] > 0 else float("inf")
        shared_delta = plant.get("chw_flow_control", {}).get("delta_c")
        if shared_delta is not None:
            low = high = total_run / (WATER_FACTOR * shared_delta)
    if not enabled(plant):
        for chiller, run_load in zip(chillers, run_loads):
            share = run_load / total_run
            ch_low, ch_high = chiller_flow_bounds(chiller, plant, "chw")
            if rows[24] != "是":
                low = max(low, ch_low / share)
            high = min(high, ch_high / share)
    elif plant["topology"]["paired_pump"] == "公共母管自由组合" and plant.get("active_mode") == "M5":
        bounds = [(0. if rows[24] == "是" else chiller_flow_bounds(ch, plant, "chw")[0],
                   chiller_flow_bounds(ch, plant, "chw")[1]) for ch in chillers]
        low, high = max(low, sum(b[0] for b in bounds)), min(high, sum(b[1] for b in bounds))
    elif plant["topology"]["paired_pump"] == "公共母管自由组合":
        bounds = [(0. if rows[24] == "是" else chiller_flow_bounds(ch, plant, "chw")[0],
                   chiller_flow_bounds(ch, plant, "chw")[1]) for ch in chillers]
        interval = proportional_interval([ch["额定制冷量"] for ch in chillers], bounds)
        if interval is None:
            return None
        low, high = max(low, interval[0]), min(high, interval[1])
    if low > high:
        return None
    fixed_head = 1000 * rows[20] / (rows[33] * 9.80665)
    pump_checks = pump_checks_enabled(plant)
    best = None
    for pumps in pump_groups:
        for branch_flow in flow_points(low, high, 8):
            max_pump_flow = min(float("inf") if rows[24] == "是" else branch_flow,
                                sum(pump_flow_limits(pump, plant)[1] for pump in pumps),
                                *(chiller_flow_bounds(ch, plant, "chw")[1] * total_run / q
                                  for ch, q in zip(chillers, run_loads)))
            min_pump_flow = max(branch_flow, *(chiller_flow_bounds(ch, plant, "chw")[0] * total_run / q
                                               for ch, q in zip(chillers, run_loads)))
            if enabled(plant):
                max_pump_flow = min(float("inf") if rows[24] == "是" else branch_flow,
                                    sum(pump_flow_limits(p, plant)[1] for p in pumps),
                                    sum(chiller_flow_bounds(ch, plant, "chw")[1] for ch in chillers))
                min_pump_flow = max(branch_flow, sum(chiller_flow_bounds(ch, plant, "chw")[0] for ch in chillers))
            for pump_flow in flow_points(min_pump_flow, max_pump_flow, 12):
                head = required_head(pump_flow, rows[18], rows[19], fixed_head)
                if enabled(plant):
                    operation = chilled_operation(chillers, run_loads, branch_flow, pump_flow, pumps, plant)
                elif dedicated:
                    points = [solve_pump(pump, pump_flow * run_load / total_run, head, pump_checks)
                              for pump, run_load in zip(pumps, run_loads)]
                    if any(point is None for point in points):
                        continue
                    operation = {"power_kw": sum(point["power_kw"] for point in points),
                                 "devices": {pump["id"]: point for pump, point in zip(pumps, points)}}
                else:
                    operation = cooling_bank(pumps, pump_flow, head, plant)
                if operation is None:
                    continue
                if best is None or operation["power_kw"] < best["power_kw"]:
                    best = {**operation, "branch_flow_m3h": branch_flow,
                            "pump_flow_m3h": pump_flow,
                            "bypass_m3h": pump_flow - branch_flow,
                            "return_c": supply_c + total_run / (WATER_FACTOR * pump_flow),
                            "terminal_return_c": supply_c + total_run / (WATER_FACTOR * branch_flow),
                            "duty": duty, "run_loads_kw": run_loads}
    return best


def best_mode(load: dict, chiller_group: list[dict], plant: dict,
              minimum_kw: float | None = None) -> dict | None:
    profile = calculation_profile(plant)
    supply = supply_temperature(load["load_kw"], plant, load["wet_bulb_c"])
    for running_load in running_load_candidates(chiller_group, load["load_kw"], plant, minimum_kw):
        result = _best_mode_at_running_load(load, chiller_group, plant, supply, running_load)
        if result is not None:
            return result
    if profile["refine"]:
        # The coarse grid can miss a narrow feasible window near the
        # condenser inlet and delta-T boundaries at high wet-bulb temperature.
        for running_load in running_load_candidates(chiller_group, load["load_kw"], plant, minimum_kw):
            result = _fine_mode_at_running_load(load, chiller_group, plant, supply, running_load)
            if result is not None:
                result["flags"].append("adaptive_cw_grid")
                return result
    return None


def _fine_values(low: float, high: float, step: float) -> list[float]:
    if high < low - 1e-8:
        return []
    values = [low + step * i for i in range(int((high - low) / step) + 1)]
    if not values or high - values[-1] > 1e-8:
        values.append(high)
    return values


def _fine_mode_at_running_load(load: dict, chiller_group: list[dict], plant: dict,
                               supply: float, running_load: float) -> dict | None:
    if enabled(plant):
        return _best_mode_at_running_load(load, chiller_group, plant, supply, running_load, fine=True)
    rows = plant["by_row"]
    chilled = _chilled_side(chiller_group, load["load_kw"], supply, plant, running_load)
    if chilled is None:
        return None
    run_loads = chilled["run_loads_kw"]
    total_run = sum(run_loads)
    duty = chilled["duty"]
    wet = load["wet_bulb_c"]
    approach = tower_min_approach_c(wet, plant["tower_capacity_ratio"])
    pump_groups, tower_groups = cooling_groups(plant, chiller_group)
    best = None
    hot_low = max(rows[12] + rows[16], wet + approach + rows[16])
    hot_high = rows[13] + rows[17]
    for hot in _fine_values(hot_low, hot_high, 0.1):
        inlet_low = max(rows[12], wet + approach, hot - rows[17])
        inlet_high = min(rows[13], hot - rows[16])
        for inlet in _fine_values(inlet_low, inlet_high, 0.05):
            values = [chiller_cop(ch, q / ch["额定制冷量"], supply, inlet, hot)
                      for ch, q in zip(chiller_group, run_loads)]
            if any(value is None for value in values):
                continue
            chiller_kw = sum(q / value[0] for q, value in zip(run_loads, values))
            rejection = total_run + chiller_kw
            flow = rejection / (WATER_FACTOR * (hot - inlet))
            unit_flows = condenser_flows(chiller_group, run_loads, [v[0] for v in values], flow)
            if unit_flows is None:
                continue
            for pump_group, pump_low, pump_high in pump_groups:
                if not pump_low - 1e-7 <= flow <= pump_high + 1e-7:
                    continue
                head = required_head(flow, rows[21], rows[22], rows[23])
                cooling = condenser_pump_operation(pump_group, chiller_group, unit_flows,
                                                   flow, head, plant)
                if cooling is None:
                    continue
                for tower_group, tower_low, tower_high in tower_groups:
                    if flow < tower_low - 1e-7 or (rows.get(26) != "是" and flow > tower_high + 1e-7):
                        continue
                    tower = condenser_tower_operation(tower_group, chiller_group, unit_flows,
                                                       run_loads, [v[0] for v in values],
                                                       flow, rejection, hot, wet, plant)
                    if tower is None:
                        continue
                    powers = {"chiller": chiller_kw,
                              "chw_pump": chilled["power_kw"],
                              "cw_pump": cooling["power_kw"],
                              "tower_fan": tower["power_kw"]}
                    running_energy = sum(powers.values()) * duty * load["hours"]
                    model_estimate = any(ch["power_model"].uses_estimator(
                        supply, hot, q / ch["额定制冷量"])
                        for ch, q in zip(chiller_group, run_loads))
                    if best is None or running_energy < best["running_energy_kwh"]:
                        best = {
                            "chillers": [ch["id"] for ch in chiller_group],
                            "chiller_loads_kw": run_loads,
                            "instantaneous_cooling_kw": total_run,
                            "chiller_cop": [v[0] for v in values],
                            "chw_supply_c": supply, "chw_return_c": chilled["return_c"],
                            "chw_terminal_return_c": chilled["terminal_return_c"],
                            "cw_supply_c": inlet, "cw_return_c": hot,
                            "chw_branch_flow_m3h": chilled["branch_flow_m3h"],
                            "chw_pump_flow_m3h": chilled["pump_flow_m3h"],
                            "chw_bypass_m3h": chilled["bypass_m3h"],
                            "cw_flow_m3h": flow, **tower_bypass_fields(tower), "chw_pumps": chilled["devices"],
                            "chiller_cw_flows_m3h": unit_flows,
                            "cw_pumps": cooling["devices"], "towers": tower["devices"],
                            "power_kw": powers, "duty": duty,
                            "on_hours": duty * load["hours"],
                            "running_energy_kwh": running_energy,
                            "extrapolated": any(v[1] for v in values),
                            "flags": tower["flags"] +
                                     (["chiller_predictor_estimate"] if model_estimate else []) +
                                     (["chiller_plr_extrapolation"] if any(
                                         q / ch["额定制冷量"] > max(ch["plr_axis"]) + 1e-8
                                         for ch, q in zip(chiller_group, run_loads)) else []) +
                                     (["low_load_duty"] if duty < 1 else []),
                        }
    if best is not None:
        profile = calculation_profile(plant)
        best.update(calculation_group=profile["group"],
                    calculation_class=profile["calculation_class"],
                    calculation_precision=profile["label"],
                    calculation_grid="fine-step")
    return best


def _best_mode_at_running_load(load: dict, chiller_group: list[dict],
                               plant: dict, supply: float, running_load: float, fine=False) -> dict | None:
    profile = calculation_profile(plant)
    rows = plant["by_row"]
    chilled = _chilled_side(chiller_group, load["load_kw"], supply, plant, running_load)
    if chilled is None:
        return None
    duty = chilled["duty"]
    total_run = sum(chilled["run_loads_kw"])
    chillers = list(chiller_group)
    pump_groups, tower_groups = cooling_groups(plant, chillers)
    if not pump_groups or not tower_groups:
        return None
    min_approach = tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"])
    best = None

    @lru_cache(maxsize=4096)
    def machine_at(flow, hot, unit_flows):
        # A machine operating point does not depend on the auxiliary group.
        # This cache lives only for this load, chiller group and supply value.
        return (cooling_machine(chillers, chilled["run_loads_kw"], supply, hot, flow, plant, unit_flows=unit_flows)
                if enabled(plant) else chiller_power(chillers, chilled["run_loads_kw"], supply,
                                                     hot, flow, (rows[12], rows[13])))

    for pump_group, pump_low, pump_high in pump_groups:
        for tower_group, tower_low, tower_high in tower_groups:
            low = sum(chiller_flow_bounds(ch, plant, "cw")[0] for ch in chillers)
            if tower_constraints_enabled(plant):
                low = max(low, sum(t["rated_water_m3h"] * t["最低布水量比例"] / 100 for t in tower_group))
            high = min(sum(chiller_flow_bounds(ch, plant, "cw")[1] for ch in chillers),
                       float("inf") if rows.get(26) == "是" or not tower_constraints_enabled(plant) else
                       sum(t["rated_water_m3h"] * t["最高布水量比例"] / 100 for t in tower_group))
            if enabled(plant):
                interval = cw_total_interval(chillers, plant)
                if interval is None:
                    continue
                low, high = max(low, interval[0], pump_low, tower_low), min(
                    high, interval[1], pump_high, float("inf") if rows.get(26) == "是" else tower_high)
            if high < low:
                continue
            if high < pump_low - 1e-7 or low > pump_high + 1e-7 or high < tower_low - 1e-7 or (
                    rows.get(26) != "是" and low > tower_high + 1e-7):
                continue
            flow_points = 31 if fine else profile["flow_points"]
            hot_points = 65 if fine else profile["hot_points"]
            for flow in spaced(low, high, flow_points):
                if not pump_low - 1e-7 <= flow <= pump_high + 1e-7 or flow < tower_low - 1e-7 or (
                        rows.get(26) != "是" and flow > tower_high + 1e-7):
                    continue
                head = required_head(flow, rows[21], rows[22], rows[23])
                for hot in spaced(rows[12] + rows[16], rows[13] + rows[17], hot_points):
                    allocations = cw_flow_candidates(chillers, chilled["run_loads_kw"], flow, plant) if enabled(plant) else [None]
                    for unit_flows in allocations:
                        machine = machine_at(flow, hot, None if unit_flows is None else tuple(unit_flows))
                        if machine is None:
                            continue
                        inlet = machine["cw_inlet_c"]
                        if not rows[16] - 1e-7 <= hot - inlet <= rows[17] + 1e-7:
                            continue
                        if inlet - load["wet_bulb_c"] < min_approach - 1e-7:
                            continue
                        if inlet <= load["wet_bulb_c"] or hot <= inlet:
                            continue
                        cooling = condenser_pump_operation(pump_group, chillers,
                                                           machine["cw_flows_m3h"], flow, head, plant)
                        if cooling is None:
                            continue
                        tower = condenser_tower_operation(tower_group, chillers,
                                                           machine["cw_flows_m3h"], chilled["run_loads_kw"],
                                                           machine["cop"], flow, machine["rejection_kw"],
                                                           hot, load["wet_bulb_c"], plant, unit_hots=machine.get("cw_outlets_c"))
                        if tower is None:
                            continue
                        powers = {"chiller": machine["power_kw"],
                                  "chw_pump": chilled["power_kw"],
                                  "cw_pump": cooling["power_kw"], "tower_fan": tower["power_kw"]}
                        running_energy = sum(powers.values()) * duty * load["hours"]
                        if best is None or running_energy < best["running_energy_kwh"]:
                            best = {
                                **branch_fields(chilled, machine),
                                "chillers": [ch["id"] for ch in chillers],
                                "chiller_loads_kw": chilled["run_loads_kw"],
                                "instantaneous_cooling_kw": total_run,
                                "chiller_cop": machine["cop"],
                                "chw_supply_c": supply, "chw_return_c": chilled["return_c"],
                                "chw_terminal_return_c": chilled["terminal_return_c"],
                                "cw_supply_c": inlet, "cw_return_c": hot,
                                "chw_branch_flow_m3h": chilled["branch_flow_m3h"],
                                "chw_pump_flow_m3h": chilled["pump_flow_m3h"],
                                "chw_bypass_m3h": chilled["bypass_m3h"],
                                "cw_flow_m3h": flow, **tower_bypass_fields(tower), "chw_pumps": chilled["devices"],
                                "chiller_cw_flows_m3h": machine["cw_flows_m3h"],
                                "cw_pumps": cooling["devices"], "towers": tower["devices"],
                                "power_kw": powers, "duty": duty,
                                "on_hours": duty * load["hours"],
                                "running_energy_kwh": running_energy,
                                "calculation_group": profile["group"],
                                "calculation_class": profile["calculation_class"],
                                "calculation_precision": profile["label"],
                                "calculation_grid": f"{flow_points}x{hot_points}",
                                "extrapolated": machine["extrapolated"],
                                "flags": tower["flags"] +
                                         (["chiller_predictor_estimate"] if machine["model_estimate"] else []) +
                                         (["chiller_plr_extrapolation"] if machine["plr_extrapolated"] else []) +
                                         (["low_load_duty"] if duty < 1 else []),
                            }
    return best


def candidate_modes(load: dict, plant: dict) -> dict[tuple[str, ...], dict]:
    if plant.get("optimizer_method") == "milp_pso":
        from engine.dispatch.hybrid_optimizer import hybrid_modes
        modes = hybrid_modes(load, plant, top_k=3)
        if modes:
            return modes
        plant.setdefault("hybrid_statistics", {}).setdefault("fallback_grid", 0)
        plant["hybrid_statistics"]["fallback_grid"] += 1
    if load["load_kw"] <= 0:
        return {(): {"chillers": [], "duty": 0.0, "power_kw": {key: 0.0 for key in
                ("chiller", "chw_pump", "cw_pump", "tower_fan")},
                "running_energy_kwh": 0.0, "flags": []}}
    chillers = [device for device in plant["equipment"].values() if device["kind"] == "主机"]
    result = {}
    counts = plant.setdefault("search_statistics", {"chiller_groups_considered":0, "chiller_groups_pruned":0,
                                                   "chiller_groups_evaluated":0, "feasible_chiller_groups":0})
    for group in subsets(chillers):
        counts["chiller_groups_considered"] += 1
        required = {i for i in plant.get("required_devices", set()) if plant["equipment"][i]["kind"] == "主机"}
        if not required <= {ch["id"] for ch in group}:
            continue
        minimum_kw = None
        if "_start_states" in plant:
            from engine.dispatch.control_strategies import start_delay
            delay = start_delay(plant["_start_states"], {ch["id"] for ch in chillers},
                                plant["by_row"][31], [ch["id"] for ch in group], load["hours"])
            if delay is None:
                continue
            minimum_kw = load["load_kw"] * load["hours"] / (load["hours"] - delay)
        maximum = sum(cooling_ceiling(ch, plant) for ch in group)
        if load["load_kw"] > maximum + 1e-7:
            counts["chiller_groups_pruned"] += 1
            continue
        floor = max(minimum_running_load(group, load["load_kw"], plant), minimum_kw or 0.0)
        ceiling = sum(ch["额定制冷量"] * ch["最大负荷率"] / 100 for ch in group)
        if floor > ceiling + 1e-7 or load["load_kw"] * load["hours"] + 1e-7 < floor * plant["by_row"][30]:
            counts["chiller_groups_pruned"] += 1
            continue
        supply = supply_temperature(load["load_kw"], plant, load["wet_bulb_c"])
        if any(not ch["model_runtime_bounds"]["t1_c"][0] <= supply <=
               ch["model_runtime_bounds"]["t1_c"][1] for ch in group):
            counts["chiller_groups_pruned"] += 1
            continue
        counts["chiller_groups_evaluated"] += 1
        value = best_mode(load, group, plant, minimum_kw) if minimum_kw is not None else best_mode(load, group, plant)
        if value is not None:
            counts["feasible_chiller_groups"] += 1
            result[tuple(item["id"] for item in group)] = value
    return result
