"""Fast, dependency-free inference from an offline scikit-learn EIR fit."""

import hashlib
import json
from dataclasses import dataclass
from functools import cached_property, lru_cache
from math import exp, isfinite
from pathlib import Path
from engine.io.report_format import format_number


@dataclass(frozen=True)
class ChillerEIRModel:
    name: str
    source_sha256: str
    source_file: str
    normalization: tuple
    terms: tuple
    bounds: dict
    rated_points: tuple

    @classmethod
    def load(cls, model_file: Path, source_file: Path):
        if not model_file.is_file():
            raise FileNotFoundError(f"Chiller model missing: {model_file}. Run py scripts/train_chiller_models.py")
        data = json.loads(model_file.read_text(encoding="utf-8"))
        degree = data.get('degree')
        if data.get("schema_version") != 1 or degree not in (2, 4) or data.get("source_file") != source_file.name:
            raise ValueError(f"Invalid model schema or source for {source_file.name}; retrain with scripts/train_chiller_model.py")
        if hashlib.sha256(source_file.read_bytes()).hexdigest() != data.get("source_sha256"):
            raise ValueError(f"Chiller source changed: {source_file.name}; retrain with scripts/train_chiller_model.py")
        powers, coefficients = data["exponents"], data["coefficients"]
        if len(powers) != (10 if degree == 2 else 35) or len(coefficients) != len(powers) or any(len(p) != 3 for p in powers):
            raise ValueError("Invalid three-input response-surface coefficient count")
        if any(not isfinite(float(c)) for c in coefficients) or any(
                any(not isinstance(v, int) or v < 0 for v in p) or sum(p) > degree for p in powers):
            raise ValueError("Invalid polynomial coefficients or exponents")
        if len(data["normalization"]) != 3 or any(not isfinite(float(n["center"])) or
                not isfinite(float(n["scale"])) or n["scale"] <= 0 for n in data["normalization"]):
            raise ValueError("Invalid model normalization")
        return cls(data["model_name"], data["source_sha256"], data["source_file"],
                   tuple((float(n["center"]), float(n["scale"])) for n in data["normalization"]),
                   tuple((tuple(map(int, p)), float(c)) for p, c in zip(powers, coefficients)),
                   data["training_bounds"], tuple((float(a), float(b)) for a, b in data["rated_t2_by_cw_inlet_c"]))

    def _eir(self, t1: float, t2: float, plr: float) -> float | None:
        return self._eir_cache(t1, t2, plr)

    @cached_property
    def _eir_cache(self):
        return lru_cache(maxsize=4096)(self._eir_uncached)

    def _eir_uncached(self, t1: float, t2: float, plr: float) -> float | None:
        values = tuple((v - offset) / scale for v, (offset, scale) in zip((t1, t2, plr), self.normalization))
        powers = tuple((1.0, v, v*v, v*v*v, v*v*v*v) for v in values)
        result = sum(coef * powers[0][a] * powers[1][b] * powers[2][c]
                     for (a, b, c), coef in self.terms)
        return result if isfinite(result) and result > 0 else None

    def cop(self, t1: float, t2: float, plr: float, maximum_plr: float) -> tuple[float, bool] | None:
        if not all(isfinite(v) for v in (t1, t2, plr, maximum_plr)) or plr <= 0 or plr > maximum_plr + 1e-8:
            return None
        if plr < self.bounds["plr"][0] - 1e-8:
            return None
        # The training range is broader than the configured user temperature limits.
        if any(v < self.bounds[key][0] - 1e-8 or v > self.bounds[key][1] + 1e-8
               for key, v in (("t1_c", t1), ("t2_c", t2))):
            return None
        if plr > 1:
            lo, hi = self._eir(t1, t2, .9), self._eir(t1, t2, 1.0)
            eir = hi + (plr - 1) * (hi - lo) / .1 if lo is not None and hi is not None else None
            extrapolated = True
        else:
            eir = self._eir(t1, t2, plr)
            extrapolated = False
        return (1 / eir, extrapolated) if eir is not None and isfinite(eir) and eir > 0 else None

    def rated_t2(self, cw_inlet_c: float) -> float:
        points = self.rated_points
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 <= cw_inlet_c <= x1:
                return y0 + (y1 - y0) * (cw_inlet_c - x0) / (x1 - x0)
        # Exploratory-only proxy for the tower rating calculation at 32 C.
        # The manufacturer table has no CH-02 100% PLR point above 30 C.
        if len(points) > 1 and points[-1][0] < cw_inlet_c <= points[-1][0] + 2:
            (x0, y0), (x1, y1) = points[-2:]
            return y1 + (y1-y0) * (cw_inlet_c-x1) / (x1-x0)
        raise ValueError(f"Tower rated condenser inlet {format_number(cw_inlet_c)}°C is outside model reference points")


