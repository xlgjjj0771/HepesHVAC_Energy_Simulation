"""Dense chiller interpolation is the last gated C-grade candidate."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import csv
import unittest
from unittest.mock import patch

import numpy as np

from engine.models.anchored_curve import _payload, AnchoredLocalPredictor
from engine.models.calibrated_validation import validate_after_calibration
from engine.models.model_interface import ChillerPredictor
from engine.models.train_chiller_model import build_predictor


class CInterpolationTests(unittest.TestCase):
    def setUp(self):
        self.x = np.array([(t1, inlet+5*p, p) for t1 in (6., 7., 8., 9., 10.)
                           for inlet in (26., 28., 30., 32., 34., 36.)
                           for p in (.2, .3, .4, .5, .6, .8, 1.)])
        self.groups = [(a, b-5*p) for a, b, p in self.x]
        self.cop = 7.*np.exp(.02*(self.x[:, 0]-7)-.02*(self.x[:, 1]-35))
        self.reference = {'t1_c': 7., 't2_c': 35.}

    def test_c_interpolator_loads_anchors_and_runtime_boundaries(self):
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'; source.write_text('synthetic source')
            data = _payload(source, self.x, 1/self.cop, self.groups, [], 'synthetic')
            data['predictor_type'] = 'c_anchored_interpolation'
            path = Path(directory)/'model.json'; path.write_text(json.dumps(data))
            model = ChillerPredictor.load(path, source)
            for point, cop in zip(self.x[:10], self.cop[:10]):
                self.assertAlmostEqual(model.cop(*point, 1.)[0], cop)
            self.assertFalse(model.cop(8., 33., .5, 1.)[1])
            self.assertTrue(model.cop(8., 45., .5, 1.)[1])
            self.assertIsNone(model.cop(8., 45., .5, 1., {'t1_c':[6.,10.], 't2_c':[29.,40.]}))
            self.assertIsNone(model.cop(8., 33., 1.2, 1.1))

    def test_interpolation_holdout_does_not_read_held_labels(self):
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'; source.write_text('synthetic source')
            data = _payload(source, self.x, 1/self.cop, self.groups, [], 'synthetic')
            data['predictor_type'] = 'c_anchored_interpolation'
            base = AnchoredLocalPredictor(data)
            first = validate_after_calibration(base, self.x, 1/self.cop, self.groups,
                                                self.reference, 7., source)
            held = {tuple(g) for g in first['validation_groups']}
            changed = 1/self.cop.copy()
            changed[[g in held for g in self.groups]] *= .2
            second = validate_after_calibration(base, self.x, changed, self.groups,
                                                 self.reference, 7., source)
            self.assertEqual(first['calibration_factor_training'], second['calibration_factor_training'])
            np.testing.assert_allclose([p['predicted_cop'] for p in first['first_10_predictions']],
                                       [p['predicted_cop'] for p in second['first_10_predictions']])
            self.assertGreater(second['cop_mape_percent'], first['cop_mape_percent']+10.)

    def test_last_candidate_is_used_when_both_polynomials_and_piecewise_fail(self):
        # PLR oscillation cannot be represented by a global degree-2/4 polynomial.
        levels = {.2:4., .3:9., .4:4., .5:9., .6:4., .8:9., 1.:4.}
        cop = np.array([levels[p] for p in self.x[:, 2]]) * self.cop/7.
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'; source.write_text('synthetic source')
            with patch('engine.models.train_chiller_model.read_samples',
                       return_value=(self.x, 1/cop, self.groups, [], 'synthetic')), \
                 patch('engine.models.piecewise_rsm.build_candidate', return_value=None):
                data = build_predictor(source, Path(directory)/'model.json')
            self.assertEqual(data['predictor_type'], 'c_anchored_interpolation')
            self.assertEqual([a['method'] for a in data['model_selection']['attempts']],
                             ['eir_poly2','eir_poly4','piecewise_quadratic_rsm','c_anchored_interpolation'])

    def build_samples(self, eir, directory):
        source = Path(directory)/'source.csv'; source.write_text('synthetic source')
        with patch('engine.models.train_chiller_model.read_samples',
                   return_value=(self.x, eir, self.groups, [], 'synthetic')):
            return build_predictor(source, Path(directory)/'model.json')

    def test_quadratic_pass_stops_the_sequence(self):
        with TemporaryDirectory() as directory:
            data = self.build_samples(.15+.001*(self.x[:, 1]-32)**2, directory)
        self.assertEqual(data['degree'], 2)
        self.assertEqual(len(data['model_selection']['attempts']), 1)

    def test_quartic_is_tried_after_quadratic_fails(self):
        t1, t2, p = self.x.T
        eir = .15+5*(p-.6)**4+.001*(t1-8)**4+.00002*(t2-32)**4
        with TemporaryDirectory() as directory:
            data = self.build_samples(eir, directory)
        self.assertEqual(data['degree'], 4)
        self.assertEqual([a['method'] for a in data['model_selection']['attempts']],
                         ['eir_poly2','eir_poly4'])

    def test_piecewise_pass_prevents_interpolation(self):
        from engine.models.piecewise_rsm import fit
        from engine.models.train_chiller_model import carnot_calibration
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'; source.write_text('synthetic source')
            data = _payload(source, self.x, 1/self.cop, self.groups, [], 'synthetic')
            data.update(schema_version=1, predictor_type='piecewise_quadratic_rsm',
                        knots=[.5], segment_count=2,
                        coefficients=fit(self.x,self.cop,[.5]).tolist(),
                        carnot_calibration=carnot_calibration(self.x,1/self.cop,self.groups))
            def evaluate(candidate, *args):
                return candidate['predictor_type']=='piecewise_quadratic_rsm', []
            with patch('engine.models.c_model_selection.evaluate_candidate', side_effect=evaluate), \
                 patch('engine.models.piecewise_rsm.build_candidate', return_value=data):
                selected = self.build_samples(1/self.cop, directory)
            self.assertEqual(selected['predictor_type'], 'piecewise_quadratic_rsm')
            self.assertEqual(len(selected['model_selection']['attempts']),3)

    def test_entire_selection_is_repeated_without_outer_holdout_labels(self):
        from engine.models.train_chiller_model import C_MODEL_SEQUENCE
        from engine.models.c_model_selection import select_c_model
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv'; source.write_text('synthetic source')
            data = _payload(source,self.x,1/self.cop,self.groups,[],'synthetic')
            data.update(predictor_type='c_anchored_interpolation',
                        model_selection={'selection_policy':C_MODEL_SEQUENCE})
            base = AnchoredLocalPredictor(data)
            with patch('engine.models.c_model_selection.select_c_model', wraps=select_c_model) as select:
                first = validate_after_calibration(base,self.x,1/self.cop,self.groups,
                                                   self.reference,7.,source)
            passed_groups = set(select.call_args.args[1][2])
            held = {tuple(g) for g in first['validation_groups']}
            self.assertFalse(passed_groups & held)
            changed = 1/self.cop.copy();changed[[g in held for g in self.groups]] *= .2
            second = validate_after_calibration(base,self.x,changed,self.groups,self.reference,7.,source)
            self.assertEqual(first['calibration_factor_training'],second['calibration_factor_training'])
            np.testing.assert_allclose([p['predicted_cop'] for p in first['first_10_predictions']],
                                       [p['predicted_cop'] for p in second['first_10_predictions']])

    def test_failed_interpolation_keeps_the_c_grade_gate(self):
        from engine.models.model_quality import assess_models, require_decision, ModelQualityRejected
        from engine.models.calibrated_validation import METHOD
        with TemporaryDirectory() as directory:
            source = Path(directory)/'source.csv';source.write_text('synthetic source')
            data = _payload(source,self.x,1/self.cop,self.groups,[],'synthetic')
            data['predictor_type']='c_anchored_interpolation'
            (Path(directory)/'model.json').write_text(json.dumps(data))
            validation={'status':'evaluated','method':METHOD,'source_sha256':data['source_sha256'],
                        'predictor_type':data['predictor_type'],'reference_conditions':self.reference,
                        'target_cop':7.,'train_samples':100,'validation_samples':20,
                        'cop_mape_percent':15.,'cop_p95_percent':25.}
            item={'id':'CH','kind':'主机','备用设备':'否','file':source,'model_file':'model.json',
                  'model_grade':'C','power_model':AnchoredLocalPredictor(data),
                  'model_calibration':{'reference_conditions':self.reference,'target_cop':7.,
                       'independent_validation':validation,
                       'source_fit_after_calibration':{'cop_mape_percent':0.,'cop_p95_percent':0.}}}
            quality=assess_models({'equipment':{'CH':item}},Path(directory))
            self.assertTrue(quality['chillers']['CH']['threshold_applicable'])
            with self.assertRaises(ModelQualityRejected):require_decision(quality)

    def test_sparse_b_grade_is_unchanged(self):
        with TemporaryDirectory() as directory:
            source=Path(directory)/'source.csv';source.write_text('sparse source')
            with patch('engine.models.train_chiller_model.read_samples',
                       return_value=(self.x[:7],1/self.cop[:7],self.groups[:7],[],'sparse')), \
                 patch('engine.models.anchored_curve.read_samples',
                       return_value=(self.x[:7],1/self.cop[:7],self.groups[:7],[],'sparse')):
                data=build_predictor(source,Path(directory)/'model.json')
            self.assertEqual(data['predictor_type'],'anchored_local')

    def test_cache_is_rebuilt_when_rated_configuration_changes(self):
        from types import SimpleNamespace
        from engine.io.config import InputPaths, equipment_references
        from engine.models.train_chiller_models import build_models
        reference = equipment_references(InputPaths.from_project())['CH-01']
        with TemporaryDirectory() as directory:
            root=Path(directory)
            registry=root/'models/model_registry.json'
            def model_for(source):
                return root/json.loads(registry.read_text(encoding='utf-8'))['models'][source.name]['model_file']
            paths=SimpleNamespace(root=root,model_registry=registry,
                                  chiller_model=root/'missing.json',model_for=model_for)
            with patch('engine.models.train_chiller_models.equipment_references',
                       return_value={'CH-01':reference}):
                self.assertEqual(build_models(paths, {'t1_c':[7.,9.], 'cw_inlet_c':[20.,38.]})[0]['action'],'trained')
                self.assertEqual(build_models(paths, {'t1_c':[7.,9.], 'cw_inlet_c':[20.,38.]})[0]['action'],'reused')
                reference['额定COP']*=1.01
                self.assertEqual(build_models(paths, {'t1_c':[7.,9.], 'cw_inlet_c':[20.,38.]})[0]['action'],'trained')

    def test_unmocked_sequence_reaches_interpolation_and_passes_calibrated_validation(self):
        from engine.models.rated_models import calibrate_chiller
        plrs=(.1,.18,.26,.34,.42,.5,.58,.66,.74,.82,.9,1.)
        with TemporaryDirectory() as directory:
            source=Path(directory)/'synthetic.csv'
            with source.open('w',newline='') as stream:
                writer=csv.writer(stream)
                writer.writerow(['冷冻水出水温度/CHWOutlet','冷却水出水温度/CWOutlet',
                                 '部分负荷率/PLRPercent','COP','冷却水进水温度/CWInlet'])
                for t1 in (6.,7.,8.,9.,10.):
                    for inlet in (26.,28.,30.,32.,34.,36.):
                        for i,p in enumerate(plrs):
                            cop=(4. if i%2==0 else 9.)*np.exp(.02*(t1-7)-.02*(inlet+5-35))
                            writer.writerow([t1,inlet+5,p*100,cop,inlet])
            setting={'id':'SYN','reference':self.reference,'target_cop':9.,'rated_capacity_kw':100.}
            output=Path(directory)/'model.json'
            data=build_predictor(source,output,calibrations=[setting])
            self.assertEqual(data['predictor_type'],'c_anchored_interpolation')
            self.assertEqual([a['passed'] for a in data['model_selection']['attempts']],
                             [False,False,False,True])
            item={'id':'SYN','file':source,'power_model':ChillerPredictor.load(output,source),
                  'model_grade':'C','model_reference_conditions':self.reference,
                  '额定COP':9.,'额定制冷量':100.}
            calibrate_chiller(item)
            validation=item['model_calibration']['independent_validation']
            self.assertEqual(validation['status'],'evaluated')
            self.assertLessEqual(validation['cop_mape_percent'],5.)


if __name__ == '__main__':
    unittest.main()
