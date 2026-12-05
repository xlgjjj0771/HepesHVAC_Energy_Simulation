"""Topology-aware branch water allocation; cooling allocation remains independent."""

from math import isfinite
from functools import lru_cache

from engine.io.config import tower_ids
from engine.models.power_models import WATER_FACTOR, chiller_cop
from engine.models.pump_lookup import curve_flow_range, feasible_flow_limits, flow_limits, solve_pump


def enabled(plant):
    return plant.get("active_mode") in {"M2", "M3", "M4", "M5"}


def note_failure(plant, code):
    """Record one failed stage of the running candidate search, then return None."""
    sink = plant.get("_diagnosis")
    if sink is not None and code not in sink:
        sink.append(code)
    return None


def pump_checks_enabled(plant):
    """Whether pump flow limits remain feasibility gates (1类计算 skips them)."""
    cached = plant.get("_pump_checks_enabled")
    if cached is not None:
        return cached
    profile = plant.get("_calculation_profile")
    if profile is not None:
        result = bool(profile.get("pump_checks", True))
    else:
        grades = [
            str(device.get("model_grade", "A")).upper()
            for device in plant.get("equipment", {}).values()
            if device.get("kind") == "主机" and device.get("备用设备") != "是"
        ]
        # Legacy/unit-test plants without a grade stay strict.
        result = not grades or not all(grade == "A" for grade in grades)
    plant["_pump_checks_enabled"] = result
    return result


def pump_flow_limits(device, plant):
    """Configured pump flow interval, or the curve's own usable span when unchecked."""
    return flow_limits(device) if pump_checks_enabled(plant) else curve_flow_range(device)


def tower_constraints_enabled(plant):
    """Whether tower water/capacity/frequency limits remain feasibility gates."""
    profile = plant.get("_calculation_profile")
    if profile is not None:
        return bool(profile.get("tower_checks", True))
    grades = [
        str(device.get("model_grade", "A")).upper()
        for device in plant.get("equipment", {}).values()
        if device.get("kind") == "主机" and device.get("备用设备") != "是"
    ]
    # Keep legacy/unit-test plants strict when no active chiller grade exists.
    return not grades or all(grade == "C" for grade in grades)


def chiller_flow_bounds(chiller, plant, side):
    if not plant.get("check_chiller_flow_limits", True):
        kind = "冷冻水泵" if side == "chw" else "冷却水泵"
        return 0., sum(pump_flow_limits(d, plant)[1] for d in plant["equipment"].values() if d["kind"] == kind)
    prefix = "蒸发器" if side == "chw" else "冷凝器"
    return chiller[f"{prefix}最小流量"], chiller[f"{prefix}最大流量"]


def header_chillers(chillers, plant, connection):
    # M0/M1 split header water over every chiller; M1A stops water at off units.
    if plant.get("active_mode") in {"M0", "M1"} and plant["topology"][connection] == "公共母管自由组合":
        return [d for d in plant.get("header_equipment", plant["equipment"]).values() if d["kind"] == "主机"]
    return chillers


def proportional_interval(weights, bounds):
    """Intersect each branch interval after mapping it to total flow."""
    total = sum(weights)
    if total <= 0 or any(w <= 0 for w in weights):
        return None
    low = max(lo * total / w for w, (lo, hi) in zip(weights, bounds))
    high = min(hi * total / w for w, (lo, hi) in zip(weights, bounds))
    return (low, high) if low <= high + 1e-7 else None


def tower_flow_interval(group, allocation_key="rated_rejection_kw", check_water_distribution=True):
    if not check_water_distribution:
        return 0., float("inf")
    return proportional_interval(
        [tower[allocation_key] for tower in group],
        [(tower["rated_water_m3h"] * tower["最低布水量比例"] / 100,
          tower["rated_water_m3h"] * tower["最高布水量比例"] / 100) for tower in group])


def bounded_split(total, preferred, bounds):
    """Project a preferred allocation onto independent bounds and sum(flow)=total."""
    result = _bounded_split(total, tuple(preferred), tuple(tuple(b) for b in bounds))
    return list(result) if result is not None else None


