"""Equipment models and configuration-priority rated-point calibration."""

import hashlib
import json
from math import isfinite

from engine.models.model_interface import ChillerPredictor


def positive(item, name):
    try:
        value = float(item[name])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{item['id']}: 额定点校准缺少有效参数 {name}") from exc
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{item['id']}: {name} 必须为正有限数")
    return value


PUMP_HEAD_COEFFICIENTS = (1.155175, .053422, -.134794, -.072872)
PUMP_HEAD_NORMALIZATION = 1.000931


def pump_head_ratio(x):
    return sum(c*x**i for i, c in enumerate(PUMP_HEAD_COEFFICIENTS))/PUMP_HEAD_NORMALIZATION


def pump_curve(item, flow):
    x = flow / item['rated_flow_m3h']
    head = item['rated_head_m'] * pump_head_ratio(x)
    eta = .8103 * (1 - ((x - .95)/.95)**2 if x <= .95 else 1 - (x - .95)**2)
    return head, eta


def build_pump(item):
    item['rated_flow_m3h'] = positive(item, '额定流量')
    item['rated_head_m'] = positive(item, '额定扬程')
    low, high = (positive(item, name) for name in ('工频最小流量', '工频最大流量'))
    rated = item['rated_flow_m3h']
    if not low < high or not low <= rated <= high:
        raise ValueError(f"{item['id']}: 额定流量须在工频最小/最大流量内")
    points = []
    for flow in sorted({low, rated, high}):
        head, eta = pump_curve(item, flow)
        if head <= 0 or not 0 < eta <= 1:
            raise ValueError(f"{item['id']}: 工频流量边界超出A级模型正扬程/正效率范围")
        points.append((flow, head, 1000 * 9.80665 * flow * head / 3600000 / eta))
    item['points'] = points  # Boundary/signature interface; inference is analytic.
    item['efficiency_points'] = [(q, pump_curve(item, q)[1], pump_curve(item, q)[1])
                                 for q, _, _ in points]
    item['model_grade'] = 'A'
    item['model_calibration'] = {'rated_flow_m3h': rated,
                               'target_head_m': item['rated_head_m'],
                               'predicted_head_m': pump_curve(item, rated)[0],
                               'eta_max': .8103, 'head_normalization': 1.000931}


def build_chiller(item, reference, runtime_bounds, root):
    if reference is None:
        raise ValueError(f"{item['id']}: A级主机需要额定冷冻水出水/冷却水出水温度")
    rated_cop = positive(item, '额定COP')
    positive(item, '额定制冷量')
    from engine.models.chiller_coefficients import chiller_class, coefficients, peak_migrations, peak_plr_at
    chiller_type = chiller_class(item)
    _, curvature, sensitivity = coefficients()[chiller_type]
    peak = peak_plr_at(chiller_type, reference['t1_c'], reference['t2_c'])
    model = {'peak_plr': peak, 'peak_cop': rated_cop * (1 + curvature * (1 - peak)**2),
             'part_load_curvature': curvature, 'lift_sensitivity_per_c': sensitivity,
             'minimum_cop': min(2., rated_cop)}
    if chiller_type in peak_migrations():
        model['peak_plr_migration'] = peak_migrations()[chiller_type]
    payload = {'schema_version': 1, 'model_grade': 'A', 'model_name': item['id'] + '_rated_peak',
               'chiller_class': chiller_type,
               'source_file': item['file'].name if item['file'] else None,
               'rated_capacity_kw': item['额定制冷量'], 'reference_conditions': reference,
               'training_bounds': {**runtime_bounds, 'plr': [1., 1.]},
               'predictor_type': 'single_point_peak', 'single_point_model': model}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    source_digest = hashlib.sha256(item['file'].read_bytes()).hexdigest() if item['file'] else digest
    payload['source_sha256'] = source_digest
    payload['configuration_sha256'] = digest
    # Equipment IDs are user input: use a digest for the artifact basename.
    path = root / 'models' / f'rated_{digest[:16]}_predictor.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    item['power_model'] = ChillerPredictor(payload['model_name'], source_digest, payload['source_file'],
        payload['training_bounds'], (), (), 5., single_point_model=model)
    item['model_file'] = str(path.relative_to(root))
    item['model_grade'] = 'A'
    item['chiller_class'] = chiller_type
    item['model_calibration'] = {'rated_capacity_kw': item['额定制冷量'],
        'target_cop': rated_cop, 'predicted_cop': item['power_model'].cop(
            reference['t1_c'], reference['t2_c'], 1., 1., reference_conditions=reference)[0],
        'scope': 'before equipment degradation; off-rating accuracy unverified'}


def calibrate_tower(item, rho_water, rho_air):
    from engine.models.power_models import C1, C2, C3, tower_capacity_kw
    hot, cold, wet = (item[key] for key in ('rated_hot_c', 'rated_cw_outlet_c', 'rated_wet_bulb_c'))
    if not all(isfinite(v) for v in (hot, cold, wet)) or not hot > cold > wet:
        raise ValueError(f"{item['id']}: 额定进塔水温须大于出塔水温且出塔水温须大于湿球温度")
    # Calibration is independent of the user's ageing/capacity multiplier.
    # 额定点始终用内置基准系数校准，使可配置系数 c1/c2/c3 直接作用于运行工况：
    # c1 缩小即等比降低换热量，而默认值下结果与既有版本完全一致。
    raw = tower_capacity_kw({**item, 'tower_capacity_factor': 1., 'calibration_factor': 1.,
                             'tower_c1': C1, 'tower_c2': C2, 'tower_c3': C3},
                           item['rated_water_m3h'], 1., hot, wet, rho_water, rho_air)
    if not isfinite(raw) or raw <= 0:
        raise ValueError(f"{item['id']}: 无法进行冷却塔额定点校准")
    item['calibration_factor'] = item['rated_rejection_kw'] / raw
    item['model_grade'] = item.get('model_grade', 'A')
    item['model_calibration'] = {'target_rejection_kw': item['rated_rejection_kw'],
        'uncalibrated_rejection_kw': raw, 'calibration_factor': item['calibration_factor'],
        'target_outlet_c': cold,
        'predicted_outlet_c': hot - raw * item['calibration_factor'] / (1.163 * item['rated_water_m3h'])}


