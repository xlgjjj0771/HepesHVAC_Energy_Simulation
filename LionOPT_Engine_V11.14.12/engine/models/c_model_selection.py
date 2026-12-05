"""Ordered C-grade candidates, retaining the existing accuracy gate."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from engine.models.train_chiller_model import C_MODEL_SEQUENCE, metrics, train


def load_candidate(data, source):
    from engine.models.model_interface import ChillerPredictor
    with TemporaryDirectory() as directory:
        path = Path(directory)/'candidate.json'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return ChillerPredictor.load(path, source)


def evaluate_candidate(data, source, samples, calibrations):
    from engine.models.model_quality import meets_c_segmentation_standard
    from engine.models.rated_models import calibrate_chiller
    predictor = load_candidate(data, source)
    checks = []
    if calibrations:
        for setting in calibrations:
            item = {'id': setting['id'], 'file': source, 'model_grade': 'C',
                    'power_model': predictor, 'model_reference_conditions': setting['reference'],
                    '额定COP': setting['target_cop'], '额定制冷量': setting['rated_capacity_kw']}
            calibrate_chiller(item, samples=samples)
            calibration = item['model_calibration']
            fit = calibration['source_fit_after_calibration']
            validation = calibration['independent_validation']
            checks.append({'id': setting['id'], 'source_fit': fit,
                           'validation': validation,
                           'passed': validation.get('status') == 'evaluated' and
                           meets_c_segmentation_standard(fit) and
                           meets_c_segmentation_standard(validation)})
    else:
        x, eir, _, _, _ = samples
        predicted = [predictor.cop(*map(float, row), max(1., float(row[2]))) for row in x]
        if any(value is None for value in predicted):
            raise ValueError('C级候选无法回代源性能点')
        fit = metrics(eir, np.array([1/value[0] for value in predicted]))
        validation = data.get('validation', {})
        checks.append({'source_fit': fit, 'validation': validation,
                       'passed': meets_c_segmentation_standard(fit) and
                       meets_c_segmentation_standard(validation)})
    return all(check['passed'] for check in checks), checks


def select_c_model(source, samples, calibrations=None):
    from engine.models.anchored_curve import build_anchored_curve
    from engine.models.piecewise_rsm import build_candidate
    from engine.models.model_quality import C_SEGMENTATION_STANDARD
    x, eir, groups, rated, name = samples
    attempts, selected = [], None
    methods = ('eir_poly2', 'eir_poly4', 'piecewise_quadratic_rsm', 'c_anchored_interpolation')
    with TemporaryDirectory() as directory:
        path = Path(directory)/'candidate.json'
        for method in methods:
            try:
                if method in {'eir_poly2', 'eir_poly4'}:
                    data = train(source, path, degree=2 if method == 'eir_poly2' else 4,
                                 samples=samples)
                elif method == 'piecewise_quadratic_rsm':
                    data = build_candidate(source, x, eir, groups, rated, name, force=True)
                    if data is None:
                        attempts.append({'method': method, 'passed': False,
                                         'reason': '没有满足辨识条件的分段二次候选'})
                        continue
                else:
                    data = build_anchored_curve(source, path, samples=samples)
                    data['predictor_type'] = method
                # Unmarked candidates are evaluated as fixed families. The final
                # policy is reselected inside each outer training fold separately.
                passed, checks = evaluate_candidate(data, source, samples, calibrations)
                attempts.append({'method': method, 'passed': passed,
                    'checks': [{'id': c.get('id'), 'passed': c['passed'],
                        'source_fit': {k: c['source_fit'][k] for k in
                                       ('cop_mape_percent', 'cop_p95_percent')},
                        'validation': {k: c['validation'][k] for k in
                            ('status', 'reason', 'cop_mape_percent', 'cop_p95_percent')
                            if k in c['validation']}} for c in checks]})
                selected = data
                if passed:
                    break
            except (ValueError, OverflowError, np.linalg.LinAlgError) as exc:
                attempts.append({'method': method, 'passed': False, 'reason': str(exc)})
    if selected is None:
        raise ValueError(f'{source.name}: 所有C级候选均无法建立有效模型')
    selected['model_selection'] = {**selected.get('model_selection', {}),
        'selected': selected['predictor_type'], 'selection_policy': C_MODEL_SEQUENCE,
        'segmentation_standard': C_SEGMENTATION_STANDARD,
        'calibrations': calibrations or [], 'attempts': attempts,
        'accuracy_gate_passed': attempts[-1]['passed']}
    return selected
