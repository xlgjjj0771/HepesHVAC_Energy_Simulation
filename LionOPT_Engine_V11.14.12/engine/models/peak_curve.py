"""Bounded multi-point peak-curve fit and the runtime chiller model."""

import hashlib
import json
from dataclasses import dataclass
from math import exp, isfinite

import numpy as np
from scipy.optimize import least_squares

from engine.models.train_chiller_model import carnot_calibration, read_samples


def curve_cop(x, parameters, reference_lift):
    peak_cop, peak_plr, curvature, lift_sensitivity = parameters
    return (peak_cop / (1 + curvature * (x[:, 2] - peak_plr) ** 2) *
            np.exp(-lift_sensitivity * (x[:, 1] - x[:, 0] - reference_lift)))


def errors(x, eir, parameters, reference_lift):
    predicted = curve_cop(x, parameters, reference_lift)
    actual = 1 / eir
    power_relative = actual / predicted - 1
    cop_relative = predicted / actual - 1
    return {"samples": len(x),
            "cop_mae": float(np.mean(np.abs(predicted - actual))),
            "cop_rmse": float(np.sqrt(np.mean((predicted - actual) ** 2))),
            "cop_mape_percent": float(np.mean(np.abs(predicted / actual - 1)) * 100),
            "cop_p95_percent": float(np.percentile(np.abs(cop_relative), 95) * 100),
            "cop_max_percent": float(np.max(np.abs(predicted / actual - 1)) * 100),
            "power_mape_percent": float(np.mean(np.abs(power_relative)) * 100),
            "power_p95_percent": float(np.percentile(np.abs(power_relative), 95) * 100),
            "plr_groups": [{"plr": float(plr), "samples": int(mask.sum()),
                            "cop_mape_percent": float(np.mean(np.abs(cop_relative[mask])) * 100),
                            "cop_p95_percent": float(np.percentile(np.abs(cop_relative[mask]), 95) * 100),
                            "power_mape_percent": float(np.mean(np.abs(power_relative[mask])) * 100)}
                           for plr in sorted(set(x[:, 2]))
                           for mask in [np.isclose(x[:, 2], plr, atol=1e-8, rtol=0)]],
            "power_max_percent": float(np.max(np.abs(power_relative)) * 100)}


def fit_peak_curve(x, eir, reference_lift, fixed_sensitivity=None):
    actual = 1 / eir
    initial = [float(np.max(actual)), .65, 1.0, .02]
    lower = [.1, .2, 0, 0]
    upper = [max(100., initial[0] * 2), 1.2, 10., .1]
    if fixed_sensitivity is not None:
        initial, lower, upper = initial[:3], lower[:3], upper[:3]
    residual = lambda p: np.log(curve_cop(x, [*p, fixed_sensitivity] if fixed_sensitivity is not None else p,
                                          reference_lift)) - np.log(actual)
    result = least_squares(residual, initial, bounds=(lower, upper), max_nfev=1000)
    if not result.success or not np.all(np.isfinite(result.x)):
        raise ValueError("Peak-curve fitting did not converge")
    return np.asarray([*result.x, fixed_sensitivity]) if fixed_sensitivity is not None else result.x