class CalibratedChiller:
    """Keep the fitted shape; anchor baseline COP before applying degradation."""

    def __init__(self, base, factor):
        self.base = base
        self.factor = factor

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "base"), name)

    def cop(self, t1, t2, plr, maximum_plr, runtime_bounds=None,
            reference_conditions=None, cop_multiplier=1.):
        result = self.base.cop(t1, t2, plr, maximum_plr, runtime_bounds,
                               reference_conditions, 1.)
        if result is None:
            return None
        return result[0] * self.factor * cop_multiplier, result[1]


def calibrate_chiller(item, samples=None):
    reference = item['model_reference_conditions']
    if reference is None:
        raise ValueError(f"{item['id']}: 全局额定点校准需要逐台额定出水温度")
    target = positive(item, '额定COP')
    base = item['power_model']
    value = base.cop(reference['t1_c'], reference['t2_c'], 1., 1.,
                     reference_conditions=reference)
    if value is None or not isfinite(value[0]) or value[0] <= 0:
        raise ValueError(f"{item['id']}: 原模型无法在配置额定点计算COP")
    if base.predictor_type == 'anchored_local':
        from engine.models.chiller_coefficients import coefficients, peak_plr_at
        kind = item['chiller_class']
        _, curvature, sensitivity = coefficients()[kind]
        measured = base.data['t2_identified']
        prior = {'type': kind, 't1_sensitivity': sensitivity,
                 't2_sensitivity': base.data['t2_sensitivity'] if measured else sensitivity,
                 't2_source': 'measured groups' if measured else 'type prior',
                 'peak_plr': peak_plr_at(kind, reference['t1_c'], reference['t2_c']),
                 'curvature': curvature}
        item['power_model'] = base.with_rated_anchor(reference, target, prior)
        factor = 1.
    else:
        item['power_model'] = CalibratedChiller(base, target/value[0])
        factor = target/value[0]
    item['model_calibration'] = {'rated_capacity_kw': positive(item, '额定制冷量'),
        'target_cop': target, 'uncalibrated_cop': value[0], 'calibration_factor': factor,
        'predicted_cop': item['power_model'].cop(reference['t1_c'], reference['t2_c'],
                                               1., 1., reference_conditions=reference)[0],
        'reference_conditions': reference, 'scope': 'before equipment degradation'}
    if base.predictor_type == 'anchored_local':
        key = (round(float(reference['t1_c']), 8), round(float(reference['t2_c']), 8), 1.)
        original = base.source_lookup.get(key)
        item['model_calibration'].update({'method': 'local rated anchor; source points preserved',
            'prior': prior, 'source_rated_conflict': original is not None and abs(original-target)>1e-8,
            'source_rated_cop': original})
    from engine.models.train_chiller_model import read_samples, metrics
    import numpy as np
    x, expected_eir, source_points, _, _ = samples if samples is not None else read_samples(item['file'])
    from engine.models.training_window import samples_for_model, training_record
    record = training_record(base) if item.get('model_grade') == 'C' else None
    if samples is None and record is not None:
        x, expected_eir, source_points, _, _ = samples_for_model(
            base, (x, expected_eir, source_points, [], base.name))
    if record is not None:
        item['model_calibration']['training_set'] = record
    predicted = [item['power_model'].cop(float(t1), float(t2), float(plr), max(1., float(plr)),
                  reference_conditions=reference) for t1, t2, plr in x]
    if any(value is None for value in predicted):
        raise ValueError(f"{item['id']}: 校准模型无法回代性能样本")
    item['model_calibration']['source_fit_after_calibration'] = metrics(
        expected_eir, np.asarray([1/value[0] for value in predicted]), x[:, 2])
    item['model_calibration']['accuracy_note'] = '回代误差，不等同独立验证误差'
    if item.get('model_grade') == 'C':
        from engine.models.calibrated_validation import validate_after_calibration
        try:
            validation = validate_after_calibration(base, x, expected_eir, source_points,
                                                   reference, target, item['file'])
        except (ValueError, OverflowError, np.linalg.LinAlgError) as exc:
            validation = {'status': 'unavailable', 'reason': str(exc)}
        if record is not None:
            validation['training_set_signature'] = record['signature']
        item['model_calibration']['independent_validation'] = validation


def calibrate_pump_points(item, points):
    from engine.models.pump_lookup import interpolate
    rated = positive(item, '额定流量')
    head = positive(item, '额定扬程')
    source_flow = item.get('source_rated_flow_m3h', rated)
    source = interpolate(points, source_flow)
    if source is None or source[0] <= 0:
        raise ValueError(f"{item['id']}: 原泵曲线不覆盖可识别的额定基准点")
    flow_scale, head_scale = rated/source_flow, head/source[0]
    calibrated = [(q*flow_scale, h*head_scale, p*flow_scale*head_scale) for q, h, p in points]
    item['model_calibration'] = {'rated_flow_m3h': rated, 'target_head_m': head,
        'predicted_head_m': interpolate(calibrated, rated)[0],
        'source_rated_flow_m3h': source_flow, 'source_rated_head_m': source[0],
        'flow_scale': flow_scale, 'head_scale': head_scale,
        'efficiency_policy': 'preserve source pump-shaft efficiency; motor/VFD applied separately'}
    return calibrated
