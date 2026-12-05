"""Group holdout of the fitting and rated-COP calibration pipeline."""

from math import isfinite

import numpy as np
from sklearn.linear_model import LinearRegression
from sklearn.preprocessing import PolynomialFeatures

from engine.models.model_interface import ChillerEIRModel, ChillerPredictor
from engine.models.train_chiller_model import carnot_calibration, metrics


METHOD = 'group-holdout-rated-calibration-v1'


def validate_after_calibration(base, x, eir, source_points, reference, target, source=None):
    """Fit/calibrate on training groups; score untouched groups before final refit."""
    pairs = sorted(set(source_points))
    indices = {pair: i for i, pair in enumerate(pairs)}
    # Known configuration anchors must not also be scored as unseen observations.
    anchor = np.all(np.isclose(x, [reference['t1_c'], reference['t2_c'], 1.],
                               atol=1e-8, rtol=0), axis=1)
    anchor_groups = {group for group, matched in zip(source_points, anchor) if matched}
    held = np.array([indices[group] % 5 == 0 and group not in anchor_groups
                     for group in source_points])
    if not held.any() or held.all():
        raise ValueError('校准后独立验证缺少可分离的训练/留出工况组')
    train_x, train_eir = x[~held], eir[~held]
    train_groups = [group for group, excluded in zip(source_points, held) if not excluded]
    degree = 4
    predictor = None
    source_name = getattr(base, 'source_file', None) or base.data['source_file']
    from engine.models.train_chiller_model import C_MODEL_SEQUENCE
    if getattr(base, 'selection_policy', None) == C_MODEL_SEQUENCE:
        from engine.models.c_model_selection import select_c_model, load_candidate
        if source is None:
            raise ValueError('C级候选流程独立验证缺少性能表来源')
        setting = {'id': base.name, 'reference': reference, 'target_cop': target,
                   'rated_capacity_kw': 1.}
        candidate = select_c_model(source, (train_x, train_eir, train_groups, [], base.name),
                                   [setting])
        predictor = load_candidate(candidate, source)
    elif base.predictor_type == 'c_anchored_interpolation':
        from engine.models.anchored_curve import _payload, AnchoredLocalPredictor
        if source is None:
            raise ValueError('C级插值独立验证缺少性能表来源')
        candidate = _payload(source, train_x, train_eir, train_groups, [], base.name)
        candidate['predictor_type'] = 'c_anchored_interpolation'
        predictor = AnchoredLocalPredictor(candidate)
    elif base.predictor_type == 'piecewise_quadratic_rsm':
        # Reselect knots using training groups only; the outer holdout is untouched.
        from engine.models.piecewise_rsm import build_candidate, PiecewiseRSMPredictor
        if source is None:
            raise ValueError('分段模型独立验证缺少性能表来源')
        candidate = build_candidate(source, train_x, train_eir, train_groups, [], base.name, force=True)
        if candidate is not None:
            predictor = PiecewiseRSMPredictor(candidate)
    elif base.primary is not None:
        degree = max(sum(power) for power, _ in base.primary.terms)
    else:
        raise ValueError('校准后独立验证不支持当前C级模型类型')
    center = (train_x.max(axis=0) + train_x.min(axis=0))/2
    scale = (train_x.max(axis=0) - train_x.min(axis=0))/2
    if np.any(scale <= 0):
        raise ValueError('校准后独立验证训练组缺少温度或PLR变化')
    if predictor is None:
        poly = PolynomialFeatures(degree=degree, include_bias=True)
        design = poly.fit_transform((train_x-center)/scale)
        if np.linalg.matrix_rank(design) != design.shape[1]:
            raise ValueError('校准后独立验证训练组EIR矩阵秩不足')
        coefficients = LinearRegression(fit_intercept=False).fit(design, train_eir).coef_
        calibration = carnot_calibration(train_x, train_eir, train_groups)
        bounds = {name: [float(train_x[:, i].min()), float(train_x[:, i].max())]
                  for i, name in enumerate(('t1_c', 't2_c', 'plr'))}
        primary = ChillerEIRModel(base.name, base.source_sha256, source_name,
            tuple(zip(map(float, center), map(float, scale))),
            tuple((tuple(map(int, power)), float(coefficient))
                  for power, coefficient in zip(poly.powers_, coefficients)), bounds, ())
        predictor = ChillerPredictor(base.name, base.source_sha256, source_name,
            bounds, (), tuple(map(tuple, calibration['eta_by_plr'])),
            calibration['rated_delta_c'], primary)
    if predictor.predictor_type == 'c_anchored_interpolation':
        center, scale = predictor._center, predictor._scale
    rated = predictor.cop(reference['t1_c'], reference['t2_c'], 1., 1.,
                          reference_conditions=reference)
    if rated is None or not isfinite(rated[0]) or rated[0] <= 0:
        raise ValueError('训练组模型无法在配置额定点校准')
    factor = float(target/rated[0])
    predicted = [predictor.cop(float(t1), float(t2), float(plr), max(1., float(plr)),
                               reference_conditions=reference) for t1, t2, plr in x[held]]
    if any(value is None or not isfinite(value[0]) or value[0] <= 0 for value in predicted):
        raise ValueError('校准后独立验证留出组存在无效COP预测')
    predicted_eir = np.array([1/(value[0]*factor) for value in predicted])
    held_indices = np.flatnonzero(held)
    return {'method': METHOD, 'status': 'evaluated',
        'split': 'whole (T1, condenser inlet) groups, sorted index mod 5 = 0; anchor groups train-only',
        'source_sha256': base.source_sha256, 'predictor_type': base.predictor_type,
        'selection_policy': getattr(base, 'selection_policy', None),
        'validation_predictor_type': predictor.predictor_type,
        'reference_conditions': dict(reference), 'target_cop': float(target),
        'calibration_factor_training': factor,
        'train_samples': int((~held).sum()), 'validation_samples': int(held.sum()),
        'train_groups': [list(group) for group in sorted(set(train_groups))],
        'validation_groups': [list(group) for group in sorted({g for g, h in zip(source_points, held) if h})],
        'anchor_groups_train_only': [list(group) for group in sorted(anchor_groups)],
        'training_normalization': [{'center': float(c), 'scale': float(s)} for c, s in zip(center, scale)],
        'estimator_samples': sum(predictor.uses_estimator(*map(float, row)) for row in x[held]),
        **metrics(eir[held], predicted_eir, x[held, 2]),
        'first_10_predictions': [{'source_data_index': int(index),
            't1_c': float(x[index, 0]), 't2_c': float(x[index, 1]), 'plr': float(x[index, 2]),
            'expected_cop': float(1/eir[index]), 'predicted_cop': float(1/value)}
            for index, value in zip(held_indices[:10], predicted_eir[:10])],
        'scope': 'group-holdout estimate of the calibrated training pipeline, not an external measured dataset'}
