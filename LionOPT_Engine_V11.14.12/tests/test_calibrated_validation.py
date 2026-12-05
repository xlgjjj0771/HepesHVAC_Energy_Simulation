"""Leakage, anchor exclusion and actual calibrated-model validation checks."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch
from pathlib import Path

import numpy as np

from engine.io.config import InputPaths, load_plant
from engine.models.calibrated_validation import METHOD, validate_after_calibration
from engine.models.model_quality import assess_models


class CalibratedValidationTests(unittest.TestCase):
    def setUp(self):
        self.groups = [(t1, inlet) for t1 in (6., 7., 8., 9., 10.)
                       for inlet in (26., 28., 30., 32., 34., 36.)
                       for _ in (.2, .3, .4, .5, .6, .8, 1.)]
        self.x = np.array([(t1, inlet+5*plr, plr) for t1 in (6., 7., 8., 9., 10.)
                           for inlet in (26., 28., 30., 32., 34., 36.)
                           for plr in (.2, .3, .4, .5, .6, .8, 1.)])
        self.eir = self.surface(self.x)
        # Only the chosen model family is reused, never these full-fit coefficients.
        self.base = SimpleNamespace(name='analytic', source_file='analytic.csv',
            source_sha256='analytic-source', predictor_type='eir_poly4+calibrated_carnot',
            primary=SimpleNamespace(terms=(((4, 0, 0), 999.),)))
        self.reference = {'t1_c': 7., 't2_c': 35.}
        self.target = float(1/self.surface(np.array([[7., 35., 1.]]))[0])

    @staticmethod
    def surface(x):
        t1, t2, plr = x.T
        return .15+.00002*(t1-8)**2+.0002*(t2-32)**2+.03*(plr-.7)**4

    def validate(self, eir=None, reference=None, target=None):
        return validate_after_calibration(self.base, self.x,
            self.eir if eir is None else eir, self.groups,
            self.reference if reference is None else reference,
            self.target if target is None else target)

    def test_group_separation_and_training_only_normalization(self):
        result = self.validate()
        train = {tuple(group) for group in result['train_groups']}
        held = {tuple(group) for group in result['validation_groups']}
        self.assertFalse(train & held)
        self.assertEqual(train | held, set(self.groups))
        training = self.x[[group in train for group in self.groups]]
        np.testing.assert_allclose([v['center'] for v in result['training_normalization']],
                                   (training.max(axis=0)+training.min(axis=0))/2)
        self.assertEqual(result['train_samples']+result['validation_samples'], len(self.x))

    def test_holdout_labels_cannot_change_fit_or_calibration(self):
        original = self.validate()
        held = {tuple(group) for group in original['validation_groups']}
        changed = self.eir.copy()
        changed[[group in held for group in self.groups]] *= .25
        result = self.validate(eir=changed)
        self.assertEqual(original['training_normalization'], result['training_normalization'])
        self.assertAlmostEqual(original['calibration_factor_training'],
                               result['calibration_factor_training'], places=12)
        np.testing.assert_allclose([p['predicted_cop'] for p in original['first_10_predictions']],
                                   [p['predicted_cop'] for p in result['first_10_predictions']])
        self.assertGreater(abs(result['cop_mape_percent']-original['cop_mape_percent']), 1.)

    def test_anchor_moves_entire_group_to_training(self):
        reference = {'t1_c': 6., 't2_c': 31.}
        target = float(1/self.surface(np.array([[6., 31., 1.]]))[0])
        result = self.validate(reference=reference, target=target)
        self.assertIn([6., 26.], result['anchor_groups_train_only'])
        self.assertIn([6., 26.], result['train_groups'])
        self.assertNotIn([6., 26.], result['validation_groups'])

    def test_unseparable_data_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '训练/留出工况组'):
            validate_after_calibration(self.base, self.x[:7], self.eir[:7], self.groups[:7],
                                       self.reference, self.target)

    def test_piecewise_reselection_sees_training_groups_only(self):
        from engine.models.piecewise_rsm import PiecewiseRSMPredictor
        base = PiecewiseRSMPredictor({'model_name': 'analytic', 'source_file': 'analytic.csv',
                                     'source_sha256': 'analytic-source'})
        with patch('engine.models.piecewise_rsm.build_candidate', return_value=None) as select:
            result = validate_after_calibration(base, self.x, self.eir, self.groups,
                self.reference, self.target, Path('analytic.csv'))
        passed_groups = set(select.call_args.args[3])
        self.assertEqual(passed_groups, {tuple(group) for group in result['train_groups']})
        self.assertFalse(passed_groups & {tuple(group) for group in result['validation_groups']})
        self.assertEqual(result['validation_predictor_type'], 'eir_poly4+calibrated_carnot')

    def test_current_three_chillers_pass_calibrated_validation(self):
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        quality = assess_models(plant, paths.root)
        self.assertFalse(quality['review_required'])
        self.assertEqual(len(quality['chillers']), 3)
        for identifier, item in quality['chillers'].items():
            with self.subTest(chiller=identifier):
                self.assertEqual(item['status'], 'pass')
                validation = item['validation']['validation_after_calibration']
                self.assertEqual(validation['method'], METHOD)
                self.assertLessEqual(min(validation['cop_mape_percent'], validation['cop_p95_percent']), 5.)
                self.assertGreater(validation['validation_samples'], 0)


if __name__ == '__main__':
    unittest.main()
