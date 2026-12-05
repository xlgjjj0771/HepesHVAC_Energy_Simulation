"""Preserve pump data and solve only manufacturer/user-permitted operating points."""

from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from engine.io.config import InputPaths, load_plant
from engine.models.pump_lookup import (read_pump_data, fit_pump_model, curve_value,
    set_operating_flow_range, flow_limits, feasible_flow_intervals, solve_pump, solve_bank)


class PumpOperatingRangeTests(unittest.TestCase):
    def device(self, coefficients, low=60., high=200., variable=True, minimum_frequency=30.):
        def head(q):
            return sum(c*(q/100.)**i for i, c in enumerate(coefficients))
        points = [(q, head(q), 1000*9.80665*q*head(q)/3600000/.8)
                  for q in (low, (low+high)/2, high)]
        return {'id': 'P1', 'model_grade': 'B', '额定流量': 100., 'points': points,
                'operating_flow_m3h_50hz': [low, high],
                '是否采用变频水泵': '是' if variable else '否', '变频专用电机': '是',
                '最低运行频率': minimum_frequency,
                'curve_model': {'rated_flow_m3h': 100., 'head_coefficients': coefficients,
                                'efficiency_coefficients': [.8]}}

    def test_original_160t_curve_fits_without_changing_points(self):
        points, _ = read_pump_data(Path('tests/fixtures/160T_original.csv'))
        before = deepcopy(points)
        model = fit_pump_model(points, 160., 24.095, 'B', (48., 208.))
        self.assertEqual(points, before)
        self.assertEqual(points[0][:2], (16., 26.047))
        self.assertEqual(points[1][:2], (32., 26.057))
        self.assertEqual(model['source_count'], 13)

    def test_original_160t_curve_is_accepted_by_actual_loader(self):
        from dataclasses import replace
        paths = InputPaths.from_project()
        paths = replace(paths, configuration_workbook=paths.equipment_dir / '机房配置审核表VC9.9.xlsx')
        original = read_pump_data
        raw, metadata = original(Path('tests/fixtures/160T_original.csv'))
        def read(source):
            return (deepcopy(raw), dict(metadata)) if source.name == '160T冷却水泵性能参数.xlsx' else original(source)
        with patch('engine.models.pump_lookup.read_pump_data', side_effect=read):
            plant = load_plant(paths)
        for identifier in ('CWP-01', 'CWP-02'):
            pump = plant['equipment'][identifier]
            self.assertEqual(pump['model_grade'], 'B')
            self.assertEqual(len(pump['points']), 13)
            self.assertAlmostEqual(pump['operating_flow_m3h_50hz'][0]/pump['额定流量'], .3)
            self.assertLess(pump['source_flow_m3h_50hz'][0], pump['operating_flow_m3h_50hz'][0])

    def test_allowed_range_is_enforced_and_scaled_with_frequency(self):
        pump = self.device([40., 0., -10.], low=30., high=130.)
        pump.update(工频最小流量=50., 工频最大流量=130.)
        set_operating_flow_range(pump, pump['points'])
        self.assertEqual(flow_limits(pump), (30., 130.))
        self.assertIsNone(curve_value(pump, 40.))
        self.assertIsNone(solve_pump(pump, 20., 1.))
        point = solve_pump(pump, 40., 10.)
        self.assertIsNotNone(point)
        equivalent_flow = point['flow_m3h']/(point['frequency_hz']/50.)
        self.assertGreaterEqual(equivalent_flow, 50.-1e-8)
        self.assertLessEqual(equivalent_flow, 130.+1e-8)

    def test_invalid_allowed_range_is_rejected(self):
        pump = self.device([40., 0., -10.])
        pump.update(工频最小流量=0., 工频最大流量=200.)
        with self.assertRaisesRegex(ValueError, '允许流量区间'):
            set_operating_flow_range(pump, pump['points'])

    def test_no_extrapolation_beyond_source_coverage(self):
        pump = self.device([40., 0., -10.], low=30., high=130.)
        pump.update(工频最小流量=10., 工频最大流量=200.)
        self.assertEqual(set_operating_flow_range(pump, pump['points']), (30., 130.))

    def test_positive_slope_inside_permitted_range_is_supported(self):
        pump = self.device([10., 10.], low=50., high=150., variable=False)
        small = solve_pump(pump, 60., 15.)
        large = solve_pump(pump, 100., 19.)
        self.assertIsNotNone(small)
        self.assertIsNotNone(large)
        self.assertLess(small['head_m'], large['head_m'])

    def test_interior_speed_roots_are_found(self):
        pump = self.device([-10., 20.])
        point = solve_pump(pump, 100., 9.9)
        self.assertIsNotNone(point)
        self.assertAlmostEqual(point['frequency_hz'], 45., places=6)
        self.assertAlmostEqual(point['head_m'], 9.9, places=7)

    def test_tangent_speed_root_is_found(self):
        point = solve_pump(self.device([-10., 20.]), 100., 10.)
        self.assertIsNotNone(point)
        self.assertAlmostEqual(point['frequency_hz'], 50., places=5)

    def test_head_above_interior_peak_is_rejected(self):
        self.assertIsNone(solve_pump(self.device([-10., 20.]), 100., 11.))

    def test_interior_flow_peak_produces_feasible_interval(self):
        pump = self.device([0., 40., -20.], low=60., high=140., variable=False)
        intervals = feasible_flow_intervals(pump, 19.)
        self.assertEqual(len(intervals), 1)
        low, high = intervals[0]
        self.assertGreater(low, 60.)
        self.assertLess(high, 140.)
        self.assertIsNotNone(solve_pump(pump, 100., 19.))
        self.assertIsNone(solve_pump(pump, 60., 19.))

    def test_parallel_bank_uses_disconnected_intervals(self):
        pump = self.device([30., -40., 20.], low=50., high=150., variable=False)
        self.assertEqual(len(feasible_flow_intervals(pump, 14.)), 2)
        self.assertIsNone(solve_pump(pump, 100., 14.))
        other = deepcopy(pump); other['id'] = 'P2'
        bank = solve_bank([pump, other], 200., 14.)
        self.assertIsNotNone(bank)
        self.assertAlmostEqual(sum(p['flow_m3h'] for p in bank['devices'].values()), 200.)
        self.assertTrue(all(p['head_m']+.03000001 >= 14. for p in bank['devices'].values()))

    def test_fitted_physical_checks_apply_to_operating_domain(self):
        points = []
        for q in (10., 20., 80., 100., 120.):
            head = (q/100.-.6)**2-.01
            points.append((q, head, 1000*9.80665*q*head/3600000/.8))
        fit_pump_model(points, 100., .15, 'B', (80., 120.))
        with self.assertRaisesRegex(ValueError, '允许流量范围'):
            fit_pump_model(points, 100., .15, 'B', (10., 120.))

    def test_interval_union_matches_point_solver_on_grid(self):
        for coefficients, low, high in (([-10., 20.], 60., 200.),
                                         ([30., -40., 20.], 50., 150.),
                                         ([0., 40., -20.], 60., 140.)):
            pump = self.device(coefficients, low, high)
            minimum, maximum = flow_limits(pump)
            for head in (5., 10., 20., 30.):
                intervals = feasible_flow_intervals(pump, head)
                for i in range(41):
                    flow = minimum+(maximum-minimum)*i/40
                    represented = any(a-1e-7 <= flow <= b+1e-7 for a, b in intervals)
                    with self.subTest(coefficients=coefficients, head=head, flow=flow):
                        self.assertEqual(solve_pump(pump, flow, head) is not None, represented)


if __name__ == '__main__':
    unittest.main()
