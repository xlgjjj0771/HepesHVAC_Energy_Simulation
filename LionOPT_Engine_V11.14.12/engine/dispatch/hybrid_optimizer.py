"""Per-interval MILP chiller dispatch followed by deterministic PSO setpoint search."""
from __future__ import annotations

import math
import random
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from engine.dispatch.flow_allocation import (enabled, bounded_split, cooling_machine, cw_branch_bounds,
                                             cw_total_interval, branch_fields, chiller_flow_bounds,
                                             pump_flow_limits)
from engine.models.power_models import WATER_FACTOR, chiller_cop, chiller_power, tower_min_approach_c
from engine.dispatch.optimize_utils import (_chilled_side, allocate_running_load, condenser_pump_operation,
                            condenser_tower_operation, cooling_groups, cooling_ceiling,
                            minimum_running_load, required_head, uses_two_eight, tower_bypass_fields)


def _pwl_points(ch, supply, hot, plant, segments=5):
    """Return feasible load/power points used by the MILP piecewise-linear surrogate."""
    qmin = max(ch["额定制冷量"] * ch["最小负荷率"] / 100,
               0 if uses_two_eight(plant) or plant["by_row"][24] == "是" or
               not plant.get("check_chiller_flow_limits", True) else
               WATER_FACTOR * plant["by_row"][14] * ch["蒸发器最小流量"])
    qmax = cooling_ceiling(ch, plant)
    inlet = (plant["by_row"][12] + plant["by_row"][13]) / 2
    qs = np.linspace(qmin, qmax, segments + 1)
    ps = []
    for q in qs:
        plr = q / ch["额定制冷量"]
        value = chiller_cop(ch, plr, supply, inlet, hot)
        if value is None:
            return None
        ps.append(q / value[0])
    return qs, np.asarray(ps)


def milp_dispatch(load, plant, supply, excluded=()):
    """MILP on/off + load allocation using a PLR-power piecewise-linear surrogate."""
    chillers = [d for d in plant["equipment"].values() if d["kind"] == "主机"]
    n = len(chillers)
    hot = (plant["by_row"][12] + plant["by_row"][13] +
           plant["by_row"][16] + plant["by_row"][17]) / 2
    curves = [_pwl_points(ch, supply, hot, plant) for ch in chillers]
    if any(curve is None for curve in curves):
        return None
    # Each active chiller selects exactly one segment. This also handles
    # nonconvex load-power curves without taking an invalid convex relaxation.
    offsets=[]; cursor=0; c=[]; lb=[]; ub=[]
    for qs, ps in curves:
        widths=np.diff(qs); slopes=np.diff(ps)/widths
        offsets.append((cursor, len(widths)))
        c.extend(slopes.tolist()); lb.extend([0.0]*len(widths)); ub.extend(widths.tolist())
        cursor += len(widths)
    b0=cursor
    for qs, ps in curves:
        c.extend(ps[:-1].tolist()); lb.extend([0.0]*(len(qs)-1)); ub.extend([1.0]*(len(qs)-1))
        cursor += len(qs)-1
    y0=cursor
    c.extend([1e-4]*n); lb.extend([0.0]*n); ub.extend([1.0]*n)
    for i, ch in enumerate(chillers):
        if ch["id"] in plant.get("required_devices", set()):
            lb[y0+i] = 1.0
    m=len(c); rows=[]; lo=[]; hi=[]
    # Sum q = sum(q_segment_start*b + z) must meet current load.
    row=[0.0]*m
    for i,(qs,_) in enumerate(curves):
        off,count=offsets[i]
        boff=b0+sum(offset[1] for offset in offsets[:i])
        for j in range(count):
            row[off+j]=1.0
            row[boff+j]=float(qs[j])
    rows.append(row); lo.append(load["load_kw"]); hi.append(np.inf)
    # Segment fill is bounded by its own binary; exactly one segment if on.
    for i,(qs,_) in enumerate(curves):
        off,count=offsets[i]
        boff=b0+sum(offset[1] for offset in offsets[:i])
        for j,width in enumerate(np.diff(qs)):
            row=[0.0]*m; row[off+j]=1.0; row[boff+j]=-float(width)
            rows.append(row); lo.append(-np.inf); hi.append(0.0)
        row=[0.0]*m
        for j in range(count): row[boff+j]=1.0
        row[y0+i]=-1.0
        rows.append(row); lo.append(0.0); hi.append(0.0)
    for active_ids in excluded:
        active_ids=set(active_ids); row=[0.0]*m
        for i,ch in enumerate(chillers): row[y0+i] = 1.0 if ch["id"] in active_ids else -1.0
        rows.append(row); lo.append(-np.inf); hi.append(len(active_ids)-1)
    res=milp(np.asarray(c), integrality=np.asarray([0]*b0+[1]*(m-b0)), bounds=Bounds(lb,ub),
             constraints=LinearConstraint(np.asarray(rows),np.asarray(lo),np.asarray(hi)),
             options={"time_limit":2.0})
    if not res.success or res.x is None: return None
    active=[]; loads=[]
    for i,ch in enumerate(chillers):
        if res.x[y0+i]>.5:
            qs,_=curves[i]; off,count=offsets[i]
            boff=b0+sum(offset[1] for offset in offsets[:i])
            q=float(sum(qs[j]*res.x[boff+j]+res.x[off+j] for j in range(count)))
            if q>1e-6: active.append(ch); loads.append(q)
    return active, loads

