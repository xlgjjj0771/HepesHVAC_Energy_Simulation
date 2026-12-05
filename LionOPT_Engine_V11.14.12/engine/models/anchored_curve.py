"""B-grade chiller: exact source anchors, local interpolation and labelled extrapolation."""

import hashlib
import json
from math import exp, isfinite
from collections import defaultdict

import numpy as np
from scipy.interpolate import LinearNDInterpolator, PchipInterpolator
from scipy.spatial import ConvexHull, QhullError

from engine.models.train_chiller_model import metrics, read_samples


def _payload(source, x, eir, groups, rated, name):
    points = [[*map(float, row), float(1 / value)] for row, value in zip(x, eir)]
    seen = {}
    for t1, t2, plr, cop in points:
        key = (round(t1, 8), round(t2, 8), round(plr, 8))
        if key in seen and abs(seen[key] - cop) > 1e-8:
            raise ValueError(f"{source.name}: 相同T1/T2/PLR对应不同COP: {key}")
        seen[key] = cop
    conditions = defaultdict(list)
    for t1, t2, plr, cop in points:
        conditions[(t1, plr)].append((t2, cop))
    slopes = [-np.polyfit([a for a, _ in group], np.log([b for _, b in group]), 1)[0]
              for group in conditions.values() if len(group) >= 3 and
              np.ptp([a for a, _ in group]) >= 2.]
    sensitivity = float(np.median(slopes)) if slopes else .02
    identified = bool(slopes and 0 < sensitivity <= .1)
    if not identified:
        sensitivity = .02
    return {"schema_version": 3, "predictor_type": "anchored_local",
            "model_name": name, "source_file": source.name,
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "sample_count": len(x), "points": points,
            "rated_t2_by_cw_inlet_c": rated,
            "rated_delta_c": float(np.median([row[1]-pair[1] for row, pair in zip(x, groups)])),
            "t2_sensitivity": sensitivity, "t2_identified": identified,
            "training_bounds": {key: [float(x[:, i].min()), float(x[:, i].max())]
                                for i, key in enumerate(("t1_c", "t2_c", "plr"))},
            "method": "source anchors + local linear/PCHIP interpolation + marked boundary extrapolation"}


def build_anchored_curve(source, output, samples=None):
    x, eir, groups, rated, name = samples if samples is not None else read_samples(source)
    if len(x) < 6 or not any(len(set(x[x[:, 0] == temp, 2])) >= 6 for temp in set(x[:, 0])):
        raise ValueError(f"B级至少需要同一冷冻水出水温度下6个不同PLR: {source.name}")
    data = _payload(source, x, eir, groups, rated, name)
    pairs = sorted(set(groups))
    if len(pairs) >= 5:
        held = {pair for i, pair in enumerate(pairs) if i % 5 == 0}
        test = {pair for i, pair in enumerate(pairs) if i % 5 == 1}
        for label, selected in (("validation", held), ("test", test)):
            mask = np.asarray([pair in selected for pair in groups])
            if mask.any() and (~mask).sum() >= 4:
                subset = _payload(source, x[~mask], eir[~mask],
                                  [pair for pair, excluded in zip(groups, mask) if not excluded], rated, name)
                model = AnchoredLocalPredictor(subset)
                predictions = [model.cop(*map(float, row), 1.) for row in x[mask]]
                data[label] = {"split": "entire (T1, condenser inlet) groups, index mod 5",
                               **metrics(eir[mask], np.asarray([1 / value[0] for value in predictions]),
                                         x[mask, 2])}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


