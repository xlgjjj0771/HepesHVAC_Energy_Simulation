"""Solve 50 Hz pump curves with hydraulic, motor, and optional VFD efficiency."""

from math import exp, isfinite, sqrt
from functools import lru_cache
from itertools import combinations, product
from bisect import bisect_right

from openpyxl import load_workbook
import numpy as np


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def read_pump_data(source):
    if source.suffix.lower() == ".csv":
        import csv
        try:
            text = source.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = source.read_text(encoding="gb18030")
        rows = list(csv.reader(text.splitlines()))
    else:
        book = load_workbook(source, read_only=True, data_only=True)
        rows = list(book.active.values)
        book.close()
    clean = lambda value: str(value or "").split('(')[0].split('（')[0].split('\n')[0].strip()
    for index, row in enumerate(rows):
        labels = [clean(value) for value in row]
        q = next((i for i, label in enumerate(labels) if label in {'水量', '流量', 'Q', 'q'}), None)
        h = next((i for i, label in enumerate(labels) if label in {'水泵扬程', '扬程', 'H', 'h'}), None)
        eta = next((i for i, label in enumerate(labels) if label in {'效率', '泵轴效率', '水泵效率', 'η', 'eta'}), None)
        ratio = next((i for i, label in enumerate(labels) if label in {'水量比例', '流量比例'}), None)
        if q is not None and h is not None and eta is not None:
            break
    else:
        return [], {'format': 'missing_q_h_efficiency'}
    points, anchors = [], []
    for row in rows[index+1:]:
        if q >= len(row):
            continue
        try:
            flow = float(row[q])
        except (TypeError, ValueError):
            continue  # Header/unit rows; never use the sequence column as flow.
        try:
            head = float(row[h])
            efficiency = float(row[eta])
            if efficiency > 1:
                efficiency /= 100
            if not 0 < efficiency <= 1:
                raise ValueError('Efficiency must be in (0,1]')
            power = 1000*9.80665*flow*head/3600000/efficiency
            if not all(isfinite(v) and v > 0 for v in (flow, head, power)):
                raise ValueError('Nonpositive or nonfinite curve point')
            if ratio is not None:
                value = float(row[ratio])
                if not isfinite(value) or value <= 0:
                    raise ValueError('Invalid water ratio')
                anchors.append((value, flow))
        except (IndexError, TypeError, ValueError) as exc:
            raise ValueError(f'{source.name}: 水泵曲线数据无效: {row}') from exc
        points.append((flow, head, power))
    metadata = {'format': 'flow_head_efficiency'}
    if anchors:
        rated = [flow for value, flow in anchors if abs(value-1) < 1e-8]
        if len(rated) > 1:
            raise ValueError(f'{source.name}: 水量比例不能含重复100%点')
        source_flow = rated[0] if rated else float(np.median([flow/value for value, flow in anchors]))
        if (any(abs(flow/source_flow-value) > 1e-6 for value, flow in anchors) or
                not min(q for q, _, _ in points) <= source_flow <= max(q for q, _, _ in points)):
            raise ValueError(f'{source.name}: 水量比例须与流量一致，且推算额定流量在性能表范围内')
        metadata['source_rated_flow_m3h'] = source_flow
    return sorted(points), metadata


def read_pump_points(source):
    return read_pump_data(source)[0]


def pump_grade(point_count):
    return 'A' if point_count < 3 else 'B' if point_count < 6 else 'C'


def pump_grade_for_points(points):
    """Apply the B/C coverage gates before coefficient identification."""
    if len({point[0] for point in points}) < 3:
        return 'A'
    if len(points) < 6:
        return 'B'
    efficiencies = [1000 * 9.80665 * q * head / 3600000 / shaft
                    for q, head, shaft in points]
    peak = int(np.argmax(efficiencies))
    return 'C' if peak >= 3 and len(points) - peak - 1 >= 2 else 'B'


