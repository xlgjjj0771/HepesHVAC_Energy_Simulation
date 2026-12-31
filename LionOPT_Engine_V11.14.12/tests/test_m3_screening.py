"""M3 screening must retain feasible nearby condenser delta candidates."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from engine.dispatch import control_strategies
from engine.dispatch.control_strategies import schedule_strategy, strategy_candidates, initial_states
from engine.io.config import InputPaths, load_plant
from engine.io.load_generate import read_intervals


class M3ScreeningTests(unittest.TestCase):
    def test_rejected_first_running_load_checks_next_load_in_same_group(self):
        paths = InputPaths.from_project()
        plant = control_strategies.mode_plant(load_plant(paths), "M3")
        segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
        load = next(row for segment in segments for row in segment if row["row"] == 13)
        chillers = [device for device in plant["equipment"].values() if device["kind"] == "主机"]
        attempts = []

        def trial(_load, _group, _plant, _states, running_load, warm_start):
            self.assertEqual(warm_start, [] if not attempts else [1.])
            warm_start[:] = [1.]
            attempts.append(running_load)
            return None if len(attempts) == 1 else {"chillers": [c["id"] for c in chillers]}

        with patch("engine.dispatch.control_strategies.subsets", return_value=[chillers]), \
             patch("engine.dispatch.control_strategies.running_load_candidates", side_effect=lambda *_: iter([load["load_kw"], load["load_kw"] + 1])), \
             patch("engine.dispatch.control_strategies.optimized_chiller_mode", side_effect=trial), \
             patch("engine.dispatch.control_strategies.transition", return_value=True):
            candidates = strategy_candidates(load, plant, initial_states(plant), "M3", "milp_pso")
        self.assertEqual(attempts, [load["load_kw"], load["load_kw"] + 1])
        self.assertEqual(len(candidates), 1)

    def test_infeasible_interval_does_not_stop_following_feasible_interval(self):
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
        load = next(row for segment in segments for row in segment if row["row"] == 13)
        later = {**load, "row": load["row"] + 1,
                 "time": (datetime.fromisoformat(load["time"]) + timedelta(hours=load["hours"])).isoformat()}
        first = {**load, "load_kw": 20000}
        result = schedule_strategy([[first, later]], plant, "M3")
        rows = result["segments"][0]["rows"]
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["valid_intervals"], 1)
        self.assertEqual(rows[0]["warning"]["code"], "OVERLOAD_SUPPLY_TEMPERATURE_LIMIT")
        self.assertIsNone(rows[1].get("warning"))
        self.assertTrue(rows[1]["chillers"])

    def test_nearby_condenser_delta_keeps_first_feasible_group(self):
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
        load = next(row for segment in segments for row in segment if row["row"] == 13)
        # The annual temperature anchors must be resolved from the full load
        # table, as in run_modes, even when the regression evaluates one hour.
        from engine.runner import effective_peak_load, effective_valley_load
        effective_peak_load(plant, segments)
        effective_valley_load(plant, segments)
        result = schedule_strategy([[load]], plant, "M3")
        row = result["segments"][0]["rows"][0]
        self.assertEqual(row["chillers"], ["CH-01", "CH-02"])
        self.assertGreater(row["group_cop"], 7.0)
        self.assertIsNone(row.get("warning"))

    def test_tower_limited_temperature_refits_chiller_cop(self):
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        for device in plant["equipment"].values():
            if device["kind"] == "冷却塔":
                device["tower_capacity_factor"] = .6
        segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
        load = next(row for segment in segments for row in segment if row["row"] == 13)
        with patch("engine.dispatch.control_strategies.running_load_candidates", side_effect=lambda *_: iter([load["load_kw"]])):
            result = schedule_strategy([[load]], plant, "M3")
        self.assertEqual(result["status"], "complete")
        row = result["segments"][0]["rows"][0]
        self.assertEqual(row["cw_inlet_control_status"], "tower_capacity_limited")
        self.assertGreater(row["cw_supply_c"], row["cw_inlet_target_c"])
        self.assertIsNone(row.get("warning"))

    def test_chilled_flow_limit_skips_impossible_combinations_before_slsqp(self):
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
        load = next(row for segment in segments for row in segment if row["row"] == 18)
        with patch.object(control_strategies, "minimize", wraps=control_strategies.minimize) as solver:
            result = schedule_strategy([[load]], plant, "M3")
        row = result["segments"][0]["rows"][0]
        self.assertEqual(row["chillers"], ["CH-01", "CH-02"])
        self.assertEqual(solver.call_count, 3)
        self.assertIsNone(row.get("warning"))


if __name__ == "__main__":
    unittest.main()
