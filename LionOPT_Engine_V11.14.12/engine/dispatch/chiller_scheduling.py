"""Independent interval dispatch with local minimum-on checks and start accounting."""

from datetime import datetime, timedelta
from math import isfinite

from engine.dispatch.optimize_utils import candidate_modes, cooling_ceiling, minimum_running_load, subsets
from engine.models.power_models import WATER_FACTOR
from engine.io.report_format import format_number


def interval_details(load: dict) -> dict:
    start = datetime.fromisoformat(load["time"])
    end = start + timedelta(hours=load["hours"])
    return {"row": load["row"], "start_time": start.strftime("%m-%d %H:%M"),
            "end_time": end.strftime("%m-%d %H:%M"),
            "load_kw": load["load_kw"], "hours": load["hours"]}


def startup_multiplier(chiller: dict) -> float:
    return .20 if chiller["是否变频冷水机组"] == "是" else .50


def startup_full_power_kw(chiller: dict, mode: dict) -> float:
    """Full-load power at the selected interval's chilled/condenser outlet temperatures."""
    maximum = max(1.0, chiller["最大负荷率"] / 100)
    hot = (mode["cw_outlets_c"][mode["chillers"].index(chiller["id"])]
           if mode.get("cw_outlets_c") and chiller["id"] in mode.get("chillers", []) else mode["cw_return_c"])
    bounds = chiller.get("model_runtime_bounds")
    if mode.get("overload_factor", 1.) > 1 and bounds is not None:
        bounds = {**bounds, "t1_c": [bounds["t1_c"][0], max(bounds["t1_c"][1], mode["chw_supply_c"])]}
    result = chiller["power_model"].cop(mode["chw_supply_c"], hot, 1.0, maximum,
                                        bounds,
                                        chiller.get("model_reference_conditions"),
                                        chiller.get("cop_multiplier", 1.0))
    if result is None:
        raise ValueError(f"满负荷启动基准 COP 不可计算: {chiller['id']}")
    return chiller["额定制冷量"] / result[0]


def minimum_on_warnings(intervals: list[dict], plant: dict) -> list[dict]:
    """Find every interval below the standalone minimum-on energy bound."""
    minimum_on = plant["by_row"][30]
    chillers = [item for item in plant["equipment"].values() if item["kind"] == "主机"]
    warnings = []
    for load in intervals:
        if load["load_kw"] <= 0:
            continue
        minimum_kw = min(minimum_running_load(group, load["load_kw"], plant)
                         for group in subsets(chillers))
        if not isfinite(minimum_kw):
            continue  # Physical infeasibility is reported by the candidate search.
        demand_kwh = load["load_kw"] * load["hours"]
        if demand_kwh + 1e-7 < minimum_kw * minimum_on:
            warnings.append({"code": "LOW_LOAD_BELOW_MIN_ON_ENERGY",
                             **interval_details(load), "demand_kwh": demand_kwh,
                             "minimum_running_kw_lower_bound": minimum_kw,
                             "minimum_on_kwh_lower_bound": minimum_kw * minimum_on,
                             "minimum_on_hours": minimum_on,
                             "message": "负荷能量不足以满足本时段的最短开机时间；不跨时段拼接"})
    return warnings


def warning_record(load: dict, warning: dict) -> dict:
    fields = ("chillers", "chiller_loads_kw", "instantaneous_cooling_kw",
              "chiller_cop", "chw_supply_c", "chw_return_c", "chw_terminal_return_c", "cw_supply_c",
              "cw_return_c", "chw_branch_flow_m3h", "chw_pump_flow_m3h",
              "chw_bypass_m3h", "cw_flow_m3h", "cw_tower_flow_m3h",
              "cw_tower_bypass_m3h", "cw_tower_outlet_c", "cw_mixed_inlet_c",
              "chw_pumps", "cw_pumps", "towers",
              "power_kw", "duty", "on_hours", "start_delay_hours", "running_energy_kwh",
              "startup_energy_kwh", "interval_energy_kwh", "started_chillers",
              "cycle_phase", "extrapolated")
    return {**load, **{key: None for key in fields},
            "flags": [warning["code"]], "warning": warning}


