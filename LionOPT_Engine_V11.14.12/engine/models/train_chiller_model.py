"""Build a chiller predictor from a performance table.

Run from the package root: py scripts/train_chiller_model.py
"""

import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import median

import numpy as np
from openpyxl import load_workbook
from sklearn.linear_model import LinearRegression
from sklearn.preprocessing import PolynomialFeatures

ROOT = Path(__file__).resolve().parents[2]
from engine.io.config import InputPaths  # noqa: E402
from engine.models.model_interface import ChillerEIRModel  # noqa: E402
from engine.io.report_format import report_json  # noqa: E402

MODEL_NAME = "TWSFV0210.1GC1H"
SOURCE_NAME = "TWSFV0210.1GC1H冷水机组.xlsx"
C_MODEL_SEQUENCE = "C-2-4-piecewise-interpolation-v1"


def read_samples(source: Path, require_cw_inlet=False):
    if source.suffix.lower() == ".csv":
        text = source.read_bytes()
        try:
            text = text.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = text.decode("gb18030")
        rows = list(csv.reader(text.splitlines()))
    else:
        book = load_workbook(source, read_only=True, data_only=True)
        rows = list(book.active.iter_rows(values_only=True))
        book.close()
    if not rows:
        raise ValueError("Chiller performance table is empty")
    required = ("冷冻水出水温度", "冷却水出水温度", "部分负荷率", "COP")
    header_row = next((i for i, row in enumerate(rows) if all(
        any(str(cell).startswith(label) for cell in row) for label in required)), None)
    if header_row is None:
        raise ValueError(f"Unexpected chiller source columns: {rows[0]!r}")
    headers = rows[header_row]
    serial_columns = {i for i, cell in enumerate(headers) if str(cell).strip() == "序号"}
    features, eirs, points, rated = [], [], [], []
    columns = {label: next(i for i, cell in enumerate(headers) if str(cell).startswith(label)) for label in required}
    for label in ("型号名称", "冷却水进水温度", "制冷量"):
        match = next((i for i, cell in enumerate(headers) if str(cell).startswith(label)), None)
        if match is not None:
            columns[label] = match
    if require_cw_inlet and "冷却水进水温度" not in columns:
        raise ValueError("C级按系统范围选样需要性能表提供冷却水进水温度，不能用出水温度代替")
    model_name = None
    seen = set()
    for row_number, row in enumerate(rows[header_row+1:], start=header_row+2):
        if not row or not any(value not in (None, "") for i, value in enumerate(row)
                              if i not in serial_columns):
            continue
        if len(row) <= max(columns.values()):
            raise ValueError(f"Row {row_number}: missing required columns")
        name = str(row[columns["型号名称"]]).strip() if "型号名称" in columns else source.stem
        if not name:
            raise ValueError(f"Row {row_number}: missing model name")
        if model_name is None:
            model_name = name
        if name != model_name:
            raise ValueError(f"Row {row_number}: mixed chiller models in one source")
        try:
            t1, t2, plr, cop = (float(row[columns[label]]) for label in required)
            cw_in = float(row[columns["冷却水进水温度"]]) if "冷却水进水温度" in columns else None
            cooling = float(row[columns["制冷量"]]) if "制冷量" in columns else None
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Row {row_number}: invalid numeric input") from exc
        if not all(np.isfinite(v) for v in (t1, t2, plr, cop)) or not (
                0 < plr <= 100 and cop > 0 and t2 > t1 and
                (cw_in is None or np.isfinite(cw_in) and t2 > cw_in) and
                (cooling is None or np.isfinite(cooling) and cooling > 0)):
            raise ValueError(f"Row {row_number}: invalid physical operating point")
        key = (t1, cw_in if cw_in is not None else t2, plr)
        if key in seen:
            raise ValueError(f"Row {row_number}: duplicate operating point {key}")
        seen.add(key)
        features.append((t1, t2, plr / 100))
        eirs.append(1 / cop)
        points.append((t1, cw_in if cw_in is not None else t2))
        if cw_in is not None and t1 == 7 and plr == 100:
            rated.append((cw_in, t2))
    if not features:
        raise ValueError("Chiller performance table has no valid operating points")
    # Multiple source rows at a rated inlet are collapsed to the mean T2 so sparse
    # tables can still carry more than one rated reference without ambiguity.
    rated_by_inlet = {}
    for inlet, outlet in rated:
        rated_by_inlet.setdefault(inlet, []).append(outlet)
    rated = [(inlet, float(np.mean(outlets))) for inlet, outlets in sorted(rated_by_inlet.items())]
    return np.asarray(features), np.asarray(eirs), points, rated, model_name


