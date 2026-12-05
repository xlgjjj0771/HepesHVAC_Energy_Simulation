"""Select observed C-grade samples around the configured operating temperatures."""

import hashlib
import json
from math import isfinite

import numpy as np

POLICY = 'C-system-temperature-window-max5-v1'


def configured_limits(paths):
    from openpyxl import load_workbook
    from engine.io.config import system_values
    book = load_workbook(paths.configuration_workbook, read_only=True, data_only=True)
    try:
        _, values = system_values(book['系统与运行参数'])
        return normalize_limits({'t1_c': [values[10], values[11]],
                                 'cw_inlet_c': [values[12], values[13]]})
    finally:
        book.close()


def normalize_limits(limits):
    result = {}
    for key in ('t1_c', 'cw_inlet_c'):
        try:
            low, high = map(float, limits[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'C级训练温度范围缺失或非数值: {key}') from exc
        if not all(isfinite(v) and v > -273.15 for v in (low, high)) or low > high:
            raise ValueError(f'C级训练温度上下限无效: {key}')
        result[key] = [low, high]
    return result


def temperature_groups(values, bounds, maximum=None, minimum=3):
    values = sorted(set(map(float, values)))
    low, high = bounds
    if values[-1] < low or values[0] > high:
        raise ValueError(f'C级性能表温度与系统范围无交集: {bounds}')
    chosen = {v for v in values if low <= v <= high}
    # The closest observed groups straddling each boundary support interpolation.
    below = [v for v in values if v <= low]
    above = [v for v in values if v >= high]
    if below:
        chosen.add(below[-1])
    if above:
        chosen.add(above[0])
    if maximum and len(chosen) > maximum:
        candidates = sorted(chosen)
        targets = np.linspace(candidates[0], candidates[-1], maximum)
        chosen = {candidates[0], candidates[-1]}
        for target in targets[1:-1]:
            chosen.add(min((v for v in candidates if v not in chosen),
                           key=lambda v: (abs(v-target), v)))
    wanted = min(len(values), maximum or minimum)
    center = (low+high)/2
    for value in sorted(set(values)-chosen,
                        key=lambda v: (max(low-v, v-high, 0.), abs(v-center), v)):
        if len(chosen) >= wanted:
            break
        chosen.add(value)
    return sorted(chosen)


def subset_samples(samples, indices):
    x, eir, groups, _, name = samples
    indices = np.asarray(indices, dtype=int)
    picked_groups = [groups[i] for i in indices]
    picked_x = x[indices]
    # Derive condenser reference mapping only from the selected source rows.
    rated_by_inlet = {}
    for row, group in zip(picked_x, picked_groups):
        if np.isclose(row[0], 7., rtol=0, atol=1e-8) and np.isclose(row[2], 1., rtol=0, atol=1e-8):
            rated_by_inlet.setdefault(float(group[1]), []).append(float(row[1]))
    rated = [(inlet, float(np.mean(outlets))) for inlet, outlets in sorted(rated_by_inlet.items())]
    return picked_x, eir[indices], picked_groups, rated, name


def select_training_samples(samples, limits=None):
    x, _, groups, _, _ = samples
    limits = normalize_limits(limits if limits is not None else {
        't1_c': [float(x[:, 0].min()), float(x[:, 0].max())],
        'cw_inlet_c': [min(g[1] for g in groups), max(g[1] for g in groups)]})
    t1 = temperature_groups(x[:, 0], limits['t1_c'], maximum=5)
    inlet = temperature_groups([g[1] for g in groups], limits['cw_inlet_c'])
    indices = [i for i, group in enumerate(groups) if group[0] in t1 and group[1] in inlet]
    if not indices:
        raise ValueError('C级训练温度范围内无联合工况样本')
    selected = subset_samples(samples, indices)
    actual_t1 = sorted(set(map(float, selected[0][:, 0])))
    actual_inlet = sorted(set(float(g[1]) for g in selected[2]))
    coverage = {key: {'lower': values[0] <= limits[key][0],
                      'upper': values[-1] >= limits[key][1]}
                for key, values in (('t1_c', actual_t1), ('cw_inlet_c', actual_inlet))}
    record = {'policy': POLICY, 'system_temperature_limits': limits,
        'max_t1_groups': 5, 'selected_t1_c': actual_t1,
        'selected_cw_inlet_c': actual_inlet, 'source_sample_count': len(x),
        'sample_count': len(indices), 'source_indices': indices,
        'boundary_coverage': coverage,
        'selection_rule': 'observed boundary brackets and range interior; T1 at most 5, pad nearest groups to 5 when available; CW at least 3 when available',
        'scope': 'selected operating-temperature neighborhood; unselected source rows are not validation evidence'}
    record['signature'] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return selected, record


def training_record(base):
    return getattr(base, 'training_set', None) or getattr(base, 'data', {}).get('training_set')


def samples_for_model(base, samples):
    record = training_record(base)
    if record is None:
        return samples
    if len(samples[0]) != record['source_sample_count']:
        raise ValueError('C级训练选样记录与性能表不一致，请重新建模')
    return subset_samples(samples, record['source_indices'])
