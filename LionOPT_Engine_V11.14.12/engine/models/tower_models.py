"""Identify cooling-tower UA curves from measured operating points.

The C model uses Merkel counterflow effectiveness with Scheier's three UA
modifiers. Ambient pressure is fixed at 101325 Pa because the source tables
do not supply site pressure; free convection is outside this plant's fan-on
dispatch interface.
"""

import csv
from collections import defaultdict
from itertools import combinations
from math import exp, isfinite, log, log1p

import numpy as np
from openpyxl import load_workbook
from scipy.optimize import brentq


WATER_FACTOR = 1.163
PRESSURE_PA = 101325.
FIELDS = {
    'wet': {'进风湿球温度', '湿球温度', '进风湿球', 'wetbulb', 'wetbulb_c'},
    'hot': {'进塔水温', '进水温度', '进水温度℃', 'water_inlet_c'},
    'cold': {'出塔水温', '出水温度', '出水温度℃', 'water_outlet_c'},
    'water': {'冷却水量', '水量', '水量m3/h', 'water_flow_m3h'},
    'air': {'风机风量', '风量', '风量m3/h', 'air_flow_m3h'},
}


def read_tower_points(source):
    if source.suffix.lower() == '.csv':
        with source.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.reader(stream))
    else:
        book = load_workbook(source, read_only=True, data_only=True)
        rows = list(book.active.values)
        book.close()
    header = None
    for index, row in enumerate(rows):
        labels = [str(value or '').strip().replace(' ', '').lower() for value in row]
        found = {key: next((j for j, label in enumerate(labels) if label in names), None)
                 for key, names in FIELDS.items()}
        if all(value is not None for value in found.values()):
            header = index, found
            break
    if header is None:
        return []  # Legacy rated-point sheet.
    index, columns = header
    points = []
    for number, row in enumerate(rows[index + 1:], index + 2):
        values = [row[j] if j < len(row) else None for j in columns.values()]
        if all(value in (None, '') for value in values):
            continue
        try:
            wet, hot, cold, water, air = (float(row[columns[key]]) for key in FIELDS)
        except (ValueError, TypeError, IndexError) as exc:
            # Allow units / explanatory lines, but never silently skip numbered points.
            if row and str(row[0]).strip().isdigit():
                raise ValueError(f'{source.name} 第{number}行缺少塔工况五项数值') from exc
            continue
        if not all(isfinite(v) for v in (wet, hot, cold, water, air)) or not hot > cold > wet or min(water, air) <= 0:
            raise ValueError(f'{source.name} 第{number}行冷却塔工况违反温度或流量边界')
        points.append((wet, hot, cold, water, air))
    return points


def _ua_power_law_identifiable(points):
    """B 级 UA 幂律要求水、风两列对数特征线性无关（不要求完整网格）。"""
    features = np.array([[1., log(water), log(air)] for _, _, _, water, air in points])
    return np.linalg.matrix_rank(features) == features.shape[1]


def tower_grade(points):
    """C keeps a 3x3x5 common-air grid; B only requires both flows to vary."""
    groups = defaultdict(set)
    for wet, _, _, water, air in points:
        groups[(round(water, 8), round(air, 8))].add(round(wet, 8))
    eligible = {(w, a) for (w, a), levels in groups.items() if len(levels) >= 5}
    waters = sorted({w for w, _ in eligible})
    airs = {a for _, a in eligible}
    # C 级保持严格 3×3×5 共同风量档网格
    if len(points) >= 45 and len(waters) >= 3:
        for sample in combinations(waters, 3):
            air_sets = [{a for w, a in eligible if w == water} for water in sample]
            if len(set.intersection(*air_sets)) >= 3:
                return 'C'
    # B 级不要求各水量档的风量档相同，只要求水、风量均有变化且 UA 幂律可辨识
    if len(points) >= 20 and len(waters) >= 2 and len(airs) >= 2 \
            and _ua_power_law_identifiable(points):
        return 'B'
    return 'A'


def saturated_enthalpy(temp_c):
    # kJ/kg dry air; standard-pressure saturation state at the equivalent wet bulb.
    vapour = 610.94 * exp(17.625 * temp_c / (temp_c + 243.04))
    humidity = .621945 * vapour / (PRESSURE_PA - vapour)
    return 1.006 * temp_c + humidity * (2501. + 1.86 * temp_c)


def _air_capacity(wet, heat, air_kg_s):
    if heat < 1e-3:
        return air_kg_s * (saturated_enthalpy(wet + .01) - saturated_enthalpy(wet)) / .01
    inlet = saturated_enthalpy(wet)
    target = inlet + heat / air_kg_s
    outlet = brentq(lambda temp: saturated_enthalpy(temp) - target,
                    wet, min(90., wet + 65.), xtol=1e-7)
    return heat / (outlet - wet)  # kW/K


def _effectiveness(ntu, ratio):
    if abs(ratio - 1.) < 1e-7:
        return ntu / (1. + ntu)
    value = exp(-ntu * (1. - ratio))
    return (1. - value) / (1. - ratio * value)


def _inverse_ntu(epsilon, ratio):
    if not 0 < epsilon < min(1., 1. / ratio):
        raise ValueError('工况换热量超过Merkel空气/水侧物理上界')
    if abs(ratio - 1.) < 1e-7:
        return epsilon / (1. - epsilon)
    return -log((1. - epsilon) / (1. - epsilon * ratio)) / (1. - ratio)