@lru_cache(maxsize=8192)
def _bounded_split(total, preferred, bounds):
    if any(lo > hi for lo, hi in bounds) or not sum(b[0] for b in bounds)-1e-7 <= total <= sum(b[1] for b in bounds)+1e-7:
        return None
    if len(bounds) == 1:
        return (total,)
    a = min(lo-p for p, (lo, hi) in zip(preferred, bounds))
    b = max(hi-p for p, (lo, hi) in zip(preferred, bounds))
    for _ in range(45):
        mid = (a+b)/2
        values = [min(hi, max(lo, p+mid)) for p, (lo, hi) in zip(preferred, bounds)]
        if sum(values) < total:
            a = mid
        else:
            b = mid
    return tuple(values)


def cw_branch_bounds(chillers, plant, head=None):
    bounds = []
    dedicated = plant["topology"]["paired_cw_pump"] == "一对一配套"
    for ch in chillers:
        lo, hi = chiller_flow_bounds(ch, plant, "cw")
        if dedicated:
            pump = plant["equipment"][ch["paired_cw_pump"]]
            limits = (feasible_flow_limits(pump, head, pump_checks_enabled(plant))
                      if head is not None else pump_flow_limits(pump, plant))
            if limits is None:
                return None
            lo, hi = max(lo, limits[0]), min(hi, limits[1])
        if (plant["topology"]["paired_tower"] == "一对一配套"
                and plant["by_row"].get(26) != "是"
                and tower_constraints_enabled(plant)):
            intervals = [tower_flow_interval([plant["equipment"][i]]) for i in tower_ids(ch["paired_tower"])]
            if not intervals:
                return None
            # Envelope of possible tower subsets. The selected group's exact
            # proportional limits are checked during tower dispatch.
            lo = max(lo, min(bounds[0] for bounds in intervals))
            hi = min(hi, sum(bounds[1] for bounds in intervals))
        if lo > hi+1e-7:
            return None
        bounds.append((lo, hi))
    return bounds


def cw_total_interval(chillers, plant):
    bounds = cw_branch_bounds(chillers, plant)
    if bounds is None:
        return None
    if plant["topology"]["paired_cw_pump"] == "公共母管自由组合":
        if plant.get("active_mode") == "M5":
            return sum(b[0] for b in bounds), sum(b[1] for b in bounds)
        participants = header_chillers(chillers, plant, "paired_cw_pump")
        active_bounds = {ch["id"]: bound for ch, bound in zip(chillers, bounds)}
        bounds = [active_bounds.get(ch["id"], (0., chiller_flow_bounds(ch, plant, "cw")[1]))
                  for ch in participants]
        interval = proportional_interval([ch["额定制冷量"] for ch in participants], bounds)
    else:
        interval = sum(b[0] for b in bounds), sum(b[1] for b in bounds)
    if interval is None:
        return None
    pump_ceiling = sum(pump_flow_limits(d, plant)[1] for d in plant["equipment"].values() if d["kind"] == "冷却水泵")
    upper = min(interval[1], pump_ceiling)
    return (interval[0], upper) if interval[0] <= upper + 1e-7 else None


def cw_flow_candidates(chillers, loads, total, plant):
    """Small independent branch scaffold for the retained M4 grid entrance."""
    yield None
    if len(chillers) < 2 or (plant["topology"]["paired_cw_pump"] != "一对一配套"
                             and plant.get("active_mode") != "M5"):
        return
    from engine.dispatch.optimize_utils import required_head
    rows = plant["by_row"]
    bounds = cw_branch_bounds(chillers, plant, required_head(total, rows[21], rows[22], rows[23]))
    if bounds is None:
        return
    base = bounded_split(total, [total*q/sum(loads) for q in loads], bounds)
    if base is None:
        return
    for i in range(len(base)):
        for j in range(i+1,len(base)):
            pair = base[i]+base[j]
            lo, hi = max(bounds[i][0],pair-bounds[j][1]), min(bounds[i][1],pair-bounds[j][0])
            for k in range(3):
                trial = base.copy()
                trial[i],trial[j] = lo+(hi-lo)*k/2, pair-lo-(hi-lo)*k/2
                yield trial