def set_operating_flow_range(device, points):
    """Intersect configured 50 Hz operating limits with calibrated source coverage."""
    try:
        low, high = (float(device[key]) for key in ('工频最小流量', '工频最大流量'))
        rated = float(device['额定流量'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{device.get('id', '')}: 需要有效的工频最小/最大流量") from exc
    if not all(isfinite(v) for v in (low, high, rated)) or not 0 < low <= rated <= high or low >= high:
        raise ValueError(f"{device.get('id', '')}: 工频允许流量区间必须为正且覆盖额定流量")
    effective = max(low, points[0][0]), min(high, points[-1][0])
    if effective[0] >= effective[1]:
        raise ValueError(f"{device.get('id', '')}: 工频允许流量区间与性能表覆盖无有效交集")
    device['operating_flow_m3h_50hz'] = list(effective)
    device['source_flow_m3h_50hz'] = [points[0][0], points[-1][0]]
    return effective


def operating_flow_range(device):
    return tuple(device.get('operating_flow_m3h_50hz',
                            (device['points'][0][0], device['points'][-1][0])))


@lru_cache(maxsize=8192)
def _polynomial_roots(coefficients):
    """Reuse exact coefficient tuples; never round inputs or cached roots."""
    return tuple(np.polynomial.polynomial.polyroots(coefficients))


def _real_roots(coefficients, low, high):
    roots = _polynomial_roots(tuple(coefficients))
    return [min(high, max(low, float(root.real))) for root in roots
            if abs(root.imag) <= 1e-7*max(1., abs(root.real)) and low-1e-8 <= root.real <= high+1e-8]


def fit_pump_model(points, rated_flow, rated_head, grade, operating_range=None):
    """Identify 50 Hz Q-H and Q-eta coefficients on calibrated source points."""
    x = np.asarray([q / rated_flow for q, _, _ in points])
    h = np.asarray([head for _, head, _ in points])
    eta = np.asarray([1000 * 9.80665*q*head/3600000/shaft
                      for q, head, shaft in points])
    if len(points) < (6 if grade == 'C' else 3) or len(set(x)) != len(x):
        raise ValueError('水泵Q/H/η数据组数不足或流量重复')
    degree = 3 if grade == 'C' else 2
    head_coef = np.polynomial.Polynomial.fit(x, h, degree).convert().coef
    reference = float(np.polynomial.polynomial.polyval(1., head_coef))
    if reference <= 0:
        raise ValueError('水泵Q-H拟合无法在配置额定流量校准')
    head_coef *= rated_head/reference
    model = {'head_coefficients': head_coef.tolist(), 'rated_flow_m3h': rated_flow,
             'source_count': len(points), 'method': 'Q-H cubic + Q-eta piecewise quadratic'
             if grade == 'C' else 'Q-H quadratic + Q-eta quadratic'}
    if grade == 'C':
        peak = int(np.argmax(eta))
        if peak == 0 or peak == len(x)-1:
            raise ValueError('水泵C级要求η数据覆盖BEP两侧；当前效率峰值在流量端点')
        xp, ep = float(x[peak]), float(eta[peak])
        curvature = []
        for branch in (slice(None, peak), slice(peak+1, None)):
            delta = (x[branch]-xp)**2
            k = float(np.dot(delta, ep-eta[branch])/np.dot(delta, delta))
            if k <= 0:
                raise ValueError('水泵C级BEP两侧效率曲率须为正')
            curvature.append(k)
        model.update(peak_flow_ratio=xp, peak_efficiency=ep,
                     efficiency_curvature=curvature,
                     bep_side_counts=[peak, len(x)-peak-1])
    else:
        model['efficiency_coefficients'] = np.polynomial.Polynomial.fit(x, eta, 2).convert().coef.tolist()
    low, high = operating_range or (points[0][0], points[-1][0])
    low, high = low/rated_flow, high/rated_flow
    extrema = _real_roots(np.polynomial.polynomial.polyder(head_coef), low, high)
    if grade == 'B':
        extrema += _real_roots(np.polynomial.polynomial.polyder(model['efficiency_coefficients']), low, high)
    else:
        extrema += [min(high, max(low, model['peak_flow_ratio']))]
    domain = np.array([*np.linspace(low, high, 101), *extrema])
    head_values = np.polynomial.polynomial.polyval(domain, head_coef)
    eta_values = np.asarray([_fitted_efficiency(model, v) for v in domain])
    if (not np.all(np.isfinite(head_values)) or not np.all(np.isfinite(eta_values)) or
            np.any(head_values <= 0) or
            np.any(eta_values <= 0) or np.any(eta_values > 1)):
        raise ValueError('水泵拟合曲线在允许流量范围内违反正扬程/效率(0,1]边界')
    predicted_head = np.polynomial.polynomial.polyval(x, head_coef)
    predicted_eta = np.asarray([_fitted_efficiency(model, v) for v in x])
    model['source_fit'] = {'head_mape_percent': float(np.mean(abs(predicted_head/h-1))*100),
                           'efficiency_mape_percent': float(np.mean(abs(predicted_eta/eta-1))*100)}
    return model


def _fitted_efficiency(model, flow_ratio):
    if 'efficiency_coefficients' in model:
        return _poly(model['efficiency_coefficients'], flow_ratio)
    delta = flow_ratio-model['peak_flow_ratio']
    return model['peak_efficiency'] - model['efficiency_curvature'][0 if delta <= 0 else 1]*delta**2


def _poly(coefficients, x):
    result = 0.
    for value in reversed(coefficients):
        result = result*x + value
    return result


def pump_flow_ranges(references: dict) -> dict[str, list[float]]:
    from engine.models.rated_models import build_pump
    result = {}
    for equipment_id, item in references.items():
        if item["kind"] not in {"冷冻水泵", "冷却水泵"}:
            continue
        device = {**item, "id": equipment_id}
        points, metadata = read_pump_data(item["file"]) if item["file"] else ([], {})
        if len(points) < 3:
            build_pump(device)
            points = device["points"]
        else:
            from engine.models.rated_models import calibrate_pump_points
            device.update(metadata)
            points = calibrate_pump_points(device, points)
        result[equipment_id] = list(set_operating_flow_range(device, points))
    return result


def curve_point(device, flow):
    """Evaluate the fitted curve without any operating-flow gate."""
    if device.get("model_grade") == "A":
        from engine.models.rated_models import pump_curve
        return pump_curve(device, flow)
    if 'curve_model' in device:
        model = device['curve_model']
        x = flow/model['rated_flow_m3h']
        return (_poly(model['head_coefficients'], x),
                _fitted_efficiency(model, x))
    base = interpolate(device["points"], flow)
    return None if base is None else (base[0], interpolate(device["efficiency_points"], flow)[0])


def curve_flow_range(device):
    """50 Hz flow span the curve itself supports: positive head, efficiency in (0,1].

    Used when the configured 工频最小/最大流量 must not act as a feasibility gate;
    the returned bounds keep every downstream search interval finite.
    """
    cached = device.get("curve_flow_m3h_50hz")
    if cached is not None:
        return cached[0], cached[1]
    model = device.get("curve_model", {})
    rated = model.get("rated_flow_m3h") or device.get("rated_flow_m3h") or device["points"][-1][0]

    def usable(flow):
        value = curve_point(device, flow)
        return value is not None and value[0] > 0 and 0 < value[1] <= 1

    steps = 600
    runs, start, previous = [], None, None
    for index in range(1, steps + 1):
        flow = 3.*rated*index/steps
        if usable(flow):
            start = flow if start is None else start
            previous = flow
        elif start is not None:
            runs.append((start, previous))
            start = previous = None
    if start is not None:
        runs.append((start, previous))
    if runs:
        low, high = next((run for run in runs if run[0] - 1e-9 <= rated <= run[1] + 1e-9),
                         max(runs, key=lambda run: run[1] - run[0]))
        low = max(low, rated*1e-4)
    else:
        low, high = operating_flow_range(device)
    device["curve_flow_m3h_50hz"] = [low, high]
    return low, high


def curve_value(device, flow, check_flow=True):
    low, high = operating_flow_range(device) if check_flow else curve_flow_range(device)
    if flow < low - 1e-8 or flow > high + 1e-8:
        return None
    return curve_point(device, flow)


def interpolate(points: list[tuple[float, float, float]], flow: float) -> tuple[float, float] | None:
    if flow < points[0][0] - 1e-8 or flow > points[-1][0] + 1e-8:
        return None
    if flow <= points[0][0]:
        return points[0][1], points[0][2]
    if flow >= points[-1][0]:
        return points[-1][1], points[-1][2]
    index = bisect_right(points, (flow, float("inf"), float("inf")))
    lo, hi = points[index - 1], points[index]
    t = (flow - lo[0]) / (hi[0] - lo[0])
    return lo[1] + t * (hi[1] - lo[1]), lo[2] + t * (hi[2] - lo[2])


def motor_efficiency(speed: float) -> float:
    return 0.5087 + 1.283 * speed - 1.42 * speed ** 2 + 0.5834 * speed ** 3


def vfd_efficiency(speed: float) -> float:
    return 0.94187 * (1 - exp(-9.04 * speed))


def _head_segments(device, check_flow=True):
    """Polynomial pieces of the 50 Hz curve, clipped to the permitted domain."""
    low, high = operating_flow_range(device) if check_flow else curve_flow_range(device)
    if device.get('model_grade') == 'A':
        from engine.models.rated_models import PUMP_HEAD_COEFFICIENTS, PUMP_HEAD_NORMALIZATION
        coefficients = [device['rated_head_m']*c/PUMP_HEAD_NORMALIZATION
                        for c in PUMP_HEAD_COEFFICIENTS]
        return [(low, high, device['rated_flow_m3h'], coefficients)]
    if 'curve_model' in device:
        model = device['curve_model']
        return [(low, high, model['rated_flow_m3h'], model['head_coefficients'])]
    pieces = []
    for a, b in zip(device['points'], device['points'][1:]):
        left, right = max(low, a[0]), min(high, b[0])
        if left <= right:
            slope = (b[1]-a[1])/(b[0]-a[0])
            pieces.append((left, right, 1., [a[1]-slope*a[0], slope]))
    return pieces


def _speed_limits(device):
    return ((device['最低运行频率']/50, 1.)
            if device['是否采用变频水泵'] == '是' else (1., 1.))


def solve_pump(device: dict, flow: float, required_head: float, check_flow: bool = True) -> dict | None:
    """Find the lowest feasible speed, including interior roots of nonmonotone curves.

    ``check_flow=False`` skips the configured flow limits and evaluates the curve
    over its own valid span instead.
    """
    if flow <= 0 or required_head < 0 or not all(isfinite(v) for v in (flow, required_head)):
        return None
    qmin, qmax = operating_flow_range(device) if check_flow else curve_flow_range(device)
    low, high = _speed_limits(device)
    low, high = max(low, flow/qmax), min(high, flow/qmin)
    if low > high+1e-8:
        return None
    candidates = [low, high]
    if high-low > 1e-10:
        for qlo, qhi, reference, coefficients in _head_segments(device, check_flow):
            a, b = max(low, flow/qhi), min(high, flow/qlo)
            if a > b+1e-8:
                continue
            c = list(coefficients)+[0.]*(4-len(coefficients))
            z = flow/reference
            # s² H50(Q/s) = h; multiplication by s yields a cubic in speed s.
            candidates.extend([a, b, *_real_roots(
                [c[3]*z**3, c[2]*z*z-required_head, c[1]*z, c[0]], a, b),
                *_real_roots([-c[3]*z**3, 0., c[1]*z, 2*c[0]], a, b)])
    selected = None
    for speed in sorted(set(candidates)):
        if speed <= 0:
            continue
        base = curve_value(device, flow/speed, check_flow)
        if base is None:
            continue
        head, efficiency = speed*speed*base[0], base[1]
        if (isfinite(head) and head > 0 and head+.03+1e-8 >= required_head and
                isfinite(efficiency) and 0 < efficiency <= 1):
            selected = speed, head, efficiency
            break
    if selected is None:
        return None
    speed, head, hydraulic_efficiency = selected
    # Every dispatch mode uses this shared solver. Verify that the selected
    # speed/flow is a pump-system equilibrium once the existing control valve
    # absorbs the surplus head. The effective system curve passes through the
    # commanded point; no additional flow or head is invented.
    equilibrium = solve_curve_intersection(
        device, speed, 0.0, head / (flow * flow), target_flow_m3h=flow, check_flow=check_flow)
    if equilibrium is None or abs(equilibrium['flow_m3h'] - flow) > max(1e-5, flow * 1e-7):
        return None
    variable = device['是否采用变频水泵'] == '是'
    shaft = 1000*9.80665*flow*head/3600000/hydraulic_efficiency
    motor = 1.0 if variable and device['变频专用电机'] == '是' else motor_efficiency(speed)
    power = shaft/motor
    if variable:
        power /= vfd_efficiency(speed)
    power /= device.get('pump_efficiency_factor', 1.0)
    return {'frequency_hz': 50*speed, 'flow_m3h': flow,
            'head_m': head, 'valve_head_m': max(0., head-required_head), 'power_kw': power,
            'system_intersection_verified': True}



def solve_curve_intersection(device: dict, speed_ratio: float, static_head_m: float,
                             resistance_coefficient: float, *,
                             target_flow_m3h: float | None = None,
                             check_flow: bool = True) -> dict | None:
    """Pump/system intersection, preserving V10.0 curve and flow limits.

    Returns None when no physical intersection exists in the permitted 50 Hz
    equivalent flow interval.  No extrapolation or boundary clamping is used.
    """
    if not all(isfinite(v) for v in (speed_ratio, static_head_m, resistance_coefficient)):
        return None
    slow, shigh = _speed_limits(device)
    if not slow-1e-9 <= speed_ratio <= shigh+1e-9 or static_head_m < 0 or resistance_coefficient < 0:
        return None
    low, high = operating_flow_range(device) if check_flow else curve_flow_range(device)
    low *= speed_ratio
    high *= speed_ratio

    def difference(flow):
        base = curve_value(device, flow/speed_ratio, check_flow)
        if base is None:
            return None
        return speed_ratio**2 * base[0] - (static_head_m + resistance_coefficient*flow**2)

    # Fast path for a commanded operating point: the flow controller/valve
    # sets the effective system resistance. This avoids dozens of bisection
    # iterations inside the dispatch candidate search.
    if target_flow_m3h is not None:
        if not low - 1e-8 <= target_flow_m3h <= high + 1e-8:
            return None
        residual = difference(target_flow_m3h)
        if residual is None or abs(residual) > 1e-5:
            return None
        return {'flow_m3h': target_flow_m3h,
                'head_m': static_head_m + resistance_coefficient * target_flow_m3h**2,
                'frequency_hz': 50 * speed_ratio, 'intersection_count': 1}

    # Split at source-curve boundaries and stationary points. Bisection does
    # not assume the whole pump curve is monotonically decreasing.
    edges = [low, high]
    for a, b, reference, coefficients in _head_segments(device):
        left, right = a*speed_ratio, b*speed_ratio
        edges.extend([left, right])
        scaled = [c*speed_ratio**(2-i)/reference**i for i, c in enumerate(coefficients)]
        scaled += [0.] * max(0, 3-len(scaled))
        scaled[2] -= resistance_coefficient
        edges.extend(_real_roots(np.polynomial.polynomial.polyder(scaled), left, right))
    edges = sorted({max(low, min(high, v)) for v in edges})
    roots = []
    for a, b in zip(edges, edges[1:]):
        fa, fb = difference(a), difference(b)
        if fa is None or fb is None:
            continue
        if abs(fa) < 1e-7:
            roots.append(a)
        if fa*fb < 0:
            left, right = a, b
            for _ in range(55):
                mid = (left+right)/2
                if difference(mid)*fa > 0:
                    left = mid
                    fa = difference(mid)
                else:
                    right = mid
            roots.append((left+right)/2)
        if abs(fb) < 1e-7:
            roots.append(b)
    if not roots:
        return None
    # In a multi-intersection case report the greatest-flow equilibrium;
    # dispatch still controls requested flow using the existing valve model.
    flow = max(roots)
    return {'flow_m3h': flow, 'head_m': static_head_m + resistance_coefficient*flow**2,
            'frequency_hz': 50*speed_ratio, 'intersection_count': len(roots)}


def flow_limits(device: dict) -> tuple[float, float]:
    low, high = _speed_limits(device)
    qmin, qmax = operating_flow_range(device)
    return qmin*low, qmax*high


def feasible_flow_intervals(device, head, check_flow=True):
    """Union of feasible flow intervals; no monotonic H/Q assumption is made."""
    if not isfinite(head) or head < 0:
        return []
    pieces = tuple((lo, hi, reference, tuple(coefficients))
                   for lo, hi, reference, coefficients in _head_segments(device, check_flow))
    return list(_feasible_flow_intervals(pieces, _speed_limits(device), head))


@lru_cache(maxsize=8192)
def _feasible_flow_intervals(pieces, speeds, head):
    """Cache exact curve/domain/frequency/head inputs, including configuration changes."""
    slow, shigh = speeds
    target = max(0., head-.03)
    intervals = []
    for qlo, qhi, reference, coefficients in pieces:
        low, high = qlo/reference, qhi/reference
        c = list(coefficients)+[0.]*(4-len(coefficients))
        level = c.copy(); level[0] -= target/shigh**2
        edges = sorted(set([low, high, *_real_roots(level, low, high)]))
        domains = [(a, b) for a, b in zip(edges, edges[1:])
                   if _poly(c, (a+b)/2)*shigh**2+1e-8 >= target]
        domains += [(x, x) for x in edges if _poly(c, x)*shigh**2+1e-8 >= target]
        for a, b in domains:
            at_min_speed = c.copy(); at_min_speed[0] -= target/slow**2
            probes = [a, b, *_real_roots([2*c[0], c[1], 0., -c[3]], a, b),
                      *_real_roots(at_min_speed, a, b)]
            minimum = min(reference*x*max(slow, sqrt(target/_poly(c, x))) for x in probes)
            maximum = reference*b*shigh
            if minimum <= maximum+1e-7:
                intervals.append((minimum, maximum))
    merged = []
    for low, high in sorted(intervals):
        if merged and low <= merged[-1][1]+1e-7:
            merged[-1] = (merged[-1][0], max(high, merged[-1][1]))
        else:
            merged.append((low, high))
    return tuple(merged)


def feasible_flow_limits(device: dict, head: float, check_flow: bool = True) -> tuple[float, float] | None:
    """Search envelope; individual candidates still require solve_pump()."""
    intervals = feasible_flow_intervals(device, head, check_flow)
    return (intervals[0][0], intervals[-1][1]) if intervals else None


def solve_bank(devices: list[dict], total_flow: float, required_head: float,
               pump_solver=None, check_flow: bool = True) -> dict | None:
    # Independent speeds and balancing valves; all pumps meet the same header head.
    if not devices:
        return None
    solve = pump_solver or solve_pump
    signature = lambda d: (d.get('model_grade'), d['points'], operating_flow_range(d),
                           d.get('curve_model'), d['是否采用变频水泵'], d['最低运行频率'],
                           d['变频专用电机'], d.get('pump_efficiency_factor', 1.))
    if all(signature(d) == signature(devices[0]) for d in devices):
        points = [solve(d, total_flow/len(devices), required_head, check_flow) for d in devices]
        if all(point is not None for point in points):
            return {'power_kw': sum(p['power_kw'] for p in points),
                    'devices': {d['id']: p for d, p in zip(devices, points)}}
    intervals = [feasible_flow_intervals(d, required_head, check_flow) for d in devices]
    best = None
    for bounds in product(*intervals):
        if not sum(b[0] for b in bounds)-1e-7 <= total_flow <= sum(b[1] for b in bounds)+1e-7:
            continue
        remaining = total_flow-sum(b[0] for b in bounds)
        room = sum(b[1]-b[0] for b in bounds)
        flows = [b[0]+remaining*(b[1]-b[0])/room if room > 1e-8 else b[0] for b in bounds]
        points = [solve(d, q, required_head, check_flow) for d, q in zip(devices, flows)]
        if any(point is None for point in points):
            continue
        for _ in range(2):
            for i, j in combinations(range(len(devices)), 2):
                pair_flow = flows[i]+flows[j]
                low = max(bounds[i][0], pair_flow-bounds[j][1])
                high = min(bounds[i][1], pair_flow-bounds[j][0])
                for k in range(9):
                    qi = low+(high-low)*k/8
                    pi = solve(devices[i], qi, required_head, check_flow)
                    pj = solve(devices[j], pair_flow-qi, required_head, check_flow)
                    if pi is not None and pj is not None and pi['power_kw']+pj['power_kw'] < points[i]['power_kw']+points[j]['power_kw']:
                        flows[i], flows[j], points[i], points[j] = qi, pair_flow-qi, pi, pj
        candidate = {'power_kw': sum(p['power_kw'] for p in points),
                     'devices': {d['id']: p for d, p in zip(devices, points)}}
        if best is None or candidate['power_kw'] < best['power_kw']:
            best = candidate
    return best
