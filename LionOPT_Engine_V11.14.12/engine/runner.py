"""Load plant inputs, run dispatch modes, and expose the command-line entry point."""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from openpyxl import load_workbook

from engine.dispatch import normalize_optimizer
from engine.dispatch.chiller_scheduling import schedule_all, startup_multiplier
from engine.dispatch.control_strategies import MODES, M2_RESERVE, input_issues, schedule_strategy, mode_plant
from engine.io.config import InputPaths, equipment_references, load_plant
from engine.io.dispatch_report import write_json, write_schedule_csv
from engine.io.load_generate import inspect_cooling_load, read_intervals
from engine.io.report_format import format_number, report_json
from engine.io.runtime_logging import energy_result_log
from engine.models.model_quality import assess_models, resolve_model_decision
from engine.models.pump_lookup import pump_flow_ranges


# 模式结果缓存：输入未变的模式直接复用 output/<mode>/dispatch_result.json。
# 引擎计算结果逻辑变化时应递增 RESULT_CACHE_SCHEMA，使旧缓存整体失效。
RESULT_CACHE_SCHEMA = 15
RESULT_CACHE_FILE = "result_cache.json"
CACHE_SHEETS = ("系统与运行参数", "设备配置")


def _schedule_name(mode):
    return f"dispatch_schedule_V11.11_{mode}.csv"


def _file_digest(path):
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def _calendar_key(stamp):
    return stamp.isoformat()[5:]


def _time_signature(value, origin):
    stamp = datetime.fromisoformat(value)
    return [_calendar_key(stamp), (stamp - origin).total_seconds()]


def _load_digest(segments):
    """Hash physical load/weather/time coverage rather than file names or civil year."""
    origin = datetime.fromisoformat(segments[0][0]['time'])
    return [[{**row, 'time': _time_signature(row['time'], origin)} for row in segment]
            for segment in segments]


def _config_digest(workbook):
    """只哈希系统与运行参数、设备配置两张表；控制策略按模式单独参与指纹。"""
    try:
        book = load_workbook(workbook, read_only=True, data_only=True)
    except (OSError, ValueError):
        return None
    try:
        digest = hashlib.sha256()
        for name in CACHE_SHEETS:
            for row in book[name].iter_rows(values_only=True):
                # 工程名称只用于界面及报告标识，不是计算条件。
                # 仅屏蔽系统基础参数中该字段的值；同行其他列及其他表完全保留。
                if name == "系统与运行参数" and len(row) >= 3 and row[:2] == ("基础", "项目名称"):
                    row = (*row[:2], "<project-name>", *row[3:])
                digest.update(repr(row).encode("utf-8"))
        return digest.hexdigest()
    finally:
        book.close()


def _engine_digest():
    """引擎源码指纹：源码改动或缓存口径变化都会使旧结果失效。"""
    digest = hashlib.sha256(str(RESULT_CACHE_SCHEMA).encode("utf-8"))
    if getattr(sys, "frozen", False):
        digest.update((_file_digest(sys.executable) or "").encode("ascii"))
    root = Path(__file__).resolve().parent
    for path in sorted(root.rglob("*.py")):
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _path_digest(path):
    return _file_digest(path) if path is not None and Path(path).is_file() else None