def _measured_ua(point, density_air, merkel):
    wet, hot, cold, water, air = point
    water_capacity = WATER_FACTOR * water
    heat = water_capacity * (hot - cold)
    if merkel:
        air_capacity = _air_capacity(wet, heat, density_air * air / 3600.)
        return water_capacity * _inverse_ntu((hot - cold) / (hot - wet), water_capacity / air_capacity)
    return water_capacity * log((hot - wet) / (cold - wet))


def fit_tower_model(points, item, density_air, grade):
    if grade not in {'B', 'C'}:
        raise ValueError('仅B/C级辨识冷却塔UA')
    water_ref, air_ref, wet_ref = (item[key] for key in
        ('rated_water_m3h', 'rated_air_m3h', 'rated_wet_bulb_c'))
    merkel = grade == 'C'
    ua = np.array([_measured_ua(point, density_air, merkel) for point in points])
    features = np.array([[1., log(point[3] / water_ref), log(point[4] / air_ref)] +
                         ([point[0] - wet_ref] if merkel else []) for point in points])
    if np.linalg.matrix_rank(features) != features.shape[1] or not np.all(np.isfinite(ua)) or np.any(ua <= 0):
        raise ValueError('冷却塔UA系数不可辨识')
    coefficients = np.linalg.lstsq(features, np.log(ua), rcond=None)[0]
    model = {'type': 'merkel_scheier' if merkel else 'ua_power_law',
             'ua_ref_kw_per_k': float(exp(coefficients[0])),
             'water_ref_m3h': water_ref, 'air_ref_m3h': air_ref, 'wet_ref_c': wet_ref,
             'water_exponent': float(coefficients[1]),
             'air_exponent': float(coefficients[2]),
             'wetbulb_coefficient_per_c': float(coefficients[3]) if merkel else 0.,
             'sample_count': len(points), 'pressure_pa': PRESSURE_PA if merkel else None}
    if model['air_exponent'] <= 0 or not all(isfinite(v) for v in coefficients):
        raise ValueError('冷却塔风量增大时UA未增大，模型不满足风机调速求解')
    predicted = [capacity_kw(model, p[3], p[4], p[1], p[0], density_air)
                 for p in points]
    errors = [abs(q / (WATER_FACTOR * p[3] * (p[1] - p[2])) - 1.) * 100
              for p, q in zip(points, predicted)]
    model['source_fit'] = {'heat_mape_percent': float(np.mean(errors)),
                           'heat_p95_percent': float(np.percentile(errors, 95))}
    return model


def capacity_kw(model, water, air, hot, wet, density_air):
    if min(water, air) <= 0 or hot <= wet:
        return 0.
    water_ref = model['water_ref_m3h']
    air_ref = model['air_ref_m3h']
    wet_ref = model['wet_ref_c']
    ua = model['ua_ref_kw_per_k'] * (water / water_ref) ** model['water_exponent'] * \
         (air / air_ref) ** model['air_exponent'] * \
         exp(model['wetbulb_coefficient_per_c'] * (wet - wet_ref))
    water_capacity = WATER_FACTOR * water
    if model['type'] == 'ua_power_law':
        return water_capacity * (hot - wet) * (1. - exp(-ua / water_capacity))
    air_mass = density_air * air / 3600.
    maximum = water_capacity * (hot - wet) * (1. - 1e-9)

    def residual(heat):
        air_capacity = _air_capacity(wet, heat, air_mass)
        epsilon = _effectiveness(ua / water_capacity, water_capacity / air_capacity)
        return heat - water_capacity * (hot - wet) * epsilon

    return brentq(residual, 1e-9, maximum, xtol=1e-5)


def fan_speed_for_capacity(model, water, rated_air, hot, wet, heat, density_air,
                           low_speed, high_speed):
    """Invert a calibrated B/C tower model on a bounded fan-speed interval."""
    if min(water, rated_air, heat) <= 0 or hot <= wet or low_speed > high_speed:
        return None
    water_capacity = WATER_FACTOR * water
    delta = hot - wet
    epsilon = heat / (water_capacity * delta)
    if not 0 < epsilon < 1:
        return None
    water_factor = (water / model['water_ref_m3h']) ** model['water_exponent'] * \
        exp(model['wetbulb_coefficient_per_c'] * (wet - model['wet_ref_c']))
    ua_base = model['ua_ref_kw_per_k'] * water_factor
    if ua_base <= 0 or model['air_exponent'] <= 0:
        return None

    if model['type'] == 'ua_power_law':
        target_ua = -water_capacity * log1p(-epsilon)
        air = model['air_ref_m3h'] * (target_ua / ua_base) ** (1 / model['air_exponent'])
        speed = air / rated_air
        return speed if low_speed - 1e-8 <= speed <= high_speed + 1e-8 else None

    if model['type'] != 'merkel_scheier':
        return None

    def residual(speed):
        air_m3h = rated_air * speed
        air_mass = density_air * air_m3h / 3600.
        air_capacity = _air_capacity(wet, heat, air_mass)
        ratio = water_capacity / air_capacity
        required_ntu = _inverse_ntu(epsilon, ratio)
        ua = ua_base * (air_m3h / model['air_ref_m3h']) ** model['air_exponent']
        return ua / water_capacity - required_ntu

    try:
        left, right = residual(low_speed), residual(high_speed)
        if abs(left) <= 1e-10:
            return low_speed
        if abs(right) <= 1e-10:
            return high_speed
        if left * right > 0:
            return None
        return brentq(residual, low_speed, high_speed, xtol=1e-9)
    except (ValueError, OverflowError, ZeroDivisionError):
        return None