class AnchoredLocalPredictor:
    def __init__(self, data, reference=None, target=None, prior=None):
        self.data = data
        self.reference = reference
        self.target = target
        self.prior = prior or {"t1_sensitivity": .02,
                               "t2_sensitivity": data.get("t2_sensitivity", .02),
                               "peak_plr": .95, "curvature": 2.5}
        source = np.asarray(data["points"], dtype=float)
        self.source_lookup = {(round(a, 8), round(b, 8), round(c, 8)): float(y)
                              for a, b, c, y in source}
        anchors = list(data["points"])
        if reference is not None:
            key = (round(float(reference["t1_c"]), 8), round(float(reference["t2_c"]), 8), 1.)
            anchors = [row for row in anchors if tuple(round(v, 8) for v in row[:3]) != key]
            anchors.append([*key, float(target)])
        unique = {tuple(round(v, 8) for v in row[:3]): row for row in anchors}
        points = np.asarray(list(unique.values()), dtype=float)
        self._coordinates = points[:, :3]
        self._values = points[:, 3]
        self._center = self._coordinates.mean(axis=0)
        self._scale = np.maximum(np.ptp(self._coordinates, axis=0), 1.)
        normalized = (self._coordinates - self._center) / self._scale
        _, singular, basis = np.linalg.svd(normalized - normalized.mean(axis=0), full_matrices=False)
        self._rank = int(sum(singular > max(singular[0], 1.) * 1e-9))
        self._basis = basis[:self._rank].T
        projected = normalized @ self._basis
        self._projected = projected
        self._interpolator = None
        self._hull_edges = None
        if self._rank >= 2 and len(points) >= self._rank + 1:
            try:
                self._interpolator = LinearNDInterpolator(projected, self._values, fill_value=np.nan)
                if self._rank == 2:
                    self._hull_edges = ConvexHull(projected).simplices
            except QhullError:
                self._rank = 1
                self._basis = basis[:1].T
                self._projected = normalized @ self._basis
        if self._rank == 1:
            order = np.argsort(self._projected[:, 0])
            axis = self._projected[order, 0]
            if np.any(np.diff(axis) <= 1e-9):
                raise ValueError("B级性能点无法形成无冲突的局部插值轴")
            self._axis = axis
            self._interpolator = PchipInterpolator(axis, self._values[order], extrapolate=False)

    @classmethod
    def load(cls, path, source):
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data.get("schema_version") != 3 or data.get("predictor_type") not in {
                "anchored_local", "c_anchored_interpolation"} or
                data.get("source_file") != source.name or
                data.get("source_sha256") != hashlib.sha256(source.read_bytes()).hexdigest() or
                len(data.get("points", [])) < 4):
            raise ValueError(f"B级模型与性能表不一致: {source.name}")
        if any(len(row) != 4 or not all(isfinite(float(v)) for v in row) or row[3] <= 0
               for row in data["points"]):
            raise ValueError("B级性能点无效")
        return cls(data)

    def __deepcopy__(self, memo):
        return self  # A loaded predictor is immutable and shared by equipment copies.

    def with_rated_anchor(self, reference, target, prior):
        return type(self)(self.data, reference, target, prior)

    @property
    def name(self):
        return self.data["model_name"]

    @property
    def source_sha256(self):
        return self.data["source_sha256"]

    @property
    def predictor_type(self):
        return self.data['predictor_type']

    @property
    def selection_policy(self):
        return self.data.get('model_selection', {}).get('selection_policy')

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
                return y0 + (y1 - y0) * (cw_inlet_c - x0) / (x1 - x0)
        if self.data["rated_delta_c"] <= 0:
            raise ValueError('源表未提供冷却水进水温度，无法推算对应出水温度')
        return cw_inlet_c + self.data["rated_delta_c"]

    def _boundary(self, coordinate):
        if self._rank == 1:
            return np.asarray([min(max(coordinate[0], self._axis[0]), self._axis[-1])])
        if self._rank == 2:
            edges = self._projected[self._hull_edges]
            start, direction = edges[:, 0], edges[:, 1] - edges[:, 0]
            ratio = np.clip(np.sum((coordinate - start) * direction, axis=1) /
                            np.sum(direction * direction, axis=1), 0., 1.)
            candidates = start + ratio[:, None] * direction
            return candidates[np.argmin(np.sum((candidates - coordinate) ** 2, axis=1))]
        return self._projected[np.argmin(np.sum((self._projected-coordinate) ** 2, axis=1))]

    def _predict(self, t1, t2, plr):
        key = (round(t1, 8), round(t2, 8), round(plr, 8))
        rated = self.reference
        if rated is not None and key == (round(float(rated["t1_c"]), 8),
                                        round(float(rated["t2_c"]), 8), 1.):
            return float(self.target), False
        if key in self.source_lookup:
            return self.source_lookup[key], False
        point = np.asarray([t1, t2, plr]); normalized = (point-self._center)/self._scale
        coordinate = normalized @ self._basis
        foot = coordinate @ self._basis.T
        off_plane = np.linalg.norm(normalized-foot) > 1e-8
        value = float(np.asarray(self._interpolator(coordinate)).item())
        if isfinite(value) and value > 0 and not off_plane:
            return value, False
        boundary = coordinate if isfinite(value) and value > 0 else self._boundary(coordinate)
        base = value if isfinite(value) and value > 0 else float(np.asarray(self._interpolator(boundary)).item())
        if not isfinite(base):
            boundary = boundary*(1-1e-9) + self._projected.mean(axis=0)*1e-9
            base = float(np.asarray(self._interpolator(boundary)).item())
        base_point = (boundary @ self._basis.T) * self._scale + self._center
        t1b, t2b, pb = base_point
        prior = self.prior
        peak, curvature = prior["peak_plr"], prior["curvature"]
        value = (base * exp(prior["t1_sensitivity"]*(t1-t1b) -
                            prior["t2_sensitivity"]*(t2-t2b)) *
                 (1 + curvature*(pb-peak)**2) / (1 + curvature*(plr-peak)**2))
        return value, True

    def uses_estimator(self, t1, t2, plr):
        return self._predict(t1, t2, plr)[1]

    def cop(self, t1, t2, plr, maximum_plr, runtime_bounds=None,
            reference_conditions=None, cop_multiplier=1.):
        if (not all(isfinite(v) for v in (t1, t2, plr, maximum_plr, cop_multiplier)) or
                plr <= 0 or plr > maximum_plr + 1e-8 or t2 <= t1 or
                not 0 < cop_multiplier <= 2):
            return None
        if runtime_bounds and any(not (runtime_bounds[key][0] <= v <= runtime_bounds[key][1])
                                  for key, v in (("t1_c", t1), ("t2_c", t2))):
            return None
        value, extrapolated = self._predict(t1, t2, plr)
        value *= cop_multiplier
        return (value, extrapolated) if isfinite(value) and value > 0 else None