def schedule_segment(intervals: list[dict], plant: dict,
                     warnings_by_row: dict[int, dict] | None = None) -> dict:
    """Choose the lowest current-interval energy; no future-state optimization."""
    minimum_on = plant["by_row"][30]
    reference_hours = plant["by_row"][28]
    previous_running = set()
    history, warnings, total = [], [], 0.0
    for load in intervals:
        if warnings_by_row and load["row"] in warnings_by_row:
            warning = warnings_by_row[load["row"]]
            history.append(warning_record(load, warning))
            warnings.append(warning)
            previous_running = set()
            continue
        choices = []
        modes = list(candidate_modes(load, plant).values())
        # In hybrid mode, always retain the actually running previous group as a candidate.
        # This is a current-interval startup-aware comparison, not future-state optimization.
        if plant.get("optimizer_method") == "milp_pso" and previous_running and not any(
                set(mode["chillers"]) == previous_running for mode in modes):
            from engine.dispatch.hybrid_optimizer import hybrid_group_mode
            continuity = hybrid_group_mode(load, plant, sorted(previous_running))
            if continuity is not None:
                modes.append(continuity)
                plant.setdefault("hybrid_statistics", {}).setdefault("continuity_candidates", 0)
                plant["hybrid_statistics"]["continuity_candidates"] += 1
        for mode in modes:
            if mode["chillers"] and mode["duty"] * load["hours"] + 1e-7 < minimum_on:
                continue
            active = set(mode["chillers"])
            started = sorted(active - previous_running)
            startup = sum(startup_full_power_kw(plant["equipment"][identifier], mode) *
                          reference_hours * startup_multiplier(plant["equipment"][identifier])
                          for identifier in started)
            choices.append((mode["running_energy_kwh"] + startup, mode, started, startup))
        if not choices:
            too_short = modes and all(mode["chillers"] and
                                      mode["duty"] * load["hours"] + 1e-7 < minimum_on
                                      for mode in modes)
            evaporator_limit = sum(cooling_ceiling(chiller, plant)
                                   for chiller in plant["equipment"].values()
                                   if chiller["kind"] == "主机")
            water_limited = load["load_kw"] > evaporator_limit + 1e-7
            warning = {"code": "LOW_LOAD_BELOW_MIN_ON_ENERGY" if too_short
                       else "CHW_FLOW_DELTA_T_LIMIT" if water_limited
                       else "NO_LOCAL_FEASIBLE_MODE", **interval_details(load),
                       "message": ("可行瞬时工况的开机时长均低于最短开机时间"
                                   if too_short else
                                   f"冷冻侧最大温差与各主机蒸发器最大流量限定冷量上界为{format_number(evaporator_limit)}kW"
                                   if water_limited else "当前时段无满足设备运行边界的工况")}
            if too_short:
                minimum_kwh = min(mode["instantaneous_cooling_kw"] * minimum_on
                                  for mode in modes)
                warning.update({"demand_kwh": load["load_kw"] * load["hours"],
                                "minimum_on_kwh_lower_bound": minimum_kwh,
                                "minimum_on_hours": minimum_on})
            history.append(warning_record(load, warning))
            warnings.append(warning)
            previous_running = set()
            continue
        energy, mode, started, startup = min(choices, key=lambda item: item[0])
        record = {**load, **mode,
                  "cycle_phase": "off" if not mode["chillers"] else
                                 ("continuous" if mode["duty"] >= 1 - 1e-8 else "early"),
                  "started_chillers": started, "startup_energy_kwh": startup,
                  "interval_energy_kwh": energy}
        history.append(record)
        total += energy
        previous_running = set(mode["chillers"]) if mode["duty"] >= 1 - 1e-8 else set()
    return {"status": "infeasible" if warnings else "local_interval_minimum",
            "energy_kwh": None if warnings else total, "rows": history,
            "warnings": warnings}


def schedule_all(segments: list[list[dict]], plant: dict) -> dict:
    preflight_warnings = [warning for segment in segments
                          for warning in minimum_on_warnings(segment, plant)]
    warnings_by_row = {warning["row"]: warning for warning in preflight_warnings}
    results = [schedule_segment(segment, plant, warnings_by_row) for segment in segments]
    warnings = [warning for result in results for warning in result["warnings"]]
    feasible = not warnings
    return {"status": "complete" if feasible else "infeasible", "segments": results,
            "warnings": warnings,
            "total_energy_kwh": sum(result["energy_kwh"] for result in results) if feasible else None}
