"""Overall COP acceptance and the remaining independent-validation gate."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from engine.models.model_quality import assess_models


class OverallModelQualityTests(unittest.TestCase):
    def assess(self, split, *, fit=None, factor=1., independent=None):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            payload = {} if split is None else {'validation': split}
            payload['source_sha256'] = 'test-source'
            (root / 'model.json').write_text(json.dumps(payload))
            chiller = {
                'id': 'CH-01', 'kind': '主机', '备用设备': '否', 'model_grade': 'C',
                'file': Path('source.xlsx'), 'model_file': 'model.json',
                'power_model': SimpleNamespace(predictor_type='eir_poly4+calibrated_carnot'),
                '最小负荷率': 20., '最大负荷率': 100.,
                'model_calibration': {'calibration_factor': factor,
                                      'target_cop': 6.,
                                      'reference_conditions': {'t1_c': 7., 't2_c': 35.},
                                      'source_fit_after_calibration': fit},
            }
            if independent is not None:
                chiller['model_calibration']['independent_validation'] = independent
            return assess_models({'equipment': {'CH-01': chiller}}, root)

    def test_high_plr_errors_are_diagnostic_only(self):
        split = {'cop_mape_percent': 2., 'cop_p95_percent': 4.,
                 'plr_groups': [{'plr': .2, 'cop_mape_percent': 50., 'cop_p95_percent': 90.}]}
        report = self.assess(split, fit=split)
        self.assertFalse(report['review_required'])
        self.assertEqual(report['chillers']['CH-01']['validation']['validation'], split)

    def test_plr_metrics_are_not_required(self):
        self.assertFalse(self.assess({'cop_mape_percent': 2., 'cop_p95_percent': 4.})['review_required'])

    def test_overall_errors_still_block(self):
        report = self.assess({'cop_mape_percent': 6., 'cop_p95_percent': 9.})
        self.assertTrue(report['review_required'])

    def test_either_overall_metric_at_limit_passes(self):
        for mape, p95 in ((5., 9.), (9., 5.)):
            with self.subTest(mape=mape, p95=p95):
                self.assertFalse(self.assess({'cop_mape_percent': mape,
                                              'cop_p95_percent': p95})['review_required'])

    def test_missing_independent_validation_still_blocks(self):
        report = self.assess(None, fit={'cop_mape_percent': 1., 'cop_p95_percent': 2.})
        self.assertTrue(report['review_required'])

    def test_changed_calibration_still_requires_revalidation(self):
        report = self.assess({'cop_mape_percent': 2., 'cop_p95_percent': 4.}, factor=1.04)
        self.assertTrue(report['review_required'])
        self.assertTrue(any('重新验证' in reason for reason in report['chillers']['CH-01']['reasons']))

    def independent(self, mape=2., p95=4.):
        from engine.models.calibrated_validation import METHOD
        return {'method': METHOD, 'status': 'evaluated', 'source_sha256': 'test-source',
                'predictor_type': 'eir_poly4+calibrated_carnot', 'target_cop': 6.,
                'reference_conditions': {'t1_c': 7., 't2_c': 35.},
                'train_samples': 80, 'validation_samples': 20,
                'cop_mape_percent': mape, 'cop_p95_percent': p95}

    def test_current_calibrated_validation_replaces_old_metrics(self):
        report = self.assess({'cop_mape_percent': 9., 'cop_p95_percent': 12.},
                             factor=1.04, independent=self.independent())
        self.assertFalse(report['review_required'])

    def test_calibrated_validation_failure_still_blocks(self):
        report = self.assess({'cop_mape_percent': 1., 'cop_p95_percent': 2.},
                             factor=1.04, independent=self.independent(6., 9.))
        self.assertTrue(report['review_required'])

    def test_stale_calibrated_validation_is_rejected(self):
        for key, value in (('source_sha256', 'old-source'), ('target_cop', 7.),
                           ('predictor_type', 'eir_poly2+calibrated_carnot'), ('selection_policy', 'old'),
                           ('training_set_signature', 'old-sample-scope'),
                           ('reference_conditions', {'t1_c': 8., 't2_c': 35.})):
            with self.subTest(binding=key):
                independent = self.independent()
                independent[key] = value
                report = self.assess({'cop_mape_percent': 1., 'cop_p95_percent': 2.},
                                     factor=1.04, independent=independent)
                self.assertTrue(report['review_required'])


if __name__ == '__main__':
    unittest.main()
