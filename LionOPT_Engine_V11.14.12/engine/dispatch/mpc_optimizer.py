"""Bounded receding-horizon dispatch for M5 using the existing M4 plant physics."""

from math import inf

from engine.dispatch.chiller_scheduling import startup_full_power_kw, startup_multiplier
from engine.dispatch.flow_allocation import cw_total_interval
from engine.dispatch.lionopt_optimizer import _chilled_side, _estimated_energy, _optimize_group
from engine.dispatch.optimize_utils import (cooling_groups, minimum_running_load,
                                            supply_temperature_rule_cap, subsets)
from engine.models.power_models import tower_min_approach_c

HORIZON_HOURS = 4.0
MAX_GROUPS = 4
BEAM_WIDTH = 4


def window(segment, index, hours=HORIZON_HOURS):
    """Use actual durations and stop at the end of a continuous load segment."""
    result, elapsed = [], 0.0
    for load in segment[index:]:
        if result and elapsed + load["hours"] > hours + 1e-8:
            break
        result.append(load)
        elapsed += load["hours"]
    return result


def _state_key(states, chiller_ids, minimum_on, minimum_off):
    # Auxiliary state does not constrain future operation. Chiller clocks saturate
    # once their respective minimum is met; the full state remains on each node.
    return tuple((key, states[key]["on"],
                  round(min(states[key]["on_hours"], minimum_on), 8),
                  round(min(states[key]["off_hours"], minimum_off), 8))
                 for key in sorted(chiller_ids))