def _evaluate(load, plant, chillers, run_loads, chilled_template, position, *,
              condenser_state=None, method="milp_pso"):
    supply = float(position[0])
    rows = plant["by_row"]
    if condenser_state is None:
        flow, hot = map(float, position[1:3])
        unit_flows = None
        if enabled(plant) and (plant["topology"]["paired_cw_pump"] == "一对一配套" or
                               plant.get("active_mode") == "M5") and len(chillers) > 1:
            unit_flows = [flow, *map(float, position[3:])]
            flow = sum(unit_flows)
        machine = (cooling_machine(chillers, run_loads, supply, hot, flow, plant, unit_flows=unit_flows)
                   if enabled(plant) else chiller_power(chillers, run_loads, supply, hot, flow, (rows[12], rows[13])))
    else:
        machine = condenser_state
        flow, hot = machine["cw_total_flow_m3h"], machine["cw_hot_c"]
    if machine is None:
        return None
    total = sum(run_loads)
    chilled = dict(chilled_template)
    chilled["return_c"] = supply + total / (WATER_FACTOR * chilled["pump_flow_m3h"])
    chilled["terminal_return_c"] = supply + total / (WATER_FACTOR * chilled["branch_flow_m3h"])
    inlet = machine["cw_inlet_c"]
    if not rows[16]-1e-7 <= hot-inlet <= rows[17]+1e-7:
        return None
    if inlet-load["wet_bulb_c"] < tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"])-1e-7:
        return None
    head = required_head(flow, rows[21], rows[22], rows[23])
    best_aux = None
    pump_groups, tower_groups = cooling_groups(plant, chillers)
    for pg, plo, phi in pump_groups:
        if not plo-1e-7 <= flow <= phi+1e-7: continue
        cooling = condenser_pump_operation(pg, chillers, machine["cw_flows_m3h"], flow, head, plant)
        if cooling is None: continue
        for tg, tlo, thi in tower_groups:
            if flow < tlo-1e-7 or (rows.get(26) != "是" and flow > thi+1e-7): continue
            tower = condenser_tower_operation(tg, chillers, machine["cw_flows_m3h"], run_loads,
                                               machine["cop"], flow, machine["rejection_kw"],
                                               hot, load["wet_bulb_c"], plant, unit_hots=machine.get("cw_outlets_c"))
            if tower is None: continue
            p = cooling["power_kw"] + tower["power_kw"]
            if best_aux is None or p < best_aux[0]: best_aux=(p,cooling,tower)
    if best_aux is None: return None
    _, cooling, tower = best_aux
    powers={"chiller":machine["power_kw"],"chw_pump":chilled["power_kw"],
            "cw_pump":cooling["power_kw"],"tower_fan":tower["power_kw"]}
    duty=load["load_kw"]/total
    energy=sum(powers.values())*duty*load["hours"]
    return {**branch_fields(chilled, machine), "chillers":[c["id"] for c in chillers],"chiller_loads_kw":run_loads,
            "instantaneous_cooling_kw":total,"chiller_cop":machine["cop"],
            "chw_supply_c":supply,"chw_return_c":chilled["return_c"],
            "chw_terminal_return_c":chilled["terminal_return_c"],"cw_supply_c":inlet,"cw_return_c":hot,
            "chw_branch_flow_m3h":chilled["branch_flow_m3h"],"chw_pump_flow_m3h":chilled["pump_flow_m3h"],
            "chw_bypass_m3h":chilled["bypass_m3h"],"cw_flow_m3h":flow,**tower_bypass_fields(tower),"chw_pumps":chilled["devices"],
            "chiller_cw_flows_m3h":machine["cw_flows_m3h"],"cw_pumps":cooling["devices"],"towers":tower["devices"],
            "power_kw":powers,"duty":duty,"on_hours":duty*load["hours"],"running_energy_kwh":energy,
            "extrapolated":machine["extrapolated"],"flags":tower["flags"]+[method]+
            (["low_load_duty"] if duty < 1-1e-8 else [])}


