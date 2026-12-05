"""Cooling-tower B coverage, identifiability and calibration regressions."""

from math import exp
from pathlib import Path
import unittest

from engine.io.config import InputPaths, load_plant
from engine.models.tower_models import fit_tower_model, read_tower_points, tower_grade


class TowerGradingTests(unittest.TestCase):
    def points(self, groups, wet_count=5, air_exponent=.8):
        result = []
        for water, airs in groups:
            for air in airs:
                for wet in range(20, 20+wet_count):
                    hot = wet+10.
                    ua = 200.*(water/300.)**.1*(air/180000.)**air_exponent
                    cold = wet+(hot-wet)*exp(-ua/(1.163*water))
                    result.append((wet, hot, cold, water, air))
        return result

    def test_current_table_enters_b(self):
        points = read_tower_points(Path(__file__).resolve().parents[1] /
                                   'input/Equipment Specification Sheet/冷却塔性能参数VC9.9.xlsx')
        self.assertEqual(len(points), 36)
        self.assertEqual(tower_grade(points), 'B')

    def test_different_air_levels_at_each_water_level_enter_b(self):
        points = self.points([(210., (122000., 150000.)), (300., (144000., 180000.))])
        self.assertEqual(tower_grade(points), 'B')

    def test_b_still_requires_wet_bulb_coverage(self):
        points = self.points([(210., (122000., 150000.)), (300., (144000., 180000.))], wet_count=4)
        self.assertEqual(tower_grade(points*2), 'A')

    def test_b_allows_one_air_level_at_a_water_level(self):
        points = self.points([(210., (122000.,)), (300., (144000., 180000., 200000.))])
        self.assertEqual(tower_grade(points), 'B')

    def test_c_still_requires_full_cross_coverage(self):
        full = self.points([(water, (120000., 150000., 180000.)) for water in (210., 260., 300.)])
        self.assertEqual(tower_grade(full), 'C')
        partial = self.points([(210., (100000., 120000., 140000.)),
                               (260., (150000., 170000., 190000.)),
                               (300., (200000., 220000., 240000.))])
        self.assertEqual(tower_grade(partial), 'B')

    def test_rank_deficiency_still_rejected_by_fitter(self):
        points = self.points([(water, (water*600.,)) for water in (210., 260., 300.)])
        with self.assertRaisesRegex(ValueError, '不可辨识'):
            fit_tower_model(points, {'rated_water_m3h': 300., 'rated_air_m3h': 180000.,
                                    'rated_wet_bulb_c': 28.}, 1.2, 'B')

    def test_nonpositive_air_exponent_still_rejected(self):
        points = self.points([(210., (122000., 150000.)), (300., (144000., 180000.))],
                             air_exponent=-.8)
        with self.assertRaisesRegex(ValueError, '风量增大时UA未增大'):
            fit_tower_model(points, {'rated_water_m3h': 300., 'rated_air_m3h': 180000.,
                                    'rated_wet_bulb_c': 28.}, 1.2, 'B')

    def test_all_three_towers_fit_and_calibrate_as_b(self):
        from dataclasses import replace
        paths = InputPaths.from_project()
        paths = replace(paths, configuration_workbook=paths.equipment_dir / '机房配置审核表VC9.9.xlsx')
        plant = load_plant(paths)
        towers = [item for item in plant['equipment'].values() if item['kind'] == '冷却塔']
        self.assertEqual(len(towers), 3)
        for tower in towers:
            with self.subTest(tower=tower['id']):
                self.assertEqual(tower['model_grade'], 'B')
                self.assertEqual(tower['tower_model']['type'], 'ua_power_law')
                self.assertAlmostEqual(tower['model_calibration']['predicted_outlet_c'],
                                       tower['rated_cw_outlet_c'], places=8)


if __name__ == '__main__':
    unittest.main()
