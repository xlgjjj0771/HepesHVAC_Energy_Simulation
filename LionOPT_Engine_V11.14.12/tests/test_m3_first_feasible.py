"""M3 quick ordering stops at the first feasible group and falls back on failure."""

import unittest
from unittest.mock import patch

from engine.dispatch import control_strategies as strategies


class FirstFeasibleM3Tests(unittest.TestCase):
    def test_tries_next_ranked_group_only_after_failure(self):
        a = {"id": "CH-A", "kind": "主机", "额定制冷量": 100.}
        b = {"id": "CH-B", "kind": "主机", "额定制冷量": 100.}
        plant = {
            "equipment": {item["id"]: item for item in (a, b)} | {
                "P": {"kind": "冷冻水泵"}, "C": {"kind": "冷却水泵"},
                "T": {"kind": "冷却塔"}},
            "required_devices": set(), "tower_capacity_ratio": 1.,
            "by_row": {12: 20., 13: 38., 30: .25, 31: .25},
            "strategy_controls": {"M3": {"cw_inlet_rule": 28., "cw_delta_c": 5., "chw_delta_c": 5.}},
        }
        load = {"row": 1, "load_kw": 80., "wet_bulb_c": 25., "hours": 1.}
        calls = []

        def attempt(_, group, *args):
            calls.append(group[0]["id"])
            return {"chillers": ["CH-B"]} if group[0]["id"] == "CH-B" else None

        with (patch.object(strategies, "overload_setpoints", return_value=None),
              patch.object(strategies, "constrained_plant", side_effect=lambda p, *_: p),
              patch.object(strategies, "subsets", return_value=[[b], [a]]),
              patch.object(strategies, "start_delay", return_value=0.),
              patch.object(strategies, "auxiliary_groups", return_value=[[{}]]),
              patch.object(strategies, "_m3_chilled_possible", return_value=True),
              patch.object(strategies, "running_load_candidates", side_effect=lambda *args: iter([80.])),
              patch.object(strategies, "bounded_loads", return_value=[80.]),
              patch.object(strategies, "fixed_supply_temperature", return_value=7.),
              patch.object(strategies, "chiller_cop", side_effect=lambda ch, *_: (8., False) if ch["id"] == "CH-A" else (6., False)),
              patch.object(strategies, "optimized_chiller_mode", side_effect=attempt),
              patch.object(strategies, "transition", return_value={"ok": True})):
            result = strategies.strategy_candidates(load, plant, {}, "M3", "milp_pso")
        self.assertEqual(calls, ["CH-A", "CH-B"])
        self.assertEqual(result[0]["chillers"], ["CH-B"])

    def test_does_not_solve_lower_ranked_group_after_success(self):
        a = {"id": "CH-A", "kind": "主机", "额定制冷量": 100.}
        b = {"id": "CH-B", "kind": "主机", "额定制冷量": 100.}
        plant = {"equipment": {"A": a, "B": b, "P": {"kind": "冷冻水泵"},
                               "C": {"kind": "冷却水泵"}, "T": {"kind": "冷却塔"}},
                 "required_devices": set(), "tower_capacity_ratio": 1.,
                 "by_row": {12: 20., 13: 38., 30: .25, 31: .25},
                 "strategy_controls": {"M3": {"cw_inlet_rule": 28., "cw_delta_c": 5., "chw_delta_c": 5.}}}
        load = {"row": 1, "load_kw": 80., "wet_bulb_c": 25., "hours": 1.}
        calls = []

        def attempt(_, group, *args):
            calls.append(group[0]["id"])
            return {"chillers": [group[0]["id"]]}

        with (patch.object(strategies, "overload_setpoints", return_value=None),
              patch.object(strategies, "constrained_plant", side_effect=lambda p, *_: p),
              patch.object(strategies, "subsets", return_value=[[b], [a]]),
              patch.object(strategies, "start_delay", return_value=0.),
              patch.object(strategies, "auxiliary_groups", return_value=[[{}]]),
              patch.object(strategies, "_m3_chilled_possible", return_value=True),
              patch.object(strategies, "running_load_candidates", side_effect=lambda *args: iter([80.])),
              patch.object(strategies, "bounded_loads", return_value=[80.]),
              patch.object(strategies, "fixed_supply_temperature", return_value=7.),
              patch.object(strategies, "chiller_cop", side_effect=lambda ch, *_: (8., False) if ch["id"] == "CH-A" else (6., False)),
              patch.object(strategies, "optimized_chiller_mode", side_effect=attempt),
              patch.object(strategies, "transition", return_value={"ok": True})):
            result = strategies.strategy_candidates(load, plant, {}, "M3", "milp_pso")
        self.assertEqual(calls, ["CH-A"])
        self.assertEqual(result[0]["chillers"], ["CH-A"])


if __name__ == "__main__":
    unittest.main()