def _base_fingerprint(paths, plant, model_decision, segments=None):
    """所有模式共用的输入指纹：负荷、系统/设备配置、性能表、模型文件与决策。"""
    performance = sorted({item["file"]
                          for item in plant.get("all_equipment", {}).values()
                          if item.get("file")})
    models = sorted({item["model_file"] for item in plant["equipment"].values()
                     if item.get("model_file")})
    configuration = getattr(paths, "configuration_workbook", None)
    if segments is None:
        segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
    payload = {
        "schema": RESULT_CACHE_SCHEMA,
        "engine": _engine_digest(),
        "configuration": [configuration.name if configuration else None,
                          _config_digest(configuration) if configuration else None],
        "cooling_load": _load_digest(segments),
        "performance": [[path.name, _file_digest(path)] for path in performance],
        "chiller_model": _path_digest(getattr(paths, "chiller_model", None)),
        "model_registry": _path_digest(getattr(paths, "model_registry", None)),
        "model_files": [[name, _path_digest(paths.root / name)] for name in models],
        "model_decision": model_decision,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _mode_fingerprint(base, plant, mode, optimizer_method):
    """在共用指纹上叠加本模式控制参数；优化器只影响 M4。"""
    payload = {"base": base, "mode": mode,
               "controls": plant.get("strategy_controls", {}).get(mode),
               "flow_controls": plant.get("strategy_flow_controls", {}).get(mode),
               "optimizer": optimizer_method if mode == "M4" else None}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _cached_result(paths, mode, fingerprint):
    folder = paths.root / "output" / mode
    meta_path = folder / RESULT_CACHE_FILE
    result_path = folder / "dispatch_result.json"
    schedule_path = folder / _schedule_name(mode)
    if not (meta_path.is_file() and result_path.is_file() and schedule_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if (not isinstance(meta, dict) or meta.get("schema") != RESULT_CACHE_SCHEMA
                or meta.get("fingerprint") != fingerprint):
            return None
        raw = result_path.read_bytes()
        if (meta.get("result_sha256") != hashlib.sha256(raw).hexdigest()
                or meta.get("schedule_sha256") != _file_digest(schedule_path)):
            return None
        result = json.loads(raw)
        return result if isinstance(result, dict) and result.get("mode") == mode else None
    except (OSError, ValueError):
        return None


def _refresh_cached_dates(result, segments, paths):
    """Relabel cached physical results to the current input's report calendar.

    All event times are shifted relative to their specific interval (including
    end-of-day/leap-day crossings). Refuse a cache whose row layout disagrees.
    """
    old_rows = [row for segment in result['segments'] for row in segment['rows']]
    new_rows = [row for segment in segments for row in segment]
    if result.get('status') == 'input_required':
        new_rows = []
    if len(old_rows) != len(new_rows):
        raise ValueError('Cached time axis length differs')
    by_row = {}
    changes = result.get('cooling_load_workbook') != paths.cooling_load_workbook.name
    for old, new in zip(old_rows, new_rows):
        a, b = datetime.fromisoformat(old['time']), datetime.fromisoformat(new['time'])
        if old['row'] != new['row'] or _calendar_key(a) != _calendar_key(b) or old['hours'] != new['hours']:
            raise ValueError('Cached time axis differs')
        by_row[old['row']] = (a, b, new['hours'])
        changes |= a != b
    if not changes:
        return False

    def relabel(value, context=None):
        if isinstance(value, list):
            for item in value:
                relabel(item, context)
        elif isinstance(value, dict):
            context = by_row.get(value.get('row'), context)
            if context is not None:
                a, b, hours = context
                if isinstance(value.get('time'), str):
                    current = datetime.fromisoformat(value['time'])
                    value['time'] = (b + (current - a)).isoformat()
                if 'start_time' in value:
                    value['start_time'] = b.strftime('%m-%d %H:%M')
                if 'end_time' in value:
                    value['end_time'] = (b + timedelta(hours=hours)).strftime('%m-%d %H:%M')
            for key, child in value.items():
                if key not in ('time', 'start_time', 'end_time'):
                    relabel(child, context)
    relabel(result)
    result['cooling_load_workbook'] = paths.cooling_load_workbook.name
    return True


def _publish_result(paths, plant, mode, result, fingerprint, elapsed_s):
    output = paths.root / 'output' / mode
    output.mkdir(parents=True, exist_ok=True)
    rows = [row for segment in result['segments'] for row in segment['rows']]
    with TemporaryDirectory(dir=output) as temporary:
        staged = Path(temporary)
        schedule_path = staged / _schedule_name(mode)
        write_schedule_csv(schedule_path, rows, plant)
        write_json(staged / 'dispatch_result.json', result)
        _write_cache(staged, mode, fingerprint, elapsed_s, schedule_path)
        for name in (schedule_path.name, 'dispatch_result.json', RESULT_CACHE_FILE):
            (staged / name).replace(output / name)


def _write_cache(folder, mode, fingerprint, elapsed_s, schedule_path):
    write_json(folder / RESULT_CACHE_FILE,
               {"schema": RESULT_CACHE_SCHEMA, "mode": mode, "fingerprint": fingerprint,
                "engine_version": "V11.14.12", "elapsed_s": round(elapsed_s, 3),
                "result_sha256": _file_digest(folder / "dispatch_result.json"),
                "schedule_sha256": _file_digest(schedule_path),
                "created": datetime.now().isoformat(timespec="seconds")})


def preflight(paths):
    references = equipment_references(paths)
    plant = load_plant(paths)
    segments, _ = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
    design_valley, valley_used = effective_valley_load(plant, segments)
    return {
        "design_valley_load_kw": design_valley,
        "effective_valley_load_kw": valley_used,
        "project_root": ".",
        "input_directories": {
            "equipment": str(paths.equipment_dir.relative_to(paths.root)),
            "cooling_load": str(paths.cooling_load_dir.relative_to(paths.root)),
        },
        "config_file": paths.configuration_workbook.name,
        "equipment_counts": dict(Counter(item["kind"] for item in references.values())),
        "equipment_files": {key: item["file"].name if item["file"] else None for key, item in references.items()},
        "equipment_models": equipment_model_report(plant),
        "configuration_notes": plant["configuration_notes"],
        "equipment_connections": plant["topology"],
        "strategy_controls": plant["strategy_controls"],
        "chw_flow_control": plant["chw_flow_control"],
        "strategy_flow_controls": plant["strategy_flow_controls"],
        "strategy_input_issues": {mode: input_issues(plant, mode) for mode in MODES},
        "rated_cop_priority": sorted(((d["id"], d.get("rated_cop")) for d in plant["equipment"].values()
                                       if d["kind"] == "主机"), key=lambda pair: (-(pair[1] or 0), pair[0])),
        "logical_bindings": {d["id"]: d["logical_bindings"] for d in plant["equipment"].values() if d["kind"] == "主机"},
        "chiller_bindings": {item["id"]: {key: item[key] for key in plant["topology"]}
                             for item in plant["equipment"].values() if item["kind"] == "主机"},
        "model_actions": plant["model_actions"],
        "chiller_models": model_report(plant),
        "model_quality": assess_models(plant, paths.root),
        "chiller_startup_config": startup_report(plant),
        "equipment_performance_factors": performance_factors(plant),
        "rated_cw_reference_c": plant["rated_cw_reference_c"],
        "configuration_priority": "机房配置审核表优先；主机性能表用于COP建模",
        "hydraulic_coefficients": plant["hydraulic_coefficients"],
        "pump_50hz_valid_flow_m3h": pump_flow_ranges(references),
        "cooling_load_file": paths.cooling_load_workbook.name,
        "cooling_load": inspect_cooling_load(paths.cooling_load_workbook),
    }


def model_report(plant):
    return {item["id"]: {"source_file": item["file"].name if item["file"] else None, "model_file": item["model_file"],
                          "model_name": item["power_model"].name,
                          "source_sha256": item["power_model"].source_sha256,
                          "predictor_type": item["power_model"].predictor_type,
                          "runtime_bounds": item["model_runtime_bounds"],
                          "training_set": item["model_calibration"].get("training_set"),
                          "reference_conditions": item.get("model_reference_conditions"),
                          "cop_multiplier": item["cop_multiplier"],
                          "single_point_model": item["power_model"].single_point_model,
                          "rated_calibration": item["model_calibration"]}
            for item in plant["equipment"].values() if item["kind"] == "主机"}


def equipment_model_report(plant):
    return {item["id"]: {"kind": item["kind"], "standby": item["备用设备"],
            "grade": item["model_grade"], "source_file": item["file"].name if item["file"] else None,
            "reason": item["model_selection_reason"], "calibration": item.get("model_calibration"),
            **({"model_downgrade": item['model_downgrade']} if item.get('model_downgrade') else {}),
            **({"operating_flow_m3h_50hz": item['operating_flow_m3h_50hz'],
                "source_flow_m3h_50hz": item['source_flow_m3h_50hz']}
               if item['kind'] in {'冷冻水泵', '冷却水泵'} else {})}
            for item in plant["all_equipment"].values()}


def startup_report(plant):
    return {item["id"]: {"是否变频冷水机组": item["是否变频冷水机组"],
                          "启动惩罚系数": startup_multiplier(item)}
            for item in plant["equipment"].values() if item["kind"] == "主机"}


def performance_factors(plant):
    return {item["id"]: {key: item[key] for key in
            ("cop_multiplier", "pump_efficiency_factor", "tower_capacity_factor") if key in item}
            for item in plant["equipment"].values()}


def effective_peak_load(plant, segments):
    """负荷率分母取工程填写峰值与导入负荷最大值的较大者。

    旧规则把设计峰值当固定分母、不使用导入负荷最大值；当实际负荷高于设计值时，
    末端流量会按比例超过设计流量，所需扬程超出水泵能力而出现无可行方案。
    """
    by_row = plant.get("by_row") or {}
    design_peak = float(by_row.get(6) or 0)
    load_max = max((row.get("load_kw", 0.0) for segment in segments for row in segment), default=0.0)
    if load_max > design_peak:
        by_row[6] = load_max
    return design_peak, float(by_row.get(6) or design_peak)


def effective_valley_load(plant, segments):
    """温度曲线低端：取建筑谷值较低者，但不低于有效峰值的10%。"""
    design = plant.get("system", {}).get("全年谷值负荷")
    positive = [row["load_kw"] for segment in segments for row in segment if row.get("load_kw", 0.) > 0]
    observed = min(positive, default=None)
    peak = max(float(plant.get("by_row", {}).get(6) or 0.), max(positive, default=0.))
    candidates = [float(q) for q in (design, observed) if q is not None]
    used = min(peak, max(.1 * peak, min(candidates, default=0.)))
    plant["effective_valley_load_kw"] = used
    return design, used


def optimize(paths, optimizer_method="milp_pso", model_decision=None):
    plant = load_plant(paths)
    quality, decision = resolve_model_decision(plant, paths.root, model_decision)
    if optimizer_method == "milp_pso":
        plant["optimizer_method"] = "milp_pso"
    segments, duration_assumptions = read_intervals(paths.cooling_load_workbook,
                                                    minimum_hours=0.25)
    if not segments:
        raise ValueError("There are no timed load intervals")
    design_peak, peak_used = effective_peak_load(plant, segments)
    design_valley, valley_used = effective_valley_load(plant, segments)
    result = schedule_all(segments, plant)
    result["design_peak_load_kw"] = design_peak
    result["effective_peak_load_kw"] = peak_used
    result["design_valley_load_kw"] = design_valley
    result["effective_valley_load_kw"] = valley_used
    result["duration_assumptions"] = duration_assumptions
    result["excluded_source_rows"] = []
    result["input_intervals"] = sum(map(len, segments))
    result["configuration_workbook"] = paths.configuration_workbook.name
    result["cooling_load_workbook"] = paths.cooling_load_workbook.name
    result["version"] = "V11.14.12"
    result["search_statistics"] = plant.get("search_statistics", {})
    result["model_actions"] = plant["model_actions"]
    if "_bank_solver" in plant:
        result["cooling_pump_cache"] = plant["_bank_solver"].cache_info()._asdict()
    result["chiller_models"] = model_report(plant)
    result["model_quality"] = quality
    result["model_quality_decision"] = decision
    result["chiller_startup_config"] = startup_report(plant)
    result["equipment_performance_factors"] = performance_factors(plant)
    result["rated_cw_reference_c"] = plant["rated_cw_reference_c"]
    result["method"] = ("Independent interval per-chiller selected-model PWL-MILP Top-3 + PSO and same-model reevaluation"
                        if optimizer_method == "milp_pso" else
                        "Independent interval dispatch with a local minimum-on check and sequential start accounting")
    if optimizer_method == "milp_pso":
        result["hybrid_statistics"] = plant.get("hybrid_statistics", {})
    result["grid_points"] = {"chw_branch": 8, "chw_pump": 12, "cw_flow": 11, "cw_hot": 8,
                             "adaptive_cw_hot_step_c": 0.1, "adaptive_cw_inlet_step_c": 0.05,
                             "on_load_kw": "Search upward from minimum feasible instantaneous cooling; duty equals demanded/instantaneous cooling"}
    result["assumptions"] = [
        "Each disconnected load segment begins with all chillers off for start-energy accounting.",
        "At low load, search feasible instantaneous cooling and use a single early pulse within the interval; no cross-interval pulse planning.",
        "A positive interval must independently provide at least the configured minimum-on time; no cycling time is joined across intervals.",
        "Chillers are selected by current-interval running plus startup energy; minimum off time and future start/stop constraints are not optimized across intervals.",
        "Each newly started chiller uses full-load power at this interval's T1/T2 times the startup reference hours and 20% (variable-speed) or 50% (fixed-speed).",
        "When tower heat is below minimum-speed steady capacity, fan power uses a time-average cycling estimate.",
        "Excess pump head is dissipated by valves; tabulated 50 Hz pump shaft power determines hydraulic efficiency, with motor and VFD losses added as applicable.",
        "Fixed-speed pumps and tower fans run at 50 Hz; the latter may use a time-average fan cycling estimate below steady heat rejection.",
        "When the coarse cooling-water grid has no feasible mode, an adaptive finer temperature grid is attempted and flagged.",
        "The row before a gap and the final row use the previous continuous row's duration; the unrecorded gap receives no load or energy.",
        "Each calculation interval must last at least 0.25 h.",
        "Each chiller uses its own source-table predictor: sufficiently dense tables compare EIR RSM with a continuous piecewise quadratic RSM of at most four segments, sparse multi-PLR tables use a fitted peak curve, a single full-load point uses the built-in single-point rule, and other sparse tables use calibrated Carnot. PWL sampling, PSO, startup and final evaluation call the same per-chiller model. Runtime bounds remain hard limits.",
        "Condenser branch flows follow individual cooling plus compressor power, with common inlet/outlet water temperatures.",
        "Heterogeneous parallel pumps have independent controls and balancing valves; two pairwise nine-point flow sweeps approximate bank power minimization.",
        "Nominal cooling, nominal COP and runtime bounds come from the configuration workbook; source chiller performance tables only model runtime COP.",
        "Both water systems use H=h0+S*Q^2, calibrated from configuration design flow and head; Q includes bypass.",
    ]
    output = paths.root / "output"
    output.mkdir(exist_ok=True)
    rows = [row for segment in result["segments"] for row in segment["rows"]]
    if result["status"] == "complete":
        served = sum(row["load_kw"] * row["hours"] for row in rows)
        result["served_cooling_kwh"] = served
        result["scop"] = served / result["total_energy_kwh"] if result["total_energy_kwh"] else None
        result["running_energy_kwh"] = sum(row["running_energy_kwh"] for row in rows)
        result["startup_energy_kwh"] = sum(row["startup_energy_kwh"] for row in rows)
    write_schedule_csv(output / "dispatch_schedule_V11.11_M4.csv", rows, plant)
    write_json(output / "dispatch_result.json", result)
    return result


def compare_results(results):
    """Keep each mode's valid-period totals, and use shared times for savings."""
    valid_rows = {mode: {(row["time"], row["hours"]): row
                         for segment in result["segments"] for row in segment["rows"]
                         if not row.get("warning")}
                  for mode, result in results.items()}
    aligned_keys = set.intersection(*(set(rows) for rows in valid_rows.values()))
    aligned = {mode: [rows[key] for key in sorted(aligned_keys)] for mode, rows in valid_rows.items()}
    baseline_energy = sum(row["interval_energy_kwh"] for row in aligned.get("M0", []))
    comparison = []
    for mode, result in results.items():
        matched_energy = sum(row["interval_energy_kwh"] for row in aligned[mode]) if aligned_keys else None
        split = result.get("energy_by_equipment_kind", {})
        flow = result.get("chw_flow_control", {})
        supply = result.get("strategy_controls", {}).get(mode, {})
        comparison.append({"mode": mode, "mode_name": MODES[mode], "status": result["status"],
                           "chw_flow_control_mode": flow.get("mode"),
                           "chw_delta_setpoint_c": flow.get("delta_c"),
                           "chw_delta_min_c": result.get("chw_delta_bounds_c", [None, None])[0] if mode == "M4" else None,
                           "chw_delta_max_c": result.get("chw_delta_bounds_c", [None, None])[1] if mode == "M4" else None,
                           "chw_supply_control_mode": (supply.get("chw_supply_rule", "负荷-温度规则")
                                                       if mode != "M4" else "自动寻优" if result.get("optimizer_method") in {"milp_pso", "lionOPT"} else "负荷-温度规则"),
                           "chw_supply_fixed_c": supply.get("chw_supply_fixed_c") if supply.get("chw_supply_rule") == "固定出水温度" else None,
                           "optimizer_method": result.get("optimizer_method") if mode == "M4" else None,
                           "valid_intervals": result.get("valid_intervals", 0),
                           "excluded_intervals": result.get("excluded_intervals", 0),
                           "served_cooling_kwh": result.get("served_cooling_kwh"),
                           "chiller_energy_kwh": split.get("chiller"), "chw_pump_energy_kwh": split.get("chw_pump"),
                           "cw_pump_energy_kwh": split.get("cw_pump"), "tower_fan_energy_kwh": split.get("tower_fan"),
                           "startup_energy_kwh": result.get("startup_energy_kwh"),
                           "total_energy_kwh": result["total_energy_kwh"], "scop": result.get("scop"),
                           "aligned_intervals": len(aligned_keys),
                           "aligned_energy_kwh": matched_energy,
                           "aligned_m0_energy_kwh": baseline_energy if "M0" in aligned and aligned_keys else None,
                           "saving_vs_m0_pct": 100 * (baseline_energy - matched_energy) / baseline_energy
                           if baseline_energy and matched_energy is not None else None,
                           "warning_count": len(result["warnings"]),
                           "capacity_alert_count": len(result.get("alerts", [])),
                           "calculation_time_s": result.get("calculation_time_s"),
                           "input_issues": "；".join(result.get("input_issues", [])),
                           "first_warning": result["warnings"][0]["message"] if result["warnings"] else ""})
    return comparison, aligned_keys


def run_modes(paths, modes, optimizer_method="milp_pso", model_decision=None, result_log=False):
    """Each strategy starts from its own identical state; align valid periods for comparison."""
    optimizer_method = normalize_optimizer(optimizer_method)
    modes = tuple(modes)
    unknown = set(modes) - set(MODES)
    if unknown:
        raise ValueError(f"未知运行模式：{', '.join(sorted(unknown))}")
    if len(modes) > 1 and "M0" not in modes:
        modes = ("M0", *modes)
    plant = load_plant(paths)
    quality, decision = resolve_model_decision(plant, paths.root, model_decision)
    segments, assumptions = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)
    if not segments:
        raise ValueError("There are no timed load intervals")
    design_peak, peak_used = effective_peak_load(plant, segments)
    design_valley, valley_used = effective_valley_load(plant, segments)
    results = {}
    reused = []
    base_fingerprint = _base_fingerprint(paths, plant, decision, segments)
    for mode in modes:
        mode_optimizer = ("milp_pso" if optimizer_method == "lionOPT" and mode != "M4" else optimizer_method)
        fingerprint = _mode_fingerprint(base_fingerprint, plant, mode, mode_optimizer)
        cached = _cached_result(paths, mode, fingerprint)
        if cached is not None:
            try:
                relabeled = _refresh_cached_dates(cached, segments, paths)
            except (KeyError, TypeError, ValueError):
                cached = None
            else:
                if relabeled:
                    _publish_result(paths, plant, mode, cached, fingerprint,
                                    cached.get('calculation_time_s') or 0.)
        if cached is not None:
            print(f"[缓存] 复用 {mode} 计算结果（输入指纹一致）", flush=True)
            results[mode] = cached
            reused.append(mode)
            if result_log:
                energy_result_log(paths.root, mode, 0.0, cached)
            continue
        calculation_start = perf_counter()
        result = schedule_strategy(segments, plant, mode, mode_optimizer)
        elapsed_s = perf_counter() - calculation_start
        effective = mode_plant(plant, mode)
        result.update(version="V11.14.12",
                      input_intervals=sum(map(len, segments)), duration_assumptions=assumptions,
                      configuration_workbook=paths.configuration_workbook.name,
                      cooling_load_workbook=paths.cooling_load_workbook.name,
                      chiller_models=model_report(plant), equipment_models=equipment_model_report(effective),
                      configuration_notes=plant["configuration_notes"], model_quality=quality, model_quality_decision=decision,
                      chiller_startup_config=startup_report(plant), equipment_performance_factors=performance_factors(plant),
                      strategy_controls=effective["strategy_controls"], m2_reserve_fraction=M2_RESERVE,
                      chw_flow_control=effective["strategy_flow_controls"][mode],
                      chw_delta_bounds_c=[plant["by_row"][14], plant["by_row"][15]],
                      configuration_priority=("M0内置控制设定优先；设备安全边界保留" if mode == 'M0' else
                                              "机房配置审核表全局优先；主机性能表仅用于运行COP建模"),
                      hydraulic_coefficients=plant["hydraulic_coefficients"],
                      initial_state="all_off_ready_to_start",
                      initial_state_assumption="模拟初态：所有设备初始停机；冷水机组停机后可立即启动",
                      design_peak_load_kw=design_peak,
                      effective_peak_load_kw=peak_used,
                      design_valley_load_kw=design_valley,
                      effective_valley_load_kw=valley_used,
                      optimizer_method=mode_optimizer)
        if mode == "M0":
            result["configuration_notes"] = [*result["configuration_notes"],
                                             "M0强制冷冻水泵、冷却水泵和冷却塔定频50Hz"]
        _publish_result(paths, plant, mode, result, fingerprint, elapsed_s)
        results[mode] = result
        if result_log:
            energy_result_log(paths.root, mode, elapsed_s, result)
    comparison, aligned_keys = compare_results(results)
    labels = {"mode": "模式", "mode_name": "模式名称", "status": "状态", "served_cooling_kwh": "供冷量千瓦时",
              "chw_flow_control_mode": "冷冻水末端流量控制方式", "chw_delta_setpoint_c": "冷冻水设定温差摄氏度",
              "chw_delta_min_c": "冷冻水系统温差下限摄氏度", "chw_delta_max_c": "冷冻水系统温差上限摄氏度",
              "chw_supply_control_mode": "冷冻水出水温度控制方式", "chw_supply_fixed_c": "固定出水温度摄氏度",
              "optimizer_method": "M4寻优方法",
              "valid_intervals": "可运行时段数", "excluded_intervals": "不可运行时段数",
              "chiller_energy_kwh": "主机运行电耗千瓦时", "chw_pump_energy_kwh": "冷冻泵电耗千瓦时",
              "cw_pump_energy_kwh": "冷却泵电耗千瓦时", "tower_fan_energy_kwh": "塔风机电耗千瓦时",
              "startup_energy_kwh": "启动电耗千瓦时", "total_energy_kwh": "总电耗千瓦时", "scop": "机房SCOP",
              "aligned_intervals": "对齐可比时段数", "aligned_energy_kwh": "对齐时段本模式电耗千瓦时",
              "aligned_m0_energy_kwh": "对齐时段M0电耗千瓦时",
              "saving_vs_m0_pct": "相对M0节能率百分数", "warning_count": "告警数量", "input_issues": "输入缺项",
              "capacity_alert_count": "主机制冷量不足告警数量",
              "calculation_time_s": "计算耗时秒", "first_warning": "首项告警"}
    output = paths.root / "output"
    comparison_name = f"mode_comparison_V11.11_{'-'.join(modes)}.csv"
    with (output / comparison_name).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(labels))
        writer.writerow({key: f"{labels[key]}/{key}" for key in labels})
        for record in comparison:
            writer.writerow({key: "null" if value is None else format_number(value)
                             if type(value) in (int, float) and key not in
                             ("warning_count", "capacity_alert_count", "valid_intervals", "excluded_intervals", "aligned_intervals") else value
                             for key, value in record.items()})
    report = {"version": "V11.14.12", "comparison_baseline": "M0", "comparison": comparison,
              "aligned_times": [{"time": time, "hours": hours} for time, hours in sorted(aligned_keys)],
              "reused_modes": reused,
              "status": "complete" if all(r["status"] == "complete" for r in results.values()) else
                        "incomplete" if any(r["status"] == "input_required" for r in results.values()) else
                        "partial" if any(r.get("valid_intervals", 0) for r in results.values()) else "incomplete"}
    write_json(output / "mode_comparison.json", report)
    return report


