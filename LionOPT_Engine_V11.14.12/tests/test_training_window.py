"""Operating-range sample selection, inlet semantics and cache invalidation."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np

from engine.models.training_window import (select_training_samples, subset_samples,
    temperature_groups, samples_for_model, normalize_limits)
from engine.models.train_chiller_model import read_samples


class TrainingWindowTests(unittest.TestCase):
    def setUp(self):
        self.x = np.array([(t1, inlet+5*p, p) for t1 in range(4, 21)
                           for inlet in range(18, 41) for p in (.2,.3,.4,.5,.6,.8,1.)])
        self.groups = [(float(a), float(b-5*p)) for a,b,p in self.x]
        self.samples = self.x, np.full(len(self.x), .15), self.groups, [(99.,104.)], 'SYN'
        self.limits = {'t1_c':[7.,9.], 'cw_inlet_c':[20.,38.]}

    def test_current_bounds_center_five_observed_chilled_groups(self):
        selected, record = select_training_samples(self.samples, self.limits)
        self.assertEqual(record['selected_t1_c'], [6.,7.,8.,9.,10.])
        self.assertEqual(record['selected_cw_inlet_c'], list(map(float, range(20,39))))
        self.assertEqual(len(selected[0]), 5*19*7)
        self.assertEqual(len(selected[0]), record['sample_count'])
        np.testing.assert_array_equal(selected[0], self.x[record['source_indices']])
        self.assertNotIn((99.,104.), selected[3])

    def test_broad_range_keeps_boundaries_and_spreads_at_most_five(self):
        values = temperature_groups(range(4,21), [4.,20.], maximum=5)
        self.assertEqual(values, [4.,8.,12.,16.,20.])
        self.assertEqual(temperature_groups(range(4,21), [7.2,9.2], maximum=5),
                         [6.,7.,8.,9.,10.])

    def test_sparse_temperatures_are_not_fabricated(self):
        self.assertEqual(temperature_groups([6.,8.,10.], [7.,9.], maximum=5),[6.,8.,10.])
        selected, record = select_training_samples(self.samples, {'t1_c':[7,9], 'cw_inlet_c':[20,42]})
        self.assertFalse(record['boundary_coverage']['cw_inlet_c']['upper'])
        self.assertEqual(record['selected_cw_inlet_c'][-1],40.)

    def test_condenser_inlet_not_outlet_filters_samples(self):
        selected, _ = select_training_samples(self.samples, {'t1_c':[7,9], 'cw_inlet_c':[26,28]})
        self.assertTrue(all(26 <= g[1] <= 28 for g in selected[2]))
        self.assertGreater(selected[0][:,1].max(),28.)

    def test_invalid_or_disjoint_ranges_stop(self):
        with self.assertRaisesRegex(ValueError,'缺失'):
            select_training_samples(self.samples, {})
        for bounds in ([10,7], [float('nan'),9], [7,float('inf')]):
            with self.assertRaises(ValueError):normalize_limits({'t1_c':bounds,'cw_inlet_c':[20,38]})
        with self.assertRaisesRegex(ValueError,'无交集'):
            select_training_samples(self.samples, {'t1_c':[30,40],'cw_inlet_c':[20,38]})

    def test_same_source_with_changed_setting_changes_signature_and_groups(self):
        _, first = select_training_samples(self.samples, self.limits)
        _, second = select_training_samples(self.samples, {'t1_c':[10,12],'cw_inlet_c':[20,38]})
        self.assertNotEqual(first['signature'],second['signature'])
        self.assertEqual(second['selected_t1_c'],[9.,10.,11.,12.,13.])

    def test_calibration_sample_scope_and_holdout_are_identical(self):
        selected, record = select_training_samples(self.samples, self.limits)
        base = SimpleNamespace(training_set=record)
        rebuilt = samples_for_model(base, self.samples)
        np.testing.assert_array_equal(rebuilt[0], selected[0])
        changed = list(self.samples);changed[1] = self.samples[1].copy()
        outside = sorted(set(range(len(self.x)))-set(record['source_indices']))
        changed[1][outside] = 99.
        np.testing.assert_array_equal(samples_for_model(base, tuple(changed))[1], selected[1])
        with self.assertRaisesRegex(ValueError,'不一致'):
            samples_for_model(base, subset_samples(self.samples,range(20)))

    def test_missing_inlet_cannot_be_silently_treated_as_outlet(self):
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'
            source.write_text('冷冻水出水温度,冷却水出水温度,部分负荷率,COP\n7,35,100,7\n')
            self.assertEqual(len(read_samples(source)[0]),1)
            with self.assertRaisesRegex(ValueError,'不能用出水温度代替'):
                read_samples(source,require_cw_inlet=True)

    def test_serial_only_rows_are_ignored_but_incomplete_data_is_rejected(self):
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'
            source.write_text('序号,型号名称,冷冻水出水温度,冷却水出水温度,部分负荷率,COP\n'
                              '1,A,7,35,100,7\n2,,,,,\n')
            self.assertEqual(len(read_samples(source)[0]), 1)
            source.write_text(source.read_text() + '3,A,7,35,50,\n')
            with self.assertRaisesRegex(ValueError, 'Row 4: invalid numeric input'):
                read_samples(source)

    def test_real_cache_rebuilds_when_system_temperature_settings_change(self):
        from engine.io.config import InputPaths, equipment_references
        from engine.models.train_chiller_models import build_models
        reference = equipment_references(InputPaths.from_project())['CH-01']
        with TemporaryDirectory() as directory:
            root=Path(directory);registry=root/'models/model_registry.json'
            paths=SimpleNamespace(root=root,model_registry=registry,chiller_model=root/'missing.json',
                model_for=lambda source:root/json.loads(registry.read_text(encoding='utf-8'))['models'][source.name]['model_file'])
            with patch('engine.models.train_chiller_models.equipment_references',return_value={'CH-01':reference}):
                self.assertEqual(build_models(paths,self.limits)[0]['action'],'trained')
                self.assertEqual(build_models(paths,self.limits)[0]['action'],'reused')
                shifted={'t1_c':[8.,10.], 'cw_inlet_c':[22.,36.]}
                self.assertEqual(build_models(paths,shifted)[0]['action'],'trained')
                self.assertEqual(build_models(paths,shifted)[0]['action'],'reused')
                data=json.loads(paths.model_for(reference['file']).read_text(encoding='utf-8'))
                self.assertEqual(data['training_set']['selected_t1_c'],[7.,8.,9.,10.,11.])
                self.assertEqual(data['training_set']['selected_cw_inlet_c'],list(map(float,range(22,37))))


if __name__ == '__main__':unittest.main()