class MPCPlanner:
    def __init__(self, plant):
        self.plant = plant
        self.cache = {}  # scoped to this configured plant and this simulation
        self.chilled_cache = {}
        self.chilled_hits = 0
        self.evaluation_cache = {}
        self.evaluation_hits = 0
        self.windows = self.evaluations = self.hits = 0
        self.chillers = {key: item for key, item in plant["equipment"].items()
                         if item["kind"] == "主机"}

    def _candidate(self, load, state, group_ids):
        from engine.dispatch.control_strategies import (constrained_plant,
                                                         overload_search_plant, overload_setpoints,
                                                         start_delay, transition, OVERLOAD_SUPPLY_LIMIT_C)

        rows = self.plant["by_row"]
        delay = start_delay(state, self.chillers, rows[31], group_ids, load["hours"])
        if delay is None:
            return None
        key = (load["row"], load["time"], load["hours"], load["load_kw"],
               load["wet_bulb_c"], group_ids, round(delay, 8),
               tuple(sorted(cid for cid in self.chillers if state[cid]["on"])))
        if key in self.cache:
            self.hits += 1
            return self.cache[key]
        self.evaluations += 1
        search = constrained_plant(self.plant, state, load)
        setpoints = overload_setpoints(load, self.plant)
        if setpoints and setpoints["overload_supply_c"] > OVERLOAD_SUPPLY_LIMIT_C + 1e-7:
            return None
        if setpoints:
            search = overload_search_plant(search, "M4", setpoints)
        group = [search["equipment"].get(cid) for cid in group_ids]
        required = {cid for cid in search["required_devices"] if cid in self.chillers}
        candidate = None
        if all(group) and required <= set(group_ids):
            if all(any(d["kind"] == kind for d in search["equipment"].values())
                   for kind in ("冷冻水泵", "冷却水泵", "冷却塔")):
                candidate = self._operating_point(load, state, search, group, delay)
        if candidate is not None and setpoints:
            candidate = {**candidate, "overload_factor": setpoints["overload_factor"]}
        if candidate is not None and transition(state, candidate, load, rows[30], rows[31],
                                                self.chillers, self.plant) is None:
            candidate = None
        self.cache[key] = candidate
        return candidate

    def _operating_point(self, load, state, search, group, delay):
        from engine.dispatch.control_strategies import bounded_loads

        rows = search["by_row"]
        total = max(minimum_running_load(group, load["load_kw"], search),
                    load["load_kw"] * load["hours"] / (load["hours"] - delay))
        if total == inf or total * rows[30] > load["load_kw"] * load["hours"] + 1e-7:
            return None
        loads = bounded_loads(group, total)
        if loads is None or cw_total_interval(group, search) is None:
            return None
        lower = max(rows[10], *(ch["model_runtime_bounds"]["t1_c"][0] for ch in group))
        upper = min(rows[11], *(ch["model_runtime_bounds"]["t1_c"][1] for ch in group))
        inlet = max(rows[12], load["wet_bulb_c"] +
                    tower_min_approach_c(load["wet_bulb_c"], search["tower_capacity_ratio"]))
        if lower > upper or inlet > rows[13]:
            return None
        # Same load-based reset cap as M4, computed on the same constrained plant.
        upper = max(min(upper, supply_temperature_rule_cap(load["load_kw"], search,
                                                           load["wet_bulb_c"])), lower)
        pumps, towers = cooling_groups(search, group)
        if not pumps or not towers:
            return None
        current = {cid for cid in self.chillers if state[cid]["on"]}
        return _optimize_group(load, search, group, loads, (lower, upper), inlet, current, None,
                               self._chilled_side, self._evaluation)

    def _chilled_side(self, load, group, supply, plant, total, loads):
        key = (load["row"], load["time"], load["hours"], load["load_kw"], supply,
               tuple(ch["id"] for ch in group), total, tuple(loads),
               tuple(sorted(plant.get("required_devices", ()))),
               tuple(sorted(plant["equipment"])))
        if key in self.chilled_cache:
            self.chilled_hits += 1
            return self.chilled_cache[key]
        result = _chilled_side(group, load["load_kw"], supply, plant, total, loads)
        self.chilled_cache[key] = result
        return result

    def _evaluation(self, load, plant, group, loads, point, calculate):
        key = (load["row"], load["time"], load["hours"], load["load_kw"], load["wet_bulb_c"],
               tuple(ch["id"] for ch in group), tuple(loads), point,
               tuple(sorted(plant.get("required_devices", ()))),
               tuple(sorted(plant["equipment"])))
        if key in self.evaluation_cache:
            self.evaluation_hits += 1
            return self.evaluation_cache[key]
        result = calculate()
        self.evaluation_cache[key] = result
        return result

    def _options(self, load, state):
        from engine.dispatch.control_strategies import (bounded_loads, constrained_plant, overload_search_plant,
                                                         overload_setpoints, start_delay, transition,
                                                         OVERLOAD_SUPPLY_LIMIT_C)

        rows = self.plant["by_row"]
        if load["load_kw"] <= 0:
            off = {"chillers": [], "duty": 0.0,
                   "power_kw": {k: 0.0 for k in ("chiller", "chw_pump", "cw_pump", "tower_fan")},
                   "running_energy_kwh": 0.0, "chw_branch_flow_m3h": 0.0,
                   "chw_pump_flow_m3h": 0.0, "chw_bypass_m3h": 0.0,
                   "flags": [], "chw_pumps": {}, "cw_pumps": {}, "towers": {}}
            return [off] if transition(state, off, load, rows[30], rows[31], self.chillers, self.plant) else []
        search = constrained_plant(self.plant, state, load)
        setpoints = overload_setpoints(load, self.plant)
        if setpoints and setpoints["overload_supply_c"] > OVERLOAD_SUPPLY_LIMIT_C + 1e-7:
            return []
        if setpoints:
            search = overload_search_plant(search, "M4", setpoints)
        available = [d for d in search["equipment"].values() if d["kind"] == "主机"]
        current = {cid for cid in self.chillers if state[cid]["on"]}
        required = search["required_devices"] & self.chillers.keys()
        inlet = max(rows[12], load["wet_bulb_c"] +
                    tower_min_approach_c(load["wet_bulb_c"], search["tower_capacity_ratio"]))
        rule_cap = supply_temperature_rule_cap(load["load_kw"], search, load["wet_bulb_c"])
        ranked = []
        if inlet <= rows[13]:
            for group in subsets(available):
                ids = tuple(sorted(d["id"] for d in group))
                if not required <= set(ids) or start_delay(state, self.chillers, rows[31], ids, load["hours"]) is None:
                    continue
                total = max(minimum_running_load(group, load["load_kw"], search), load["load_kw"])
                loads = bounded_loads(group, total) if total < inf else None
                pumps, towers = cooling_groups(search, group)
                if loads is None or not pumps or not towers or cw_total_interval(group, search) is None:
                    continue
                supply_min = max(search["by_row"][10], *(ch["model_runtime_bounds"]["t1_c"][0] for ch in group))
                supply_max = min(search["by_row"][11], *(ch["model_runtime_bounds"]["t1_c"][1] for ch in group))
                if supply_min > supply_max:
                    continue
                supply = max(min(supply_max, rule_cap), supply_min)
                score = _estimated_energy(load, search, group, loads, towers, supply, inlet, current)
                ranked.append((score, ids))
        ranked.sort()
        selected = [ids for _, ids in ranked[:MAX_GROUPS]]
        running = tuple(sorted(current))
        if running in (ids for _, ids in ranked) and running not in selected:
            selected.append(running)
        options = [self._candidate(load, state, ids) for ids in selected]
        # If the cheap ranking missed feasibility, scan remaining groups until
        # a first valid option is found; the resulting search is still bounded.
        if not any(options):
            for _, ids in ranked[MAX_GROUPS:]:
                candidate = self._candidate(load, state, ids)
                if candidate is not None:
                    options.append(candidate)
                    break
        # M5 also evaluates the explicitly permitted M3 large-chiller duty fallback.
        from engine.dispatch.control_strategies import strategy_candidates
        try:
            inherited = strategy_candidates(load, self.plant, state, "M3", "grid")
        except (KeyError, TypeError, ValueError):
            inherited = []
        options.extend({**candidate, "flags": [
            *candidate.get("flags", []), "m4_m5_inherited_m3_large_chiller_duty"]}
                       for candidate in inherited
                       if candidate.get("duty", 1.) < 1. - 1e-8 and
                       candidate.get("instantaneous_cooling_kw", 0.) > load["load_kw"] + 1e-7)
        return [candidate for candidate in options if candidate is not None]

    def decide(self, segment, index, states):
        from engine.dispatch.control_strategies import carry_forward_states, transition

        self.windows += 1
        rows = self.plant["by_row"]
        # A node contains the full state for event calculation and a first action.
        beam = [(0, 0.0, states, None)]
        for step, load in enumerate(window(segment, index)):
            next_nodes = {}
            for missed, energy, state, first in beam:
                options = self._options(load, state)
                if not options:
                    # Preserve existing infeasible-period state semantics, while
                    # preferring any sequence that serves the future load.
                    options = [None]
                for candidate in options:
                    if candidate is None:
                        after = carry_forward_states(state, load["hours"])
                        cost, loss = 0.0, (1000 if step == 0 else 1) if load["load_kw"] > 0 else 0
                    else:
                        moved = transition(state, candidate, load, rows[30], rows[31], self.chillers, self.plant)
                        if moved is None:
                            continue
                        after = moved[0]
                        try:
                            startup = sum(startup_full_power_kw(self.chillers[cid], candidate) *
                                          rows[28] * startup_multiplier(self.chillers[cid])
                                          for cid in candidate["chillers"] if not state[cid]["on"])
                        except ValueError:
                            continue
                        cost, loss = candidate["running_energy_kwh"] + startup, 0
                    value = (missed + loss, energy + cost)
                    key = _state_key(after, self.chillers, rows[30], rows[31])
                    new = (*value, after, candidate if step == 0 else first)
                    if key not in next_nodes or value < next_nodes[key][:2]:
                        next_nodes[key] = new
            if not next_nodes:
                break
            beam = sorted(next_nodes.values(), key=lambda node: node[:2])[:BEAM_WIDTH]
        best = min(beam, key=lambda node: node[:2])
        return best[3], {"mpc_horizon_hours": sum(row["hours"] for row in window(segment, index)),
                         "mpc_approximate": True, "mpc_candidate_evaluations": self.evaluations,
                         "mpc_cache_hits": self.hits, "mpc_chilled_cache_hits": self.chilled_hits,
                         "mpc_evaluation_cache_hits": self.evaluation_hits}
