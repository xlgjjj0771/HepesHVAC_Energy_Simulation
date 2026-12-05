import unittest
from unittest.mock import patch

from engine.dispatch import control_strategies as strategies
from engine.dispatch import mpc_optimizer
from engine.io.config import InputPaths, load_plant
from engine.io.load_generate import read_intervals
from engine.models.model_quality import resolve_model_decision


class MPCDispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths = InputPaths.from_project()
        cls.plant = load_plant(paths)
        resolve_model_decision(cls.plant, paths.root)
        cls.rows = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)[0][0]

    def test_window_uses_real_durations_and_stops_at_segment_tail(self):
        rows = [{"hours": .5}, {"hours": 1.5}, {"hours": 2.}, {"hours": 1.}]
        self.assertEqual(len(mpc_optimizer.window(rows, 0)), 3)
        self.assertEqual(len(mpc_optimizer.window(rows, 2)), 2)

    def test_forecast_and_startup_cost_choose_a_specific_chiller(self):
        plant = strategies.mode_plant(self.plant, 'M4')
        planner = mpc_optimizer.MPCPlanner(plant)
        first, second = ({**self.rows[9], 'hours': 1.},
                         {**self.rows[10], 'hours': 1.})
        ids = ('CH-01', 'CH-02')

        def options(load, state):
            early = load['row'] == first['row']
            return [{'chillers': [cid], 'duty': 1.,
                     'running_energy_kwh': (1. if early else 100.) if cid == ids[0]
                                           else (10. if early else 1.),
                     'chw_pumps': {}, 'cw_pumps': {}, 'towers': {}}
                    for cid in ids]

        # A greedy first-interval policy chooses CH-01. MPC chooses CH-02
        # because the forecast includes the second hour and restart energy.
        with (patch.object(planner, '_options', side_effect=options),
              patch.object(mpc_optimizer, 'startup_full_power_kw', return_value=600.)):
            chosen, diagnostics = planner.decide([first, second], 0, strategies.initial_states(plant))
        self.assertEqual(chosen['chillers'], ['CH-02'])
        self.assertTrue(diagnostics['mpc_approximate'])

    def test_real_physics_and_no_old_m5_flow_branch(self):
        from engine.dispatch import optimize_utils
        original = optimize_utils.chilled_operation

        def check(*args):
            self.assertEqual(args[-1]['active_mode'], 'M4')
            return original(*args)

        with patch.object(optimize_utils, 'chilled_operation', side_effect=check):
            result = strategies.schedule_strategy([self.rows[8:11]], self.plant, 'M5')
        self.assertEqual(result['valid_intervals'], 3)
        self.assertEqual(result['mode_name'], 'MPC控制')
        self.assertGreater(result['mpc_diagnostics']['cache_hits'], 0)
        for row in result['segments'][0]['rows']:
            self.assertAlmostEqual(sum(row['power_kw'].values()) * row['duty'] * row['hours']
                                   + row['startup_energy_kwh'], row['interval_energy_kwh'])
            if row['chillers']:
                self.assertAlmostEqual(sum(row['chiller_loads_kw']) * row['duty'], row['load_kw'])

    def test_common_header_keeps_branch_and_energy_balance(self):
        plant = {**self.plant, 'topology': {
            key: '公共母管自由组合' for key in self.plant['topology']}}
        result = strategies.schedule_strategy([self.rows[8:11]], plant, 'M5')
        self.assertEqual(result['valid_intervals'], 3)
        for row in result['segments'][0]['rows']:
            if not row['chillers']:
                continue
            self.assertAlmostEqual(sum(row['chiller_cw_flows_m3h']), row['cw_flow_m3h'])
            self.assertAlmostEqual(sum(row['chiller_chw_flows_m3h']), row['chw_pump_flow_m3h'])
            self.assertAlmostEqual(sum(row['power_kw'].values()) * row['duty'] * row['hours']
                                   + row['startup_energy_kwh'], row['interval_energy_kwh'])

    def test_gap_starts_a_new_window_and_records_existing_assumption(self):
        result = strategies.schedule_strategy([self.rows[8:9], self.rows[12:13]], self.plant, 'M5')
        self.assertEqual(result['valid_intervals'], 2)
        self.assertEqual(result['mpc_diagnostics']['prediction_windows'], 2)
        self.assertEqual(result['state_assumptions'][0]['basis'], 'gap_all_off')

    def test_impossible_overload_keeps_warning_and_null_energy(self):
        load = {**self.rows[9], 'load_kw': 1e8}
        result = strategies.schedule_strategy([[load]], self.plant, 'M5')
        self.assertEqual(result['valid_intervals'], 0)
        self.assertEqual(result['excluded_intervals'], 1)
        self.assertIsNone(result['segments'][0]['rows'][0]['interval_energy_kwh'])


if __name__ == '__main__':
    unittest.main()
