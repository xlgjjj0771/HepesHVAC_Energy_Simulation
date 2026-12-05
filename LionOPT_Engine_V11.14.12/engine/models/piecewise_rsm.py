"""Offline continuous quadratic COP fit; fast coefficient-only dispatch inference."""

import hashlib
import itertools
import json
from dataclasses import dataclass
from math import isfinite

import numpy as np
from sklearn.preprocessing import PolynomialFeatures
from engine.models.model_quality import meets_c_segmentation_standard


def design(x, knots):
    t1, t2, plr = x[:, 0] - 7.0, x[:, 1] - 30.0, x[:, 2]
    columns = [np.ones(len(x)), t1, t2, plr, t1*t1, t1*t2, t1*plr,
               t2*t2, t2*plr, plr*plr]
    for knot in knots:
        hinge = np.maximum(plr-knot, 0)
        columns.extend((hinge, t1*hinge, t2*hinge, hinge*hinge))
    return np.column_stack(columns)


def fit(x, cop, knots):
    matrix = design(x, knots)
    if np.linalg.matrix_rank(matrix) < matrix.shape[1]:
        raise ValueError("Piecewise RSM design is rank deficient")
    return np.linalg.lstsq(matrix, cop, rcond=None)[0]


def candidate_knots(plrs):
    levels = sorted(set(float(p) for p in plrs))
    for count in range(4):  # At most three knots, hence four segments.
        for knots in itertools.combinations(levels[1:-1], count):
            edges = (levels[0], *knots, levels[-1])
            if all(sum(a <= p <= b for p in levels) >= 3
                   for a, b in zip(edges, edges[1:])):
                yield knots


def statistics(actual, predicted, plrs):
    if not np.all(np.isfinite(predicted)) or np.any(predicted <= 0):
        raise ValueError("Piecewise RSM predicts nonpositive COP")
    cop_error = np.abs(predicted / actual - 1) * 100
    power_error = np.abs(actual / predicted - 1) * 100
    return {"samples": len(actual),
            "cop_mape_percent": float(cop_error.mean()),
            "cop_p95_percent": float(np.percentile(cop_error, 95)),
            "power_mape_percent": float(power_error.mean()),
            "power_p95_percent": float(np.percentile(power_error, 95)),
            "plr_groups": [{"plr": float(p), "samples": int(mask.sum()),
                            "cop_mape_percent": float(cop_error[mask].mean()),
                            "cop_p95_percent": float(np.percentile(cop_error[mask], 95)),
                            "power_mape_percent": float(power_error[mask].mean())}
                           for p in sorted(set(plrs))
                           for mask in [np.isclose(plrs, p, atol=1e-8, rtol=0)]],
            }


def _quartic_prediction(train_x, train_cop, test_x):
    center = (train_x.max(axis=0) + train_x.min(axis=0)) / 2
    scale = (train_x.max(axis=0) - train_x.min(axis=0)) / 2
    if np.any(scale <= 0):
        return None
    poly = PolynomialFeatures(degree=4)
    matrix = poly.fit_transform((train_x-center)/scale)
    coef = np.linalg.lstsq(matrix, 1/train_cop, rcond=None)[0]
    predicted_eir = poly.transform((test_x-center)/scale) @ coef
    return 1/predicted_eir if np.all(predicted_eir > 0) else None


def build_candidate(source, x, eir, source_points, rated, name, force=False):
    """Select knots within training T1 layers; score once on untouched T1 layers."""
    layers = sorted(set(x[:, 0]))
    if len(layers) < 5 or len(set(x[:, 2])) < 5:
        return None
    outer = np.isin(x[:, 0], layers[::5])
    train_layers = [v for v in layers if v not in set(layers[::5])]
    if len(train_layers) < 3 or outer.sum() == 0:
        return None
    inner = np.isin(x[:, 0], train_layers[::4]) & ~outer
    training = ~(outer | inner)
    if training.sum() < 30 or inner.sum() < 1:
        return None
    cop = 1/eir
    # A C-grade baseline meeting either overall 5% metric needs no segmentation.
    baseline_inner = _quartic_prediction(x[training], cop[training], x[inner])
    if not force and baseline_inner is not None and meets_c_segmentation_standard(
            statistics(cop[inner], baseline_inner, x[inner, 2])):
        return None
    scores = []
    for knots in candidate_knots(x[training, 2]):
        try:
            predicted = design(x[inner], knots) @ fit(x[training], cop[training], knots)
            score = statistics(cop[inner], predicted, x[inner, 2])["cop_mape_percent"]
        except ValueError:
            continue
        scores.append((knots, score))
    if not scores:
        return None
    best = min(score for _, score in scores)
    knots, _ = min((item for item in scores if item[1] <= best*1.1),
                   key=lambda item: (len(item[0]), item[1]))
    if not knots:
        return None
    try:
        outer_pred = design(x[outer], knots) @ fit(x[~outer], cop[~outer], knots)
        validation = statistics(cop[outer], outer_pred, x[outer, 2])
        baseline_pred = _quartic_prediction(x[~outer], cop[~outer], x[outer])
        baseline = statistics(cop[outer], baseline_pred, x[outer, 2]) if baseline_pred is not None else None
        coefficients = fit(x, cop, knots)
        statistics(cop, design(x, knots) @ coefficients, x[:, 2])
        step = .01
        colder = x.copy(); colder[:, 0] += step
        warmer = x.copy(); warmer[:, 1] += step
        center_pred = design(x, knots) @ coefficients
        if (np.any(design(colder, knots) @ coefficients <= center_pred) or
                np.any(design(warmer, knots) @ coefficients >= center_pred)):
            return None
    except ValueError:
        return None
    # Preserve the global fourth-degree model unless the independent comparison
    # shows a material gain. A still-over-limit winner remains subject to the CLI gate.
    if not force and baseline is not None and validation["cop_mape_percent"] > .8*baseline["cop_mape_percent"]:
        return None
    from engine.models.train_chiller_model import carnot_calibration
    return {"schema_version": 1, "predictor_type": "piecewise_quadratic_rsm",
            "model_name": name, "source_file": source.name,
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "sample_count": len(x), "target": "COP", "knots": list(knots),
            "coefficients": coefficients.tolist(), "segment_count": len(knots)+1,
            "continuity": "C0 at each PLR knot",
            "training_bounds": {key: [float(x[:, i].min()), float(x[:, i].max())]
                                for i, key in enumerate(("t1_c", "t2_c", "plr"))},
            "rated_t2_by_cw_inlet_c": rated,
            "carnot_calibration": carnot_calibration(x, eir, source_points),
            "validation": {"split": "untouched whole T1 layers; knots selected on remaining layers",
                           **validation},
            "model_selection": {"baseline": "eir_poly4", "baseline_validation": baseline,
                                "selected_knots": list(knots),
                                "rule": ("fewest segments within 10% of best inner MAPE; attempted after polynomial failures"
                                         if force else "fewest segments within 10% of best inner MAPE; >=20% outer MAPE improvement")}}


