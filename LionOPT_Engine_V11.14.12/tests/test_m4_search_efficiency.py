import unittest
from unittest.mock import patch

from engine.dispatch import hybrid_optimizer as optimizer


class M4SearchEfficiencyTests(unittest.TestCase):
    def test_reuses_each_milp_dispatch_for_exclusion_even_when_pso_fails(self):
        chillers = [{"id": cid, "kind": "主机"} for cid in ("A", "B")]
        plant = {"by_row": {10: 7., 11: 9.}, "equipment": {ch["id"]: ch for ch in chillers}}
        exclusions = []

        def dispatch(load, plant, supply, excluded):
            exclusions.append(list(excluded))
            chiller = chillers[len(excluded)]
            return [chiller], [load["load_kw"]]

        with (patch.object(optimizer, "milp_dispatch", side_effect=dispatch),
              patch.object(optimizer, "_pso_for_dispatch", side_effect=[None, {"chillers": ["B"]}])):
            modes = optimizer.hybrid_modes({"load_kw": 100.}, plant, top_k=1)

        self.assertEqual(exclusions, [[], [("A",)]])
        self.assertEqual(list(modes), [("B",)])
        self.assertEqual(plant["hybrid_statistics"]["milp_calls"], 2)

    def test_m4_rechecks_previous_point_and_expands_when_it_is_infeasible(self):
        load = {"load_kw": 100., "wet_bulb_c": 18.}
        chiller = {"id": "A", "冷凝器最小流量": 30., "冷凝器最大流量": 60.}
        previous = {"chillers": ["A"], "chw_supply_c": 7.5, "cw_flow_m3h": 45., "cw_return_c": 30.}
        plant = {"by_row": {10: 7., 11: 9., 12: 20., 13: 38., 16: 3., 17: 5.},
                 "active_mode": "M4", "topology": {"paired_cw_pump": "公共母管自由组合"},
                 "_m4_warm_start": previous, "tower_capacity_ratio": 1.}
        warm_point = [7.5, 45., 30.]

        def run(warm_feasible):
            def evaluate(_load, _plant, _chillers, _loads, _chilled, position):
                if list(position) == warm_point and not warm_feasible:
                    return None
                return {"running_energy_kwh": 1.}

            with (patch.object(optimizer, "cw_total_interval", return_value=(30., 60.)),
                  patch.object(optimizer, "_chilled_side", return_value={}),
                  patch.object(optimizer, "_evaluate", side_effect=evaluate) as evaluation):
                result = optimizer._pso_for_dispatch(load, plant, [chiller], [100.], iterations=0)
            self.assertEqual(evaluation.call_args_list[0].args[-1], warm_point)
            self.assertIsNotNone(result)
            return evaluation.call_count

        self.assertLess(run(True), run(False))


if __name__ == "__main__":
    unittest.main()