def carnot_calibration(x, eir, source_points):
    """Calibrate Carnot efficiency by observed PLR; never fabricate table rows."""
    eta_by_plr = {}
    condenser_rises = []
    rated_rises = []
    for (t1, t2, plr), value, (_, cw_inlet) in zip(x, eir, source_points):
        cop = 1 / float(value)
        eta = cop * (t2 - t1) / (t1 + 273.15)
        if not np.isfinite(eta) or eta <= 0:
            raise ValueError("Performance points cannot calibrate a positive Carnot efficiency")
        eta_by_plr.setdefault(float(plr), []).append(float(eta))
        rise = float(t2 - cw_inlet)
        if rise > 0:
            condenser_rises.append(rise)
            if np.isclose(plr, 1.0, atol=1e-8):
                rated_rises.append(rise)
    source_rises = rated_rises or condenser_rises
    if any(not np.isfinite(v) or v <= 0 for v in source_rises):
        raise ValueError("Performance points lack a positive condenser temperature rise")
    return {"eta_by_plr": [[plr, float(np.median(values))]
                            for plr, values in sorted(eta_by_plr.items())],
            "rated_delta_c": float(np.median(source_rises)) if source_rises else 0.,
            "calibration": "median observed COP/CarnotCOP by PLR; condenser rise median from 100% PLR or all rows"}


def metrics(expected_eir, predicted_eir, plrs=None):
    # P_chiller = Q_cooling * EIR, so relative EIR error is relative power error.
    power_error = np.abs(predicted_eir / expected_eir - 1) * 100
    cop_error = np.abs(expected_eir / predicted_eir - 1) * 100
    result = {"power_mape_percent": float(power_error.mean()),
              "power_p95_percent": float(np.percentile(power_error, 95)),
              "power_max_percent": float(power_error.max()),
              "cop_mape_percent": float(cop_error.mean()),
              "cop_p95_percent": float(np.percentile(cop_error, 95))}
    if plrs is not None:
        result["plr_groups"] = [
            {"plr": float(plr), "samples": int(mask.sum()),
             "cop_mape_percent": float(cop_error[mask].mean()),
             "cop_p95_percent": float(np.percentile(cop_error[mask], 95)),
             "power_mape_percent": float(power_error[mask].mean())}
            for plr in sorted(set(plrs))
            for mask in [np.isclose(plrs, plr, atol=1e-8, rtol=0)]
        ]
    return result


