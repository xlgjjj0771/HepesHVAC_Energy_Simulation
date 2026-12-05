import unittest
from unittest.mock import patch

from engine.dispatch import control_strategies as strategies, hybrid_optimizer, optimize_utils, lionopt_optimizer
from engine.io.config import InputPaths, load_plant
from engine.io.load_generate import read_intervals
from engine.models.model_quality import resolve_model_decision


class LionOPTM4Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths = InputPaths.from_project()
        cls.plant = load_plant(paths)
        resolve_model_decision(cls.plant, paths.root)
        cls.rows = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)[0][0]

    def test_real_m4_matches_load_and_energy_without_milp_or_pso(self):
        with (patch.object(hybrid_optimizer, 'milp_dispatch', side_effect=AssertionError('MILP called')),
              patch.object(hybrid_optimizer, '_pso_for_dispatch', side_effect=AssertionError('PSO called'))):
            result = strategies.schedule_strategy([self.rows[8:13]], self.plant, 'M4', 'lionOPT')
        self.assertEqual(result['valid_intervals'], 5)
        for row in result['segments'][0]['rows']:
            if not row['load_kw']:
                self.assertEqual(row['interval_energy_kwh'], 0)
                continue
            self.assertIn('lionOPT', row['flags'])
            self.assertAlmostEqual(sum(row['chiller_loads_kw']) * row['duty'], row['load_kw'], places=6)
            self.assertAlmostEqual(sum(row['power_kw'].values()) * row['duty'] * row['hours']
                                   + row['startup_energy_kwh'], row['interval_energy_kwh'], places=6)
            self.assertGreaterEqual(row['cw_supply_c'], row['wet_bulb_c'])

    def test_no_quick_candidate_falls_back_to_grid_and_labels_result(self):
        load = self.rows[9]
        plant = strategies.mode_plant(self.plant, 'M4')
        def fallback(_, search):
            self.assertEqual(search['optimizer_method'], 'grid')
            return {('CH-01',): {'flags': ['existing_flag']}}
        with (patch.object(lionopt_optimizer, 'lionopt_modes', return_value=[]),
              patch.object(strategies, 'candidate_modes', side_effect=fallback) as grid):
            candidates = strategies.strategy_candidates(load, plant, strategies.initial_states(plant),
                                                        'M4', 'lionOPT')
        self.assertEqual(grid.call_count, 1)
        self.assertEqual(candidates[0]['flags'], ['existing_flag', 'lionOPT_grid_fallback'])

    def test_chilled_grid_stops_at_nine_points_or_recovers_an_interior_solution(self):
        plant = strategies.mode_plant(self.plant, 'M4')
        chiller = plant['equipment']['CH-01']
        load = chiller['额定制冷量'] / 2
        args = ([chiller], load, 7., plant, load, [load])
        with patch.object(optimize_utils, 'chilled_operation', return_value=None) as full:
            optimize_utils._chilled_side(*args)
        original = [call.args[2:4] for call in full.call_args_list]
        self.assertEqual(len(original), 96)
        coarse = [original[i * 12 + j] for i in (0, 3, 7) for j in (0, 5, 11)]

        for target, expected in ((coarse[-1], coarse), (original[1], coarse + original)):
            with self.subTest(target=target):
                def check(_, __, branch, pumped, *unused):
                    return {'power_kw': 1.} if (branch, pumped) == target else None

                with patch.object(optimize_utils, 'chilled_operation', side_effect=check) as check_flow:
                    result = lionopt_optimizer._chilled_side(*args)
                self.assertEqual([call.args[2:4] for call in check_flow.call_args_list], expected)
                self.assertEqual((result['branch_flow_m3h'], result['pump_flow_m3h']), target)

    def test_m5_uses_its_own_mpc_dispatch(self):
        result = strategies.schedule_strategy([self.rows[8:10]], self.plant, 'M5', 'lionOPT')
        self.assertEqual(result['valid_intervals'], 2)
        self.assertEqual(result['mpc_diagnostics']['prediction_windows'], 2)


if __name__ == '__main__':
    unittest.main()