def _pso_for_dispatch(load, plant, chillers, run_loads, particles=8, iterations=8):
    rows=plant["by_row"]
    supply0=(rows[10]+rows[11])/2
    # Bounds: CHW supply, common condenser flow, condenser outlet temperature.
    flow_low=max(sum(chiller_flow_bounds(c, plant, "cw")[0] for c in chillers), 1e-6)
    pump_ceiling = (sum(pump_flow_limits(p, plant)[1] for p in plant["equipment"].values()
                        if p["kind"] == "冷却水泵") if "equipment" in plant else float("inf"))
    flow_high=min(sum(chiller_flow_bounds(c, plant, "cw")[1] for c in chillers), pump_ceiling)
    dedicated = enabled(plant) and (plant["topology"]["paired_cw_pump"] == "一对一配套" or
                                    plant.get("active_mode") == "M5") and len(chillers) > 1
    if enabled(plant):
        interval = cw_total_interval(chillers, plant)
        if interval is None:
            return None
        flow_low, flow_high = interval
    bounds=[(min(rows[10],rows[11]),max(rows[10],rows[11])),(flow_low,flow_high),
            (rows[12]+rows[16],rows[13]+rows[17])]
    if dedicated:
        unit_bounds = cw_branch_bounds(chillers, plant)
        bounds[1] = unit_bounds[0]
        bounds.extend(unit_bounds[1:])
    seed=(int(load.get("row",0))*1000003 + int(round(load["load_kw"]*10))) & 0xffffffff
    rng=random.Random(seed)
    chilled_template=_chilled_side(chillers, load["load_kw"], supply0, plant, sum(run_loads), run_loads)
    if chilled_template is None: return None
    pos=[[rng.uniform(a,b) for a,b in bounds] for _ in range(particles)]
    pos[0]=[(a+b)/2 for a,b in bounds]
    pos[0][0]=supply0
    vel=[[0.0]*len(bounds) for _ in pos]; pbest=list(map(list,pos)); pscore=[math.inf]*particles
    gbest=None; gscore=math.inf; gmode=None
    evaluations=0
    total = sum(run_loads)
    minimum_inlet = max(rows[12], load["wet_bulb_c"] +
                        tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"]))

    def evaluate_position(position):
        nonlocal evaluations, gbest, gscore, gmode
        if plant.get("active_mode") == "M4":
            flow = position[1] + sum(position[3:]) if dedicated else position[1]
            # Rejection is at least the cooling load, even before adding compressor power.
            maximum_delta = min(rows[17], position[2] - minimum_inlet) + 1e-7
            if WATER_FACTOR * flow * maximum_delta + 1e-5 < total:
                return math.inf
        evaluations += 1
        mode = _evaluate(load, plant, chillers, run_loads, chilled_template, position)
        score = mode["running_energy_kwh"] if mode else math.inf
        if score < gscore:
            gscore, gbest, gmode = score, list(position), mode
        return score

    previous = plant.get("_m4_warm_start")
    warm_score = math.inf
    if (previous and set(previous["chillers"]) == {ch["id"] for ch in chillers}
            and (not dedicated or previous.get("chiller_cw_flows_m3h"))):
        supply, hot = previous["chw_supply_c"], previous["cw_return_c"]
        if dedicated:
            prior_flows = dict(zip(previous["chillers"], previous["chiller_cw_flows_m3h"]))
            flows = [prior_flows[ch["id"]] for ch in chillers]
            warm = [supply, flows[0], hot, *flows[1:]]
        else:
            warm = [supply, previous["cw_flow_m3h"], hot]
        if all(low <= value <= high for value, (low, high) in zip(warm, bounds)):
            warm_score = evaluate_position(warm)

    flow_grid = np.linspace(flow_low, flow_high, 15)
    hot_grid = np.linspace(bounds[2][0], bounds[2][1], 15)

    def scan_grid(indices, skip_coarse=False):
        for i in indices:
            flow = float(flow_grid[i])
            flows = [flow]
            if dedicated:
                flows = bounded_split(flow, [flow*q/total for q in run_loads], unit_bounds)
                if flows is None:
                    continue
            for j in indices:
                if skip_coarse and i % 2 == j % 2 == 0:
                    continue
                evaluate_position([supply0, flows[0], float(hot_grid[j]), *flows[1:]])

    if math.isfinite(warm_score):
        scan_grid(range(0, 15, 2))
        # A materially better coarse seed warrants the finer grid before PSO.
        if gscore < warm_score * 0.995:
            scan_grid(range(15), skip_coarse=True)
    else:
        scan_grid(range(15))
    for _ in range(iterations):
        for i,x in enumerate(pos):
            score=evaluate_position(x)
            if score<pscore[i]: pscore[i]=score; pbest[i]=list(x)
        if gbest is None:
            # Re-seed until a feasible particle appears.
            pos=[[rng.uniform(a,b) for a,b in bounds] for _ in range(particles)]
            continue
        for i in range(particles):
            for d,(a,b) in enumerate(bounds):
                vel[i][d]=.55*vel[i][d]+1.35*rng.random()*(pbest[i][d]-pos[i][d])+1.35*rng.random()*(gbest[d]-pos[i][d])
                pos[i][d]=min(b,max(a,pos[i][d]+vel[i][d]))
    # Exact-model local load correction inside the already selected active group.
    # It preserves total cooling and only transfers a small amount between active chillers.
    corrections=0
    if gbest is not None and len(chillers) > 1:
        total=sum(run_loads)
        for i in range(len(chillers)):
            for j in range(i+1,len(chillers)):
                qi,qj=run_loads[i],run_loads[j]
                imin=chillers[i]["额定制冷量"]*chillers[i]["最小负荷率"]/100
                imax=chillers[i]["额定制冷量"]*chillers[i]["最大负荷率"]/100
                jmin=chillers[j]["额定制冷量"]*chillers[j]["最小负荷率"]/100
                jmax=chillers[j]["额定制冷量"]*chillers[j]["最大负荷率"]/100
                neg=min(qi-imin,jmax-qj); pos=min(imax-qi,qj-jmin)
                for delta in (-.5*neg,.5*pos):
                    if abs(delta)<1e-6: continue
                    trial=list(run_loads); trial[i]+=delta; trial[j]-=delta
                    chilled_trial=_chilled_side(chillers,load["load_kw"],gbest[0],plant,total,trial)
                    if chilled_trial is None: continue
                    mode=_evaluate(load,plant,chillers,trial,chilled_trial,gbest); evaluations+=1; corrections+=1
                    if mode and mode["running_energy_kwh"]<gscore:
                        gscore=mode["running_energy_kwh"]; gmode=mode
    stats=plant.setdefault("hybrid_statistics",{"milp_calls":0,"pso_evaluations":0,"pso_feasible":0})
    stats["pso_evaluations"]+=evaluations
    stats.setdefault("load_corrections",0); stats["load_corrections"]+=corrections
    if gmode: stats["pso_feasible"]+=1
    return gmode


def _hybrid_attempts(load, plant, limit, particles, iterations):
    if load["load_kw"] <= 0:
        return
    rows = plant["by_row"]
    supply = (rows[10] + rows[11]) / 2
    excluded = []
    stats = plant.setdefault("hybrid_statistics", {"milp_calls": 0, "pso_evaluations": 0, "pso_feasible": 0})
    for _ in range(limit):
        stats["milp_calls"] += 1
        dispatch = milp_dispatch(load, plant, supply, excluded)
        if dispatch is None:
            break
        chillers, loads = dispatch
        ids = tuple(ch["id"] for ch in chillers)
        excluded.append(ids)
        yield _pso_for_dispatch(load, plant, chillers, loads, particles, iterations)


def hybrid_group_mode(load, plant, active_ids, particles=8, iterations=8):
    """Evaluate one explicitly requested active group, used to preserve previous-state continuity."""
    chillers=[plant["equipment"][i] for i in active_ids if i in plant["equipment"]]
    if not chillers or any(ch["kind"] != "主机" for ch in chillers): return None
    total=minimum_running_load(chillers, load["load_kw"], plant)
    if "_start_states" in plant:
        from engine.dispatch.control_strategies import start_delay
        delay=start_delay(plant["_start_states"],
                          {i for i,d in plant["equipment"].items() if d["kind"]=="主机"},
                          plant["by_row"][31],active_ids,load["hours"])
        if delay is None: return None
        total=max(total,load["load_kw"]*load["hours"]/(load["hours"]-delay))
    if not math.isfinite(total): return None
    run_loads=allocate_running_load(chillers,total)
    if enabled(plant) and run_loads is not None and any(
            q < ch["额定制冷量"]*ch["最小负荷率"]/100-1e-7 for ch,q in zip(chillers,run_loads)):
        from engine.dispatch.control_strategies import bounded_loads
        run_loads=bounded_loads(chillers,total)
    if run_loads is None: return None
    return _pso_for_dispatch(load,plant,chillers,run_loads,particles,iterations)


def hybrid_mode(load, plant, particles=8, iterations=8):
    limit = min(6, 2 ** sum(d["kind"] == "主机" for d in plant["equipment"].values()) - 1)
    for mode in _hybrid_attempts(load, plant, limit, particles, iterations):
        if mode is not None:
            return mode
    return None

def hybrid_modes(load, plant, top_k=3, particles=8, iterations=8):
    """Return up to Top-K exact-model-feasible MILP candidates for schedule/startup comparison."""
    result={}
    limit=min(2 ** sum(d["kind"] == "主机" for d in plant["equipment"].values()) - 1, max(top_k*3, top_k))
    for mode in _hybrid_attempts(load, plant, limit, particles, iterations):
        if mode is not None:
            result[tuple(mode["chillers"])]=mode
            if len(result)>=top_k: break
    return result
