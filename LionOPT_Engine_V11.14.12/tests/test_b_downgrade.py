"""A failed C-grade sequence requires explicit confirmation before rebuilding B."""

from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine.io.config import InputPaths, load_plant
from engine.models.model_quality import assess_models, require_decision, ModelQualityRejected


class BDowngradeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths = InputPaths.from_project()
        cls.production = load_plant(cls.paths)

    def failed_plant(self, root):
        item = deepcopy(self.production['equipment']['CH-01'])
        data = json.loads((self.paths.root/item['model_file']).read_text())
        data['model_selection']['attempts'] = [
            {'method': method, 'passed': False, 'checks': [{'id':'CH-01','passed':False}]}
            for method in ('eir_poly2','eir_poly4','piecewise_quadratic_rsm','c_anchored_interpolation')]
        (root/'failed_c.json').write_text(json.dumps(data))
        item['model_file']='failed_c.json'
        return {'equipment':{'CH-01':item},'all_equipment':{'CH-01':item}}

    def test_four_failed_methods_are_marked_for_confirmation(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);plant=self.failed_plant(root)
            quality=assess_models(plant,root)
            self.assertTrue(quality['review_required'])
            self.assertTrue(quality['chillers']['CH-01']['downgrade_available'])
            with self.assertRaises(ModelQualityRejected) as caught:
                require_decision(quality)
            self.assertIn('是否降为B级模型',str(caught.exception))
            self.assertIs(caught.exception.quality,quality)

    def test_decline_and_old_error_acceptance_do_not_continue(self):
        from engine.models.model_quality import resolve_model_decision
        with TemporaryDirectory() as directory:
            root=Path(directory)
            for decision in (None,'1','2','no',''):
                plant=self.failed_plant(root)
                with self.subTest(decision=decision), self.assertRaises(ModelQualityRejected):
                    resolve_model_decision(plant,root,decision)
                self.assertEqual(plant['equipment']['CH-01']['model_grade'],'C')
                self.assertFalse((root/'models').exists())

    def test_confirm_rebuilds_and_calibrates_a_real_b_model(self):
        from engine.models.model_quality import resolve_model_decision
        with TemporaryDirectory() as directory:
            root=Path(directory);plant=self.failed_plant(root)
            before=plant['equipment']['CH-01']['power_model']
            quality,decision=resolve_model_decision(plant,root,'downgrade_to_b')
            item=plant['equipment']['CH-01']
            self.assertEqual(decision,'downgraded_to_b_by_user')
            self.assertEqual(item['model_grade'],'B')
            self.assertEqual(item['power_model'].predictor_type,'anchored_local')
            self.assertIsNot(item['power_model'],before)
            self.assertFalse(quality['review_required'])
            self.assertFalse(quality['chillers']['CH-01']['threshold_applicable'])
            self.assertTrue(item['model_downgrade']['confirmed_by_user'])
            self.assertEqual(len(item['model_downgrade']['c_attempts']),4)
            self.assertTrue((root/item['model_file']).is_file())
            self.assertTrue((root/'failed_c.json').is_file())
            ref=item['model_reference_conditions']
            self.assertAlmostEqual(item['power_model'].cop(ref['t1_c'],ref['t2_c'],1.,1.,
                                                          reference_conditions=ref)[0],item['额定COP'])
            self.assertIsNone(item['power_model'].cop(100.,110.,.5,1.,item['model_runtime_bounds']))

    def test_callback_receives_the_review_and_confirms_downgrade(self):
        from engine.models.model_quality import resolve_model_decision
        with TemporaryDirectory() as directory:
            root=Path(directory);plant=self.failed_plant(root)
            def confirm(quality):
                self.assertTrue(quality['chillers']['CH-01']['downgrade_available'])
                return 'downgrade_to_b'
            _,decision=resolve_model_decision(plant,root,confirm)
            self.assertEqual(decision,'downgraded_to_b_by_user')

    def test_incomplete_sequence_does_not_allow_downgrade(self):
        from engine.models.model_quality import resolve_model_decision
        with TemporaryDirectory() as directory:
            root=Path(directory);plant=self.failed_plant(root)
            data=json.loads((root/'failed_c.json').read_text())
            data['model_selection']['attempts'].pop()
            (root/'failed_c.json').write_text(json.dumps(data))
            plant['equipment']['CH-01']['model_calibration']['independent_validation']['status']='unavailable'
            with self.assertRaises(ModelQualityRejected):
                resolve_model_decision(plant,root,'downgrade_to_b')

    def test_failed_b_rebuild_cannot_start_dispatch_or_change_grade(self):
        from engine.models.model_quality import resolve_model_decision
        with TemporaryDirectory() as directory:
            root=Path(directory);plant=self.failed_plant(root)
            with patch('engine.models.anchored_curve.build_anchored_curve',side_effect=ValueError('bad B fit')):
                with self.assertRaises(ModelQualityRejected):
                    resolve_model_decision(plant,root,'downgrade_to_b')
            self.assertEqual(plant['equipment']['CH-01']['model_grade'],'C')

    def test_prompt_yes_and_default_no(self):
        from engine.runner import prompt_model_decision
        with TemporaryDirectory() as directory:
            root=Path(directory);quality=assess_models(self.failed_plant(root),root)
            with patch('builtins.input',return_value='2'),patch('sys.stderr',new_callable=StringIO) as output:
                self.assertEqual(prompt_model_decision(quality),'downgrade_to_b')
                self.assertIn('是否降为B级模型',output.getvalue())
                self.assertNotIn('接受大误差',output.getvalue())
            with patch('builtins.input',side_effect=EOFError),patch('sys.stderr',new_callable=StringIO):
                self.assertNotEqual(prompt_model_decision(quality),'downgrade_to_b')

    def test_passing_c_models_are_unchanged(self):
        from engine.models.model_quality import resolve_model_decision
        plant=deepcopy(self.production)
        _,decision=resolve_model_decision(plant,self.paths.root,'downgrade_to_b')
        self.assertEqual(decision,'passed')
        self.assertTrue(all(i['model_grade']=='C' for i in plant['equipment'].values() if i['kind']=='主机'))

    def test_run_modes_stops_or_reaches_scheduler_with_b_grade(self):
        from engine.runner import run_modes
        for decision in (None,'downgrade_to_b'):
            with TemporaryDirectory() as directory:
                root=Path(directory);plant=self.failed_plant(root)
                paths=SimpleNamespace(root=root,cooling_load_workbook=self.paths.cooling_load_workbook)
                def schedule(*args):
                    self.assertEqual(args[1]['equipment']['CH-01']['model_grade'],'B')
                    raise RuntimeError('reached B-grade scheduler')
                with patch('engine.runner.load_plant',return_value=plant), \
                     patch('engine.runner.read_intervals',return_value=([[{'hours':1.}]],[])), \
                     patch('engine.runner.schedule_strategy',side_effect=schedule) as scheduled:
                    if decision is None:
                        with self.assertRaises(ModelQualityRejected):run_modes(paths,['M1'],model_decision=decision)
                        scheduled.assert_not_called()
                    else:
                        with self.assertRaisesRegex(RuntimeError,'reached B-grade scheduler'):
                            run_modes(paths,['M1'],model_decision=decision)
                        scheduled.assert_called_once()


if __name__=='__main__':
    unittest.main()