def cooling_machine(chillers, loads, supply, hot, total_flow, plant,
                    inlet=None, target_delta=None, unit_flows=None):
    """Solve per-chiller COP/heat balance and the mixed return temperature.

    Fixed modes supply inlet + target mixed delta; M4 supplies mixed hot + flows.
    M0/M1 headers include off chillers; M1A and other modes include the running group.
    Dedicated pumps can supply independently bounded branch flows.
    """
    from engine.dispatch.optimize_utils import required_head
    rows = plant["by_row"]
    fixed = inlet is not None
    hots = [hot]*len(chillers)
    shared = plant["topology"]["paired_cw_pump"] == "公共母管自由组合"
    rated = [ch["额定制冷量"] for ch in chillers]
    participants = header_chillers(chillers, plant, "paired_cw_pump")
    rated_total = sum(ch["额定制冷量"] for ch in participants)
    interval = cw_total_interval(chillers, plant)
    if interval is None or (not fixed and not interval[0]-1e-7 <= total_flow <= interval[1]+1e-7):
        return note_failure(plant, "CW_FLOW_OUT_OF_BOUNDS")
    for _ in range(40):
        values = [chiller_cop(ch, q/ch["额定制冷量"], supply, inlet or 0, t)
                  for ch, q, t in zip(chillers, loads, hots)]
        if any(v is None for v in values):
            return note_failure(plant, "CHILLER_COP_NOT_COMPUTABLE")
        heats = [q*(1+1/v[0]) for q, v in zip(loads, values)]
        if fixed:
            total_flow = sum(heats)/(WATER_FACTOR*target_delta)
        if not interval[0]-1e-7 <= total_flow <= interval[1]+1e-7:
            return note_failure(plant, "CW_FLOW_OUT_OF_BOUNDS")
        bounds = cw_branch_bounds(chillers, plant, required_head(total_flow, rows[21], rows[22], rows[23]))
        if bounds is None:
            return note_failure(plant, "CW_BRANCH_FLOW_OUT_OF_BOUNDS")
        if shared and plant.get("active_mode") == "M5" and unit_flows is not None:
            flows = list(unit_flows)
        elif shared:
            flows = [total_flow*w/rated_total for w in rated]
        elif unit_flows is not None:
            flows = list(unit_flows)
        else:
            flows = bounded_split(total_flow, [total_flow*h/sum(heats) for h in heats], bounds)
        if flows is None or (unit_flows is not None and abs(sum(flows)-total_flow)>1e-5) or any(
                not lo-1e-7 <= f <= hi+1e-7 for f, (lo, hi) in zip(flows, bounds)):
            return note_failure(plant, "CW_BRANCH_FLOW_OUT_OF_BOUNDS")
        actual_inlet = inlet if fixed else hot-sum(heats)/(WATER_FACTOR*total_flow)
        next_hots = [actual_inlet+h/(WATER_FACTOR*f) for h, f in zip(heats, flows)]
        error = max(abs(a-b) for a, b in zip(hots, next_hots))
        hots = next_hots
        if error < 1e-8:
            break
    else:
        return note_failure(plant, "CW_THERMAL_NOT_CONVERGED")
    if not rows[12]-1e-7 <= actual_inlet <= rows[13]+1e-7:
        return note_failure(plant, "CW_INLET_OUT_OF_BOUNDS")
    minimum_delta = 0. if plant.get("active_mode") in {"M0", "M1", "M1A"} else rows[16]
    if any(not minimum_delta-1e-7 <= t-actual_inlet <= rows[17]+1e-7 for t in hots):
        return note_failure(plant, "CW_BRANCH_DELTA_OUT_OF_BOUNDS")
    # Re-evaluate at the actual branch outlet, rather than the mixed return.
    values = [chiller_cop(ch, q/ch["额定制冷量"], supply, actual_inlet, t)
              for ch, q, t in zip(chillers, loads, hots)]
    if any(v is None for v in values):
        return note_failure(plant, "CHILLER_COP_NOT_COMPUTABLE")
    powers = [q/v[0] for q, v in zip(loads, values)]
    if any(abs(WATER_FACTOR*f*(t-actual_inlet)-q-p)>1e-5
           for f, t, q, p in zip(flows, hots, loads, powers)):
        return note_failure(plant, "CW_HEAT_BALANCE_UNMET")
    header_fields = {}
    if shared and plant.get("active_mode") in {"M0", "M1", "M1A"}:
        outlets = {ch["id"]: t for ch, t in zip(chillers, hots)}
        header_fields = {"chiller_header_flows": {
            ch["id"]: {"cw_flow_m3h": total_flow*ch["额定制冷量"]/rated_total,
                        "cw_outlet_c": outlets.get(ch["id"], actual_inlet)} for ch in participants}}
    return {**header_fields, "cw_total_flow_m3h": total_flow,
            "power_kw": sum(powers), "cop": [v[0] for v in values],
            "cw_inlet_c": actual_inlet, "cw_flows_m3h": flows, "cw_outlets_c": hots,
            "cw_hot_c": actual_inlet+sum(heats)/(WATER_FACTOR*total_flow),
            "rejection_kw": sum(loads)+sum(powers), "extrapolated": any(v[1] for v in values),
            "model_estimate": any(ch["power_model"].uses_estimator(supply, t, q/ch["额定制冷量"])
                                  for ch, q, t in zip(chillers, loads, hots)),
            "plr_extrapolated": any(q/ch["额定制冷量"]>max(ch["plr_axis"])+1e-8 for ch,q in zip(chillers,loads))}


