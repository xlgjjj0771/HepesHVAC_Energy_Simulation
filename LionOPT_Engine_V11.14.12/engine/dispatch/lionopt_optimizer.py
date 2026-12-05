"""lionOPT M4: rank groups cheaply, then search physical operating points."""

from itertools import combinations, product
from math import inf

from engine.dispatch.chiller_scheduling import startup_full_power_kw, startup_multiplier
from engine.dispatch.flow_allocation import cooling_machine, cw_total_interval
from engine.dispatch.hybrid_optimizer import _evaluate
from engine.dispatch.optimize_utils import (
    _chilled_side as _search_chilled_side, cooling_groups, minimum_running_load, required_head,
    subsets, supply_temperature_rule_cap,
)
from engine.models.power_models import WATER_FACTOR, chiller_cop, tower_min_approach_c


def _chilled_side(group, load_kw, supply, plant, total, loads):
    """Retry the original grid if the coarse subset contains no feasible point."""
    args = (group, load_kw, supply, plant, total, loads)
    candidate = _search_chilled_side(*args, coarse=True)
    return candidate if candidate is not None else _search_chilled_side(*args)


def _estimated_energy(load, plant, group, loads, towers, supply, inlet, current):
    rows = plant["by_row"]
    hot = inlet + rows[17]
    total = sum(loads)
    compressor = starts = 0.0
    for ch, q in zip(group, loads):
        rated = ch["rated_cop"] or 1.0
        predicted = chiller_cop(ch, q / ch["额定制冷量"], supply, inlet, hot)
        compressor += q / (predicted[0] if predicted is not None else rated)
        if ch["id"] not in current:
            starts += ch["额定制冷量"] / rated * rows[28] * startup_multiplier(ch)

    rejected = total + compressor
    chw = total / (WATER_FACTOR * rows[15])
    cw = rejected / (WATER_FACTOR * rows[17])
    chw_head = required_head(chw, rows[18], rows[19], 1000 * rows[20] / (rows[33] * 9.80665))
    cw_head = required_head(cw, rows[21], rows[22], rows[23])
    pumps = rows[33] * 9.80665 * (chw * chw_head + cw * cw_head) / (3_600_000 * .75)
    fans = min(sum(t["rated_fan_kw"] for t in bank) *
               min(1., rejected / sum(t["rated_rejection_kw"] for t in bank)) ** 3
               for bank, _, _ in towers)
    return (compressor + pumps + fans) * load["hours"] * load["load_kw"] / total + starts


def _optimize_group(load, plant, group, loads, supply_bounds, inlet_min, current, previous,
                    chilled_cache=None, evaluation_cache=None):
    rows = plant["by_row"]
    bounds = (supply_bounds, (inlet_min, rows[13]), (rows[16], rows[17]))
    supply_min, supply_max = supply_bounds
    total = sum(loads)
    def chilled_side(supply, split):
        return (chilled_cache(load, group, supply, plant, total, split) if chilled_cache is not None
                else _chilled_side(group, load["load_kw"], supply, plant, total, split))

    checked = set()
    best = None

    def check(point, split=loads):
        nonlocal best
        point = tuple(min(max(round(value, 7), lo), hi)
                      for value, (lo, hi) in zip(point, bounds))
        key = point, tuple(split)
        if key in checked:
            return
        checked.add(key)
        supply, inlet, delta = point
        candidate_chilled = chilled_side(supply, split)
        if candidate_chilled is None:
            return
        def physical_mode():
            condenser = cooling_machine(group, split, supply, inlet + delta, None, plant,
                                        inlet=inlet, target_delta=delta)
            if condenser is None:
                return None
            return _evaluate(load, plant, group, split, candidate_chilled, (supply,),
                             condenser_state=condenser, method="lionOPT")

        mode = (evaluation_cache(load, plant, group, split, point, physical_mode)
                if evaluation_cache is not None else physical_mode())
        if mode is None:
            return
        try:
            startup = sum(startup_full_power_kw(ch, mode) * rows[28] * startup_multiplier(ch)
                          for ch in group if ch["id"] not in current)
        except ValueError:
            return
        energy = mode["running_energy_kwh"] + startup
        if best is None or energy < best[0]:
            best = energy, point, mode

    if previous and set(previous["chillers"]) == {ch["id"] for ch in group}:
        inlet = previous["cw_supply_c"]
        check((previous["chw_supply_c"], inlet, previous["cw_return_c"] - inlet))

    middle_delta = (rows[16] + rows[17]) / 2
    for supply, offset, delta in product((supply_min, (supply_min + supply_max) / 2, supply_max),
                                         (0., 1.5, 4., rows[13] - inlet_min),
                                         (rows[17], middle_delta, rows[16])):
        check((supply, inlet_min + offset, delta))
    if best is None:
        return None

    # Successive coordinate passes over the three setpoints, seeded from the
    # best exact candidate. Chilled-water flow/pressure is already solved.
    for steps in ((1., 1., .5), (.5, .5, .25)):
        for dimension, step in enumerate(steps):
            center = best[1]
            for direction in (-1, 1):
                point = list(center)
                point[dimension] += direction * step
                check(point)
    point = best[1]
    trial = _refine_load_split(group, loads, best[2])
    if trial is not None:
        if chilled_side(point[0], trial) is not None:
            check(point, trial)
    return best[2]