def train(source: Path, output: Path, degree=4, samples=None) -> dict:
    x, eir, source_points, rated, model_name = samples if samples is not None else read_samples(source)
    center = (x.max(axis=0) + x.min(axis=0)) / 2
    scale = (x.max(axis=0) - x.min(axis=0)) / 2
    if np.any(scale <= 0):
        raise ValueError("Source must vary T1/T2/PLR")
    polynomial = PolynomialFeatures(degree=degree, include_bias=True)
    design = polynomial.fit_transform((x - center) / scale)
    pairs = sorted(set(source_points))
    group_index = {pair: i for i, pair in enumerate(pairs)}
    holdout = np.array([group_index[pair] % 5 == 0 for pair in source_points])
    if holdout.sum() == 0 or (~holdout).sum() == 0:
        raise ValueError("Temperature-pair validation split is empty")
    probe = LinearRegression(fit_intercept=False).fit(design[~holdout], eir[~holdout])
    validation = metrics(eir[holdout], probe.predict(design[holdout]), x[holdout, 2])
    fitted = LinearRegression(fit_intercept=False).fit(design, eir)
    if not np.all(np.isfinite(fitted.coef_)) or np.any(fitted.predict(design) <= 0):
        raise ValueError("Invalid EIR fit; model was not saved")
    payload = {
        "schema_version": 1, "model_name": model_name,
        "source_file": source.name, "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "predictor_type": f"eir_poly{degree}",
        "inputs": ["chilled_water_outlet_c", "condenser_water_return_c", "part_load_ratio"],
        "target": "eir_kw_per_kw", "degree": degree, "sample_count": len(x),
        "normalization": [{"center": float(a), "scale": float(b)} for a, b in zip(center, scale)],
        "exponents": polynomial.powers_.tolist(), "coefficients": fitted.coef_.tolist(),
        "training_bounds": {name: [float(x[:, i].min()), float(x[:, i].max())]
                            for i, name in enumerate(("t1_c", "t2_c", "plr"))},
        "rated_t2_by_cw_inlet_c": rated,
        "carnot_calibration": carnot_calibration(x, eir, source_points),
        "validation": {"split": "unseen entire (T1, condenser inlet) groups, every fifth sorted pair",
                       "train_samples": int((~holdout).sum()), "test_samples": int(holdout.sum()), **validation},
        "full_fit": metrics(eir, fitted.predict(design)),
        "notes": "T2 is chiller condenser outlet to the tower. Higher-than-100% PLR uses EIR linear extrapolation from 90% and 100% at the same T1/T2."
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def can_train_response_surface(x, source_points) -> bool:
    if len(x) < 54 or len(set(x[:, 0])) < 3 or len(set(x[:, 1])) < 3:
        return False
    return sum(len(set(x[x[:, 0] == temp, 2])) >= 6 for temp in set(x[:, 0])) >= 3


def can_build_anchored_curve(x):
    return len(x) >= 6 and any(len(set(x[x[:, 0] == temp, 2])) >= 6
                               for temp in set(x[:, 0]))


def selected_predictor_type(x, source_points):
    if can_train_response_surface(x, source_points):
        return "eir_poly4+calibrated_carnot"
    if len(x) == 1:
        return "single_point_peak"
    if can_build_anchored_curve(x):
        return "anchored_local"
    return "rated_fallback"


def build_predictor(source: Path, output: Path, chiller_type=None, calibrations=None,
                    training_limits=None) -> dict:
    """Choose a response surface for dense tables, otherwise a sparse-data estimate."""
    x, eir, source_points, rated, model_name = read_samples(source)
    if can_train_response_surface(x, source_points):
        from engine.models.c_model_selection import select_c_model
        from engine.models.training_window import select_training_samples
        if training_limits is not None:
            # Verify the grouping coordinate really is condenser inlet, not the
            # legacy outlet fallback accepted by other modeling methods.
            read_samples(source, require_cw_inlet=True)
        samples, record = select_training_samples((x, eir, source_points, rated, model_name),
                                                 training_limits)
        result = select_c_model(source, samples, calibrations)
        result['training_set'] = record
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result
    if can_build_anchored_curve(x):
        from engine.models.anchored_curve import build_anchored_curve
        return build_anchored_curve(source, output)
    calibration = carnot_calibration(x, eir, source_points)
    single_point = len(x) == 1
    if single_point and not np.isclose(x[0, 2], 1.0, atol=1e-8, rtol=0):
        raise ValueError("Single-point performance table must provide 100% PLR COP (peak_plr=1)")
    payload = {
        "schema_version": 1, "model_name": model_name,
        "source_file": source.name,
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "predictor_type": "single_point_peak" if single_point else "calibrated_carnot", "sample_count": len(x),
        "training_bounds": {name: [float(x[:, i].min()), float(x[:, i].max())]
                            for i, name in enumerate(("t1_c", "t2_c", "plr"))},
        "rated_t2_by_cw_inlet_c": rated,
        "carnot_calibration": calibration,
        "notes": "Sparse-table independent estimate. COP equals calibrated Carnot efficiency times the water-temperature Carnot COP; efficiency is interpolated by PLR and held at the nearest measured PLR outside the table range.",
    }
    if single_point:
        from engine.models.chiller_coefficients import chiller_class, coefficients, peak_migrations, peak_plr_at
        chiller_type = chiller_type or chiller_class({'id': model_name, 'file': source})
        _, curvature, sensitivity = coefficients()[chiller_type]
        peak = peak_plr_at(chiller_type, float(x[0, 0]), float(x[0, 1]))
        payload['chiller_class'] = chiller_type
        payload["single_point_model"] = {
            "peak_cop": float((1 / eir[0]) * (1 + curvature*(1-peak)**2)),
            "peak_plr": peak, "part_load_curvature": curvature,
            "lift_sensitivity_per_c": sensitivity, "minimum_cop": min(2., float(1 / eir[0]))}
        if chiller_type in peak_migrations():
            payload['single_point_model']['peak_plr_migration'] = peak_migrations()[chiller_type]
        payload["notes"] = "Single-point estimate using project assumptions. Reference T1/T2 and per-device COP multiplier come only from 设备配置 at runtime. COP floor is applied after multiplier and curve corrections."
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def add_estimator_branch(source: Path, model_file: Path) -> dict:
    """Migrate a valid V2.3 EIR artifact without refitting its coefficients."""
    ChillerEIRModel.load(model_file, source)
    x, eir, source_points, _, _ = read_samples(source)
    data = json.loads(model_file.read_text(encoding="utf-8"))
    data["predictor_type"] = "eir_poly4"
    data["carnot_calibration"] = carnot_calibration(x, eir, source_points)
    temporary = model_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(model_file)
    return data


from engine.io.runtime_logging import LOGGER, operation_log


if __name__ == "__main__":
    with operation_log(ROOT):
        default_source = InputPaths.from_project().equipment_dir / SOURCE_NAME
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--source", type=Path, default=default_source)
        parser.add_argument("--output", type=Path)
        args = parser.parse_args()
        if args.output is None:
            args.output = InputPaths.from_project().chiller_model if args.source.name == SOURCE_NAME else ROOT / "models" / f"{args.source.stem}_predictor.json"
        LOGGER.info("模型训练开始 | 性能表=%s | 输出=%s", args.source.resolve(), args.output.resolve())
        from engine.models.training_window import configured_limits
        result = build_predictor(args.source, args.output,
                                 training_limits=configured_limits(InputPaths.from_project()))
        LOGGER.info("模型训练完成 | 输出=%s | 样本数=%s | 模型=%s", args.output.resolve(),
                    result["sample_count"], result["predictor_type"])
        print(report_json({"artifact": str(args.output), "sample_count": result["sample_count"],
                          "predictor_type": result["predictor_type"],
                          "validation": result.get("validation"), "full_fit": result.get("full_fit")},
                          indent=2))