def chilled_operation(chillers, loads, effective_total, pumped_total, pumps, plant):
    """Apply independent dedicated flows or a single rated-capacity header split."""
    from engine.dispatch.optimize_utils import cooling_bank, required_head, uses_two_eight
    rows = plant["by_row"]
    if not all(isfinite(v) and v > 0 for v in (effective_total, pumped_total)):
        return None
    if pumped_total < effective_total - 1e-7 or (rows[24] != "是" and pumped_total > effective_total + 1e-7):
        return None
    head = required_head(pumped_total, rows[18], rows[19], 1000*rows[20]/(rows[33]*9.80665))
    ebounds = [(0., chiller_flow_bounds(ch, plant, "chw")[1]) if uses_two_eight(plant) else
               (q/(WATER_FACTOR*rows[15]), q/(WATER_FACTOR*rows[14])) for ch,q in zip(chillers,loads)]
    if plant["topology"]["paired_pump"] == "公共母管自由组合":
        participants = header_chillers(chillers, plant, "paired_pump")
        rated_total = sum(ch["额定制冷量"] for ch in participants)
        weights = [ch["额定制冷量"] for ch in chillers]
        m5 = plant.get("active_mode") == "M5"
        effective = (bounded_split(effective_total, [effective_total*w/rated_total for w in weights],
                                   ebounds) if m5 else [effective_total*w/rated_total for w in weights])
        pumped_bounds = [chiller_flow_bounds(ch, plant, "chw") for ch in chillers]
        pumped = (bounded_split(pumped_total, [pumped_total*w/rated_total for w in weights],
                                [(max(lo, e), hi) for (lo, hi), e in zip(pumped_bounds, effective)])
                  if m5 and effective is not None else
                  [pumped_total*w/rated_total for w in weights])
        if effective is None or pumped is None:
            return None
        if any(not lo-1e-7 <= f <= hi+1e-7 for f,(lo,hi) in zip(effective,ebounds)) or any(
                not lo-1e-7 <= f <= hi+1e-7 for f,(lo,hi) in zip(pumped,pumped_bounds)):
            return None
        if not m5 and any(pumped_total*ch["额定制冷量"]/rated_total > chiller_flow_bounds(ch, plant, "chw")[1]+1e-7 for ch in participants):
            return None
        operation = cooling_bank(pumps, pumped_total, head, plant)
        if operation is not None and m5:
            # Keep total head/flow and bank power, but search independent
            # evaporator branches subject to branch bypass and heat balance.
            for i in range(len(chillers)):
                for j in range(i+1, len(chillers)):
                    pair = pumped[i]+pumped[j]
                    lo = max(pumped_bounds[i][0], effective[i], pair-pumped_bounds[j][1])
                    hi = min(pumped_bounds[i][1], pair-max(pumped_bounds[j][0], effective[j]))
                    if lo <= hi:
                        pumped[i], pumped[j] = (lo+hi)/2, pair-(lo+hi)/2
        if operation is not None and plant.get("active_mode") in {"M0", "M1", "M1A"}:
            operation = {**operation, "chiller_header_flows": {
                ch["id"]: {"chw_flow_m3h": pumped_total*ch["额定制冷量"]/rated_total,
                            "chw_effective_flow_m3h": effective_total*ch["额定制冷量"]/rated_total}
                for ch in participants}}
    else:
        effective_bounds = ebounds
        pump_checks = pump_checks_enabled(plant)
        devices = [plant["equipment"][ch["paired_pump"]] for ch in chillers]
        bounds = []
        for ch, pump, (elo,ehi) in zip(chillers, devices, ebounds):
            limits = feasible_flow_limits(pump,head,pump_checks)
            if limits is None:
                return None
            ch_low, ch_high = chiller_flow_bounds(ch, plant, "chw")
            bounds.append((max(ch_low,limits[0],elo), min(ch_high,limits[1])))
        pumped = bounded_split(pumped_total,[pumped_total*q/sum(loads) for q in loads],bounds)
        if pumped is None:
            return None
        # The bypass is a total supply/return connection; distribute effective
        # branch flows independently while keeping each branch bypass nonnegative.
        ebounds = [(lo,min(hi,p)) for p,(lo,hi) in zip(pumped,ebounds)]
        effective = bounded_split(effective_total,[effective_total*q/sum(loads) for q in loads],ebounds)
        if effective is None:
            return None
        points = [solve_pump(p,f,head,pump_checks) for p,f in zip(devices,pumped)]
        if any(p is None for p in points):
            return None
        # Reuse the existing pump-bank pairwise search, with chiller and bypass
        # limits included. Cooling loads never change during these flow moves.
        for i in range(len(pumped)):
            for j in range(i+1,len(pumped)):
                pair = pumped[i]+pumped[j]
                lo, hi = max(bounds[i][0],pair-bounds[j][1]), min(bounds[i][1],pair-bounds[j][0])
                for k in range(5):
                    trial = pumped.copy()
                    trial[i], trial[j] = lo+(hi-lo)*k/4, pair-lo-(hi-lo)*k/4
                    ebox = [(e[0],min(e[1],f)) for f,e in zip(trial,effective_bounds)]
                    eff = bounded_split(effective_total,effective,ebox)
                    if eff is None:
                        continue
                    pi,pj = (solve_pump(devices[i],trial[i],head,pump_checks),
                             solve_pump(devices[j],trial[j],head,pump_checks))
                    if pi and pj and pi["power_kw"]+pj["power_kw"] < points[i]["power_kw"]+points[j]["power_kw"]:
                        pumped,effective,points[i],points[j] = trial,eff,pi,pj
        operation = {"power_kw":sum(p["power_kw"] for p in points),
                     "devices":{d["id"]:p for d,p in zip(devices,points)}}
    return None if operation is None else {**operation,"chiller_chw_flows_m3h":pumped,
                                           "chiller_chw_effective_flows_m3h":effective}


def branch_fields(chilled, machine):
    result = {key:value for source in (chilled,machine) for key,value in source.items()
              if key in {"chiller_chw_flows_m3h","chiller_chw_effective_flows_m3h","cw_outlets_c"}}
    headers = {}
    for source in (chilled, machine):
        for identifier, fields in source.get("chiller_header_flows", {}).items():
            headers.setdefault(identifier, {}).update(fields)
    if headers:
        result["chiller_header_flows"] = headers
    return result