def _refine_load_split(group, loads, mode):
    """Pick one bounded load transfer by compressor power, before exact validation."""
    best_gain = 0.
    best_split = None
    for first, second in combinations(range(len(group)), 2):
        old_power = sum(loads[i] / mode["chiller_cop"][i] for i in (first, second))
        for source, target in ((first, second), (second, first)):
            a, b = group[source], group[target]
            capacity_a, capacity_b = a["额定制冷量"], b["额定制冷量"]
            step = min(.05 * min(capacity_a, capacity_b),
                       loads[source] - capacity_a * a["最小负荷率"] / 100,
                       capacity_b * b["最大负荷率"] / 100 - loads[target])
            if step <= 1e-7:
                continue
            split = list(loads)
            split[source] -= step
            split[target] += step
            cops = [chiller_cop(group[i], split[i] / group[i]["额定制冷量"],
                                mode["chw_supply_c"], mode["cw_supply_c"], mode["cw_outlets_c"][i])
                    for i in (first, second)]
            if any(value is None for value in cops):
                continue
            gain = old_power - sum(split[i] / value[0] for i, value in zip((first, second), cops))
            if gain > best_gain:
                best_gain, best_split = gain, split
    return best_split


def lionopt_modes(load, plant, states, previous=None):
    """Return the top two ranked feasible groups and the running group if eligible."""
    from engine.dispatch.control_strategies import bounded_loads, start_delay, transition

    rows = plant["by_row"]
    chillers = [d for d in plant["equipment"].values() if d["kind"] == "主机"]
    ids = {ch["id"] for ch in chillers}
    current = {cid for cid in ids if states[cid]["on"]}
    required = plant.get("required_devices", set()) & ids
    inlet = max(rows[12], load["wet_bulb_c"] +
                tower_min_approach_c(load["wet_bulb_c"], plant["tower_capacity_ratio"]))
    if inlet > rows[13]:
        return []
    rule_cap = supply_temperature_rule_cap(load["load_kw"], plant, load["wet_bulb_c"])
    ranked = []
    for group in subsets(chillers):
        group_ids = {ch["id"] for ch in group}
        if not required <= group_ids:
            continue
        delay = start_delay(states, ids, rows[31], group_ids, load["hours"])
        if delay is None:
            continue
        total = max(minimum_running_load(group, load["load_kw"], plant),
                    load["load_kw"] * load["hours"] / (load["hours"] - delay))
        if total == inf or total * rows[30] > load["load_kw"] * load["hours"] + 1e-7:
            continue
        loads = bounded_loads(group, total)
        if loads is None or cw_total_interval(group, plant) is None:
            continue
        supply_min = max(rows[10], *(ch["model_runtime_bounds"]["t1_c"][0] for ch in group))
        supply_max = min(rows[11], *(ch["model_runtime_bounds"]["t1_c"][1] for ch in group))
        if supply_min > supply_max:
            continue
        # Load-based reset rule caps the search from above; clamp back to the
        # lower bound so a stricter rule never empties the interval.
        supply_max = max(min(supply_max, rule_cap), supply_min)
        pumps, towers = cooling_groups(plant, group)
        if not pumps or not towers:
            continue
        score = _estimated_energy(load, plant, group, loads, towers, supply_max, inlet, current)
        ranked.append((score, tuple(sorted(group_ids)), group, loads, (supply_min, supply_max)))

    ranked.sort(key=lambda entry: entry[:2])
    preferred = ranked[:2] + [entry for entry in ranked[2:] if set(entry[1]) == current]
    remaining = [entry for entry in ranked[2:] if set(entry[1]) != current]
    result = []
    for index, entry in enumerate(preferred + remaining):
        if result and index >= len(preferred):
            break
        _, _, group, loads, bounds = entry
        mode = _optimize_group(load, plant, group, loads, bounds, inlet, current, previous)
        if mode is not None and transition(states, mode, load, rows[30], rows[31], ids, plant) is not None:
            result.append(mode)
    return result