@dataclass(frozen=True)
class PiecewiseRSMPredictor:
    data: dict

    @classmethod
    def load(cls, path, source):
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data.get("schema_version") != 1 or data.get("predictor_type") != "piecewise_quadratic_rsm" or
                data.get("source_file") != source.name or
                data.get("source_sha256") != hashlib.sha256(source.read_bytes()).hexdigest()):
            raise ValueError(f"Piecewise RSM does not match source: {source.name}")
        knots, coefficients = data["knots"], data["coefficients"]
        if (len(knots) > 3 or data.get("segment_count") != len(knots)+1 or
                sorted(set(knots)) != knots or len(coefficients) != 10+4*len(knots) or
                any(not data["training_bounds"]["plr"][0] < v < data["training_bounds"]["plr"][1]
                    for v in knots) or
                not all(isfinite(float(v)) for v in (*knots, *coefficients))):
            raise ValueError("Invalid piecewise RSM coefficients or segment count")
        return cls(data)

    @property
    def name(self): return self.data["model_name"]
    @property
    def source_sha256(self): return self.data["source_sha256"]
    @property
    def predictor_type(self): return "piecewise_quadratic_rsm"
    @property
    def selection_policy(self): return self.data.get('model_selection', {}).get('selection_policy')
    @property
    def single_point_model(self): return None
    @property
    def bounds(self): return self.data["training_bounds"]
    @property
    def eta_by_plr(self): return self.data["carnot_calibration"]["eta_by_plr"]

    def _surface(self, t1, t2, plr):
        value = float(design(np.array([[t1, t2, plr]]), self.data["knots"])[0] @ self.data["coefficients"])
        return value if isfinite(value) and value > 0 else None

    def uses_estimator(self, t1, t2, plr):
        bounds = self.bounds
        outside = (any(value < bounds[key][0]-1e-8 or value > bounds[key][1]+1e-8
                       for key, value in (("t1_c", t1), ("t2_c", t2))) or
                   plr < bounds["plr"][0]-1e-8)
        if outside:
            return True
        probes = (.9, 1.0) if plr > 1 else (plr,)
        return any(self._surface(t1,t2,p) is None for p in probes)

    def rated_t2(self, cw_inlet_c):
        points = self.data["rated_t2_by_cw_inlet_c"]
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 <= cw_inlet_c <= x1:
                return y0 + (y1-y0)*(cw_inlet_c-x0)/(x1-x0)
        return cw_inlet_c + self.data["carnot_calibration"]["rated_delta_c"]

    def cop(self, t1, t2, plr, maximum_plr, runtime_bounds=None,
            reference_conditions=None, cop_multiplier=1.0):
        if (not all(isfinite(v) for v in (t1,t2,plr,maximum_plr,cop_multiplier)) or
                not 0 < plr <= maximum_plr+1e-8 or not 0 < cop_multiplier <= 2 or t2 <= t1):
            return None
        if runtime_bounds and any(not runtime_bounds[key][0] <= v <= runtime_bounds[key][1]
                                  for key, v in (("t1_c", t1), ("t2_c", t2))):
            return None
        if self.uses_estimator(t1,t2,plr):
            from engine.models.model_interface import ChillerPredictor
            value = ChillerPredictor._carnot_cop(self,t1,t2,plr,reference_conditions)
            return (value*cop_multiplier, True) if value is not None and isfinite(value) and value > 0 else None
        if plr > 1:
            lo, hi = self._surface(t1,t2,.9), self._surface(t1,t2,1.0)
            if lo is None or hi is None:
                return None
            eir = 1/hi + (plr-1)*(1/hi-1/lo)/.1
            return (cop_multiplier/eir, True) if eir > 0 else None
        value = self._surface(t1,t2,plr)
        if value is None:
            from engine.models.model_interface import ChillerPredictor
            value = ChillerPredictor._carnot_cop(self,t1,t2,plr,reference_conditions)
            return (value*cop_multiplier, True) if value is not None and value > 0 else None
        return (value*cop_multiplier, False)