def main(argv=None):
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print("计算已由用户中止。", file=sys.stderr)
        return 130
    except OSError as exc:
        print(f"运行日志无法写入: {exc}", file=sys.stderr)
        return 2


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true", help="Audit categorized input files only")
    parser.add_argument("--optimizer", type=normalize_optimizer,
                        choices=("grid", "milp-pso", "lionOPT"), default="milp-pso",
                        help="M4 optimizer.")
    parser.add_argument("--mode", type=str.upper, choices=tuple(MODES),
                        help="M0人工开机、M1变频自动、M2基础群控、M3组合优化、M4全局寻优；省略时运行全部模式")
    args = parser.parse_args(argv)
    if args.optimizer == "lionOPT" and args.mode != "M4" and not args.preflight:
        parser.error("--optimizer lionOPT requires --mode M4")
    try:
        paths = InputPaths.from_project()
        if args.preflight:
            report = preflight(paths)
            write_json(paths.root / "output" / "input_audit.json", report)
            print(report_json(report, indent=2))
            return 0
        method = args.optimizer.replace("-", "_")
        report = run_modes(paths, [args.mode] if args.mode else list(MODES), method,
                           model_decision=prompt_model_decision, result_log=True)
        if report["status"] not in ("complete", "partial"):
            return 3
        return 0
    except (ValueError, OSError, KeyError, TypeError, ZeroDivisionError) as exc:
        print(f"Dispatch failed: {exc}", file=sys.stderr)
        return 2


def prompt_model_decision(quality):
    print("C级模型需复核，默认停止调度：", file=sys.stderr)
    for identifier, item in quality["chillers"].items():
        for reason in item["reasons"]:
            print(f"  {identifier} ({item['source_file']}): {reason}", file=sys.stderr)
    if not quality.get('downgrade_available'):
        return None
    print("是否降为B级模型？", file=sys.stderr)
    print("1. 否；停止调度（默认）", file=sys.stderr)
    print("2. 是；按B级方法重新建模并完成额定校准后继续", file=sys.stderr)
    print("请输入 1 或 2：", file=sys.stderr)
    try:
        return 'downgrade_to_b' if input().strip() == '2' else None
    except (EOFError, KeyboardInterrupt):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