@dataclass(frozen=True)
class ChillerPredictor:
    """Per-performance-table predictor with an independent calibrated estimate path.

    Dense tables use the EIR response surface; sparse multi-PLR tables use a
    separately fitted peak curve. Other sparse tables and points outside a dense
    table's domain retain the Carnot estimate. The equipment review workbook
    supplies hard runtime limits.
    """

    name: str
    source_sha256: str
    source_file: str
    bounds: dict
    rated_points: tuple
    eta_by_plr: tuple
    rated_delta_c: float
    primary: ChillerEIRModel | None = None
    single_point_model: dict | None = None
    selection_policy: str | None = None
    training_set: dict | None = None

    @classmethod
    def load(cls, model_file: Path, source_file: Path):
        if not model_file.is_file():
            raise FileNotFoundError(f"Chiller model missing: {model_file}. Run py scripts/train_chiller_models.py")
        data = json.loads(model_file.read_text(encoding="utf-8"))
        if (data.get("schema_version") not in (1, 3) or data.get("source_file") != source_file.name or
                (data.get("schema_version") == 3 and data.get("predictor_type") not in {
                    "anchored_local", "c_anchored_interpolation"})):
            raise ValueError(f"Invalid predictor schema or source for {source_file.name}")
        digest = hashlib.sha256(source_file.read_bytes()).hexdigest()
        if digest != data.get("source_sha256"):
            raise ValueError(f"Chiller source changed: {source_file.name}; rebuild with scripts/train_chiller_models.py")
        kind = data.get("predictor_type", "eir_poly4")
        if kind == "piecewise_quadratic_rsm":
            from engine.models.piecewise_rsm import PiecewiseRSMPredictor
            return PiecewiseRSMPredictor.load(model_file, source_file)
        if kind == "multi_point_peak":
            from engine.models.peak_curve import PeakCurvePredictor
            return PeakCurvePredictor.load(model_file, source_file)
        if kind in {"anchored_local", "c_anchored_interpolation"}:
            from engine.models.anchored_curve import AnchoredLocalPredictor
            return AnchoredLocalPredictor.load(model_file, source_file)
        primary = ChillerEIRModel.load(model_file, source_file) if kind in {"eir_poly2", "eir_poly4"} else None
        if kind not in {"eir_poly2", "eir_poly4", "calibrated_carnot", "single_point_peak"}:
            raise ValueError(f"Unknown chiller predictor type: {kind}")
        calibration = data.get("carnot_calibration")
        if not isinstance(calibration, dict):
            raise ValueError(f"Predictor lacks independent Carnot calibration: {source_file.name}")
        bounds = data.get("training_bounds")
        if not isinstance(bounds, dict) or any(
                key not in bounds or len(bounds[key]) != 2 or
                not all(isfinite(float(v)) for v in bounds[key]) or float(bounds[key][0]) > float(bounds[key][1])
                for key in ("t1_c", "t2_c", "plr")):
            raise ValueError("Invalid chiller training bounds")
        eta_by_plr = tuple((float(point[0]), float(point[1]))
                           for point in calibration.get("eta_by_plr", []))
        if not eta_by_plr or any(not isfinite(plr) or not isfinite(eta) or plr <= 0 or eta <= 0
                                 for plr, eta in eta_by_plr):
            raise ValueError("Invalid Carnot-efficiency calibration")
        if any(b[0] <= a[0] for a, b in zip(eta_by_plr, eta_by_plr[1:])):
            raise ValueError("Carnot calibration PLR values must be unique and increasing")
        rated_points = tuple((float(a), float(b)) for a, b in data.get("rated_t2_by_cw_inlet_c", []))
        rated_delta = float(calibration.get("rated_delta_c", 0))
        if not isfinite(rated_delta) or rated_delta < 0:
            raise ValueError("Invalid rated condenser temperature-rise estimate")
        if primary is not None and data.get("carnot_calibration") is None:
            raise ValueError("EIR response surface is missing its estimate branch")
        single_point = data.get("single_point_model")
        if kind == "single_point_peak":
            if (not isinstance(single_point, dict) or data.get("sample_count") != 1 or
                    not all(key in single_point and isfinite(float(single_point[key])) for key in
                            ("peak_cop", "peak_plr", "part_load_curvature",
                             "lift_sensitivity_per_c", "minimum_cop")) or
                    not (single_point["peak_cop"] > 0 and 0 < single_point["peak_plr"] <= 1 and
                         single_point["part_load_curvature"] >= 0 and
                         single_point["lift_sensitivity_per_c"] >= 0 and
                         single_point["minimum_cop"] > 0)):
                raise ValueError("Invalid single-point peak model; rebuild predictor")
        elif data.get("sample_count") == 1:
            raise ValueError("Legacy single-point predictor; rebuild with V3.0 rules")
        return cls(data["model_name"], digest, source_file.name,
                   {key: [float(v) for v in value] for key, value in bounds.items()},
                   rated_points, eta_by_plr, rated_delta, primary, single_point,
                   data.get('model_selection', {}).get('selection_policy'),
                   data.get('training_set'))

    @property
    def predictor_type(self) -> str:
        if self.single_point_model is not None:
            return "single_point_peak"
        return (f"eir_poly{max(sum(power) for power, _ in self.primary.terms)}+calibrated_carnot"
                if self.primary is not None else "calibrated_carnot")

    def uses_estimator(self, t1: float, t2: float, plr: float) -> bool:
        if self.primary is None:
            return True
        bounds = self.primary.bounds
        if (t1 < bounds["t1_c"][0] - 1e-8 or t1 > bounds["t1_c"][1] + 1e-8 or
                t2 < bounds["t2_c"][0] - 1e-8 or t2 > bounds["t2_c"][1] + 1e-8 or
                plr < bounds["plr"][0] - 1e-8):
            return True
        if plr > 1:
            lo, hi = self.primary._eir(t1, t2, .9), self.primary._eir(t1, t2, 1.0)
            eir = hi + (plr - 1) * (hi - lo) / .1 if lo is not None and hi is not None else None
            return eir is None or not isfinite(eir) or eir <= 0
        eir = self.primary._eir(t1, t2, plr)
        return eir is None or not isfinite(eir) or eir <= 0

    @staticmethod
    def _inside_runtime(value: float, bounds: dict | None, key: str) -> bool:
        if bounds is None or key not in bounds:
            return True
        low, high = bounds[key]
        return isfinite(float(low)) and isfinite(float(high)) and float(low) <= value <= float(high)

    def _carnot_cop(self, t1: float, t2: float, plr: float,
                    reference_conditions: dict | None = None) -> float | None:
        if t2 <= t1 or t1 <= -273.15:
            return None
        calibration = self.eta_by_plr
        if plr <= calibration[0][0]:
            eta = calibration[0][1]
        elif plr >= calibration[-1][0]:
            eta = calibration[-1][1]
        else:
            eta = next(a_eta + (b_eta - a_eta) * (plr - a_plr) / (b_plr - a_plr)
                       for (a_plr, a_eta), (b_plr, b_eta) in zip(calibration, calibration[1:])
                       if a_plr <= plr <= b_plr)
        carnot_current = (t1 + 273.15) / (t2 - t1)
        if reference_conditions is None:
            return eta * carnot_current
        ref_t1 = float(reference_conditions["t1_c"])
        ref_t2 = float(reference_conditions["t2_c"])
        if ref_t2 <= ref_t1 or ref_t1 <= -273.15:
            return None
        carnot_reference = (ref_t1 + 273.15) / (ref_t2 - ref_t1)
        # Project rule: use half the Carnot COP relative change. This returns
        # the calibrated COP exactly at the configured reference temperatures.
        return eta * carnot_reference * (carnot_current / carnot_reference) ** 0.5

    def cop(self, t1: float, t2: float, plr: float, maximum_plr: float,
            runtime_bounds: dict | None = None,
            reference_conditions: dict | None = None,
            cop_multiplier: float = 1.0) -> tuple[float, bool] | None:
        values = (t1, t2, plr, maximum_plr)
        if (not all(isfinite(v) for v in values) or plr <= 0 or
                plr > maximum_plr + 1e-8 or not isfinite(cop_multiplier) or not 0 < cop_multiplier <= 2 or
                not self._inside_runtime(t1, runtime_bounds, "t1_c") or
                not self._inside_runtime(t2, runtime_bounds, "t2_c")):
            return None
        if self.single_point_model is not None:
            if reference_conditions is None or t2 <= t1 or t1 <= -273.15:
                return None
            ref_t1, ref_t2 = (float(reference_conditions[key]) for key in ("t1_c", "t2_c"))
            if not all(isfinite(v) for v in (ref_t1, ref_t2)) or ref_t2 <= ref_t1 or ref_t1 <= -273.15:
                return None
            model = self.single_point_model
            lift_delta = (t2 - t1) - (ref_t2 - ref_t1)
            peak_plr = model['peak_plr']
            migration = model.get('peak_plr_migration')
            if migration is not None:
                fit_t1 = max(migration['t1_c'][0], min(t1, migration['t1_c'][1]))
                fit_t2 = max(migration['t2_c'][0], min(t2, migration['t2_c'][1]))
                peak_plr = min(1., max(migration['minimum'], migration['base'] +
                    migration['chilled_slope'] * (fit_t1 - migration.get('reference_t1_c', 7.)) +
                    migration['condenser_slope'] * (fit_t2 - migration.get('reference_t2_c', 32.))))
            try:
                value = (model["peak_cop"] * cop_multiplier /
                         (1 + model["part_load_curvature"] * (plr - peak_plr) ** 2) *
                         exp(-model["lift_sensitivity_per_c"] * lift_delta))
            except OverflowError:
                return None
            return (max(model["minimum_cop"], value), True) if isfinite(value) else None
        if self.primary is not None and not self.uses_estimator(t1, t2, plr):
            result = self.primary.cop(t1, t2, plr, maximum_plr)
            if result is not None:
                return (result[0] * cop_multiplier, result[1])
        cop = self._carnot_cop(t1, t2, plr, reference_conditions)
        return (cop * cop_multiplier, True) if cop is not None and isfinite(cop) and cop > 0 else None

    def rated_t2(self, cw_inlet_c: float) -> float:
        if self.primary is not None:
            try:
                return self.primary.rated_t2(cw_inlet_c)
            except ValueError:
                pass
        for (x0, y0), (x1, y1) in zip(self.rated_points, self.rated_points[1:]):
            if x0 <= cw_inlet_c <= x1:
                return y0 + (y1 - y0) * (cw_inlet_c - x0) / (x1 - x0)
        if self.rated_delta_c <= 0:
            raise ValueError('源表未提供冷却水进水温度，无法推算对应出水温度')
        return cw_inlet_c + self.rated_delta_c