def build_peak_curve(source, output, chiller_type=None):
    from engine.models.chiller_coefficients import chiller_class, coefficients
    chiller_type = chiller_type or chiller_class({'id': source.stem, 'file': source})
    fallback_sensitivity = coefficients()[chiller_type][2]
    x, eir, pairs, rated, name = read_samples(source)
    if len(x) < 4 or len(set(x[:, 2])) < 3:
        raise ValueError(f"Peak-curve fit requires >=4 samples and three PLR values: {source.name}")
    reference_lift = float(np.median(x[:, 1] - x[:, 0]))
    groups = sorted(set(pairs))
    complete = [set(x[np.asarray([pair == group for pair in pairs]), 2]) for group in groups]
    common_plrs = set.intersection(*(s for s in complete if len(s) >= 3)) if sum(len(s) >= 3 for s in complete) >= 3 else set()
    can_fit_temperature = bool(common_plrs) and any(
        np.ptp([lift for lift, plr in zip(x[:, 1] - x[:, 0], x[:, 2]) if plr == common]) > 1e-8
        for common in common_plrs)
    fixed_sensitivity = not can_fit_temperature
    params = fit_peak_curve(x, eir, reference_lift, fallback_sensitivity if fixed_sensitivity else None)
    validation = test = training = None
    if len(groups) >= 5:
        validation_groups = {pair for i, pair in enumerate(groups) if i % 5 == 0}
        test_groups = {pair for i, pair in enumerate(groups) if i % 5 == 1}
        validation_mask = np.asarray([pair in validation_groups for pair in pairs])
        test_mask = np.asarray([pair in test_groups for pair in pairs])
        train_mask = ~(validation_mask | test_mask)
        if validation_mask.any() and test_mask.any() and train_mask.sum() >= 4:
            probe = fit_peak_curve(x[train_mask], eir[train_mask], reference_lift,
                                   fallback_sensitivity if fixed_sensitivity else None)
            training = errors(x[train_mask], eir[train_mask], probe, reference_lift)
            validation = {"split": "temperature-group index mod 5 = 0",
                          **errors(x[validation_mask], eir[validation_mask], probe, reference_lift)}
            test = {"split": "temperature-group index mod 5 = 1",
                    **errors(x[test_mask], eir[test_mask], probe, reference_lift)}
    payload = {"schema_version": 1, "predictor_type": "multi_point_peak",
               "model_name": name, "source_file": source.name,
               "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
               "sample_count": len(x), "reference_lift_c": reference_lift,
               "rated_t2_by_cw_inlet_c": rated,
               "carnot_calibration": carnot_calibration(x, eir, pairs),
               "fixed_lift_sensitivity": fixed_sensitivity,
               "chiller_class": chiller_type,
               "temperature_coefficient_source": "通用系数表" if fixed_sensitivity else "性能表拟合",
               "parameters": dict(zip(("peak_cop", "peak_plr", "part_load_curvature",
                                       "lift_sensitivity_per_c"), map(float, params))),
               "training_bounds": {key: [float(x[:, i].min()), float(x[:, i].max())]
                                   for i, key in enumerate(("t1_c", "t2_c", "plr"))},
               "training": training, "validation": validation, "test": test,
               "full_fit": errors(x, eir, params, reference_lift)}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


@dataclass(frozen=True)
class PeakCurvePredictor:
    data: dict

    @classmethod
    def load(cls, path, source):
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data.get("schema_version") != 1 or data.get("predictor_type") != "multi_point_peak" or
                data.get("source_file") != source.name or
                data.get("source_sha256") != hashlib.sha256(source.read_bytes()).hexdigest()):
            raise ValueError(f"Peak curve does not match source: {source.name}")
        p = data["parameters"]
        if not all(isfinite(float(v)) for v in p.values()) or p["peak_cop"] <= 0 or p["part_load_curvature"] < 0:
            raise ValueError("Invalid peak-curve parameters")
        if "carnot_calibration" not in data or "rated_t2_by_cw_inlet_c" not in data:
            raise ValueError("Peak curve lacks condenser reference data; rebuild predictor")
        return cls(data)

    @property
    def name(self):
        return self.data["model_name"]

    @property
    def source_sha256(self):
        return self.data["source_sha256"]

    @property
    def predictor_type(self):
        return "multi_point_peak"

    @property
    def single_point_model(self):
        return None

    @property
    def bounds(self):
        return self.data["training_bounds"]

    def rated_t2(self, cw_inlet_c):
        points = self.data["rated_t2_by_cw_inlet_c"]
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 <= cw_inlet_c <= x1:
                return y0 + (y1-y0) * (cw_inlet_c-x0) / (x1-x0)
        return cw_inlet_c + self.data["carnot_calibration"]["rated_delta_c"]

    def uses_estimator(self, t1, t2, plr):
        return any(value < self.bounds[key][0] - 1e-8 or value > self.bounds[key][1] + 1e-8
                   for key, value in (("t1_c", t1), ("t2_c", t2), ("plr", plr)))

    def cop(self, t1, t2, plr, maximum_plr, runtime_bounds=None,
            reference_conditions=None, cop_multiplier=1.0):
        if (not all(isfinite(v) for v in (t1, t2, plr, maximum_plr, cop_multiplier)) or
                plr <= 0 or plr > maximum_plr + 1e-8 or not 0 < cop_multiplier <= 2 or t2 <= t1):
            return None
        if runtime_bounds and any(not (runtime_bounds[key][0] <= v <= runtime_bounds[key][1])
                                  for key, v in (("t1_c", t1), ("t2_c", t2))):
            return None
        p = self.data["parameters"]
        try:
            value = (p["peak_cop"] * cop_multiplier /
                     (1 + p["part_load_curvature"] * (plr - p["peak_plr"]) ** 2) *
                     exp(-p["lift_sensitivity_per_c"] * (t2 - t1 - self.data["reference_lift_c"])))
        except OverflowError:
            return None
        return (value, self.uses_estimator(t1, t2, plr)) if isfinite(value) and value > 0 else None
