"""Check quartic fitting and production operating-temperature training scope."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from engine.models.train_chiller_model import train


class QuarticChillerTests(unittest.TestCase):
    def test_recovers_fourth_order_surface_at_unseen_points(self):
        x = np.array([(t1, t2, plr)
                      for t1 in (6., 7., 8., 9., 10.)
                      for t2 in (29., 31., 33., 35., 36.)
                      for plr in (.2, .3, .4, .5, .6, .8, 1.)])

        def eir(points):
            t1, t2, plr = points.T
            return (.15 + .000002*(t2-30)**4 + .2*(plr-.65)**4
                    + .00001*(t1-7)**4 + .00002*(t1-7)*(t2-30))

        pairs = [(t1, t2) for t1, t2, _ in x]
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'source.csv'
            source.write_text('analytic quartic fixture')
            with patch('engine.models.train_chiller_model.read_samples',
                       return_value=(x, eir(x), pairs, [], 'analytic')):
                model = train(source, Path(directory) / 'model.json')
        probes = np.array([(6.5, 30., .35), (8.5, 34., .75), (9.5, 35.5, .9)])
        normalized = (probes - np.array([v['center'] for v in model['normalization']]))
        normalized /= np.array([v['scale'] for v in model['normalization']])
        powers = np.array(model['exponents'])
        design = np.prod(normalized[:, None, :] ** powers[None, :, :], axis=2)
        np.testing.assert_allclose(design @ model['coefficients'], eir(probes),
                                   rtol=1e-9, atol=1e-11)
        self.assertEqual(model['degree'], 4)
        self.assertEqual(model['predictor_type'], 'eir_poly4')

    def test_current_models_use_configured_temperature_neighborhood(self):
        # The new local training policy intentionally supersedes the V8.2
        # whole-source coefficient/error identity assertion.
        from engine.io.config import InputPaths, load_plant
        from engine.models.model_quality import assess_models
        from engine.models.training_window import configured_limits
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        quality = assess_models(plant, paths.root)
        self.assertFalse(quality['review_required'])
        for item in quality['chillers'].values():
            record = item['rated_calibration']['training_set']
            self.assertEqual(record['selected_t1_c'], [6., 7., 8., 9., 10.])
            self.assertEqual(record['system_temperature_limits'], configured_limits(paths))
            validation = item['validation']['validation_after_calibration']
            self.assertEqual(validation['training_set_signature'], record['signature'])
            self.assertEqual(validation['train_samples']+validation['validation_samples'],
                             record['sample_count'])


if __name__ == '__main__':
    unittest.main()
