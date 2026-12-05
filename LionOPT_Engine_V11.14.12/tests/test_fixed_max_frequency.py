"""Pump and cooling-tower frequency ceilings are always 50 Hz."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from engine.io import config
from engine.models.power_models import tower_capacity_kw, tower_dispatch
from engine.models.pump_lookup import flow_limits, solve_pump


class EquipmentSheet:
    def __init__(self, sheet, transform):
        self.sheet, self.transform = sheet, transform

    def __getitem__(self, key):
        return self.sheet[key]

    def iter_rows(self, **kwargs):
        for row in self.sheet.iter_rows(**kwargs):
            changed = self.transform(row)
            if changed is not None:
                yield changed


class ConfigBook:
    def __init__(self, book, transform):
        self.book, self.transform = book, transform
        self.sheetnames = book.sheetnames

    def __getattr__(self, name):
        return getattr(self.book, name)

    def __getitem__(self, name):
        sheet = self.book[name]
        return EquipmentSheet(sheet, self.transform) if name == '设备配置' else sheet

    def close(self):
        self.book.close()


class FixedMaximumFrequencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths = config.InputPaths.from_project()
        cls.plant = config.load_plant(cls.paths)

    def load_transformed(self, transform):
        original = config.load_workbook
        with patch.object(config, 'load_workbook', side_effect=lambda *a, **kw:
                          ConfigBook(original(*a, **kw), transform)):
            return config.load_plant(self.paths), config.equipment_references(self.paths)

    def test_removed_configuration_rows_are_optional(self):
        def remove(row):
            return None if row[6] in {'最高运行频率', '最高风机频率'} else row
        plant, _ = self.load_transformed(remove)
        self.assertEqual(set(plant['equipment']), set(self.plant['equipment']))
        for device in plant['all_equipment'].values():
            self.assertNotIn('最高运行频率', device)
            self.assertNotIn('最高风机频率', device)

    def test_legacy_values_are_ignored_in_both_configuration_readers(self):
        for value in (35., 70., None, 'unused'):
            def replace(row):
                row = list(row)
                if row[6] in {'最高运行频率', '最高风机频率'}:
                    row[7] = value
                return tuple(row)
            plant, references = self.load_transformed(replace)
            for devices in (plant['all_equipment'], references):
                for device in devices.values():
                    self.assertNotIn('最高运行频率', device)
                    self.assertNotIn('最高风机频率', device)

    def test_minimum_frequency_must_not_exceed_50(self):
        for identifier, field in (('CHWP-01', '最低运行频率'), ('CT-01', '最低风机频率')):
            def replace(row):
                row = list(row)
                if row[1] == identifier and row[6] == field:
                    row[7] = 51.
                return tuple(row)
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.load_transformed(replace)

    def test_pump_solver_caps_at_50_without_a_maximum_setting(self):
        for key in ('CHWP-01', 'CWP-01'):
            pump = deepcopy(self.plant['equipment'][key])
            pump.pop('最高运行频率', None)
            upper = pump['operating_flow_m3h_50hz'][1]
            for legacy in (None, 35., 70.):
                if legacy is not None:
                    pump['最高运行频率'] = legacy
                self.assertEqual(flow_limits(pump)[1], upper)
                self.assertIsNone(solve_pump(pump, upper*1.01, 1.))
                point = solve_pump(pump, upper, 1.)
                self.assertIsNotNone(point)
                self.assertAlmostEqual(point['frequency_hz'], 50.)

    def test_tower_dispatch_caps_at_50_without_a_maximum_setting(self):
        tower = deepcopy(self.plant['equipment']['CT-01'])
        tower.pop('最高风机频率', None)
        flow = tower['rated_water_m3h']
        hot, wet = 37., 28.
        rw, ra = self.plant['by_row'][33], self.plant['by_row'][34]
        capacity = tower_capacity_kw(tower, flow, 1., hot, wet, rw, ra)
        for legacy in (None, 35., 70.):
            if legacy is not None:
                tower['最高风机频率'] = legacy
            result = tower_dispatch([tower], flow, capacity, hot, wet, rw, ra)
            self.assertIsNotNone(result)
            self.assertAlmostEqual(result['devices']['CT-01']['frequency_hz'], 50., places=5)
            self.assertIsNone(tower_dispatch([tower], flow, capacity*1.01, hot, wet, rw, ra))


if __name__ == '__main__':
    unittest.main()
