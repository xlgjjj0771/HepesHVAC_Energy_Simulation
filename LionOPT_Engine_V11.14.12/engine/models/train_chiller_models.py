"""Build/reuse one chiller model per performance table referenced by configuration."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
from engine.io.config import InputPaths, equipment_references
from engine.models.model_interface import ChillerEIRModel, ChillerPredictor
from engine.models.train_chiller_model import (add_estimator_branch, build_predictor,
                                         read_samples, selected_predictor_type, C_MODEL_SEQUENCE)
from engine.io.report_format import report_json


def build_models(paths, training_limits=None):
    from engine.models.training_window import configured_limits, select_training_samples
    training_limits = configured_limits(paths) if training_limits is None else training_limits
    from engine.models.chiller_coefficients import chiller_class, coefficients
    source_classes, source_calibrations = {}, {}
    for identifier, item in equipment_references(paths).items():
        if item['kind'] != '主机' or item['file'] is None:
            continue
        chiller_type = chiller_class({**item, 'id': identifier})
        source = item['file']
        if source in source_classes and source_classes[source] != chiller_type:
            raise ValueError(f'{source.name}: 同一性能表关联了不同机型，请核对冷水机组类型')
        source_classes[source] = chiller_type
        source_calibrations.setdefault(source, []).append({
            'id': identifier,
            'reference': {'t1_c': item.get('用户模型工况冷冻水出水温度'),
                          't2_c': item.get('用户模型工况冷却水出水温度')},
            'target_cop': item.get('额定COP'), 'rated_capacity_kw': item.get('额定制冷量')})
    sources = sorted(source_classes)
    old = json.loads(paths.model_registry.read_text(encoding="utf-8")) if paths.model_registry.is_file() else {}
    entries, actions = {}, []
    for source in sources:
        LOGGER.info("模型检查开始 | 性能表=%s", source.resolve())
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        try:
            x, _, points, _, _ = read_samples(source)
        except ValueError as exc:
            if not any(message in str(exc) for message in (
                    "empty", "no valid operating points", "Unexpected chiller source columns")):
                raise
            actions.append({"source": source.name, "action": "rated_fallback",
                            "predictor_type": "single_point_peak", "sample_count": 0, "reason": str(exc)})
            continue
        selected_type = selected_predictor_type(x, points)
        if selected_type == 'rated_fallback':
            actions.append({"source": source.name, "action": "rated_fallback",
                            "predictor_type": "single_point_peak", "sample_count": len(x),
                            "reason": "同一冷冻水出水温度下不同PLR少于6个，按配置额定点建立A级"})
            continue
        if len(x) == 1 and abs(float(x[0, 2]) - 1.) > 1e-8:
            actions.append({"source": source.name, "action": "rated_fallback",
                            "predictor_type": "single_point_peak", "sample_count": 1})
            continue
        training_set = None
        if selected_type == 'eir_poly4+calibrated_carnot':
            samples = read_samples(source, require_cw_inlet=True)
            _, training_set = select_training_samples(samples, training_limits)
        output = paths.root / "models" / f"{source.stem}_{digest[:16]}_predictor.json"
        candidates = [paths.model_for(source)] if source.name in old.get("models", {}) else [paths.chiller_model, output]
        reused = migrated = False
        for candidate in candidates:
            try:
                predictor = ChillerPredictor.load(candidate, source)
                if predictor.predictor_type != selected_type and not (
                        selected_type == "eir_poly4+calibrated_carnot" and
                        predictor.predictor_type in {"eir_poly2+calibrated_carnot",
                            "piecewise_quadratic_rsm", "c_anchored_interpolation"}):
                    continue
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if selected_type == 'single_point_peak':
                    from engine.models.chiller_coefficients import peak_migrations
                    if (data.get('chiller_class') != source_classes[source] or
                            data.get('single_point_model', {}).get('peak_plr_migration') !=
                            peak_migrations().get(source_classes[source])):
                        continue
                if selected_type == 'multi_point_peak':
                    from engine.models.chiller_coefficients import coefficients
                    if data.get('chiller_class') != source_classes[source] or (
                            data.get('fixed_lift_sensitivity') and
                            data.get('parameters', {}).get('lift_sensitivity_per_c') !=
                            coefficients()[source_classes[source]][2]):
                        continue
                if selected_type == 'eir_poly4+calibrated_carnot':
                    from engine.models.model_quality import C_SEGMENTATION_STANDARD
                    if data.get('training_set') != training_set:
                        continue
                    if data.get('model_selection', {}).get('segmentation_standard') != C_SEGMENTATION_STANDARD:
                        continue
                    selection = data.get('model_selection', {})
                    if (selection.get('selection_policy') != C_MODEL_SEQUENCE or
                            selection.get('calibrations') != source_calibrations[source]):
                        continue
                if selected_type == "eir_poly4+calibrated_carnot" and "model_selection" not in data:
                    continue
                validation = data.get("validation")
                if validation is not None and not all(key in validation for key in
                        ("cop_mape_percent", "cop_p95_percent", "power_mape_percent",
                         "power_p95_percent")):
                    continue
            except (ValueError, OSError, KeyError, TypeError):
                if selected_type == 'eir_poly4+calibrated_carnot':
                    continue  # Dense legacy artifacts must execute the current sequence.
                try:
                    ChillerEIRModel.load(candidate, source)
                    add_estimator_branch(source, candidate)
                    predictor = ChillerPredictor.load(candidate, source)
                    if predictor.predictor_type != selected_type:
                        continue
                except (ValueError, OSError, KeyError, TypeError):
                    continue
                output, reused, migrated = candidate, True, True
                break
            output, reused = candidate, True
            break
        if not reused:
            LOGGER.info("模型训练开始 | 性能表=%s | 输出=%s", source.resolve(), output.resolve())
            build_predictor(source, output, source_classes[source], source_calibrations[source],
                            training_limits=training_limits)
        predictor = ChillerPredictor.load(output, source)
        entries[source.name] = {"model_file": str(output.relative_to(paths.root)),
                                "source_sha256": digest, "model_name": predictor.name,
                                "predictor_type": predictor.predictor_type}
        actions.append({"source": source.name, "action": "migrated" if migrated else
                        "reused" if reused else "trained",
                        "predictor_type": predictor.predictor_type,
                        "sample_count": training_set["sample_count"] if training_set else len(x),
                        "training_set": training_set})
        LOGGER.info("模型处理完成 | %s | 输出=%s", report_json(actions[-1]), output.resolve())
    registry = {"schema_version": 1, "models": entries}
    paths.model_registry.parent.mkdir(parents=True, exist_ok=True)
    temporary = paths.model_registry.with_suffix(".tmp")
    temporary.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(paths.model_registry)
    LOGGER.info("模型索引写入完成 | %s", paths.model_registry.resolve())
    return actions


from engine.io.runtime_logging import LOGGER, operation_log


if __name__ == "__main__":
    with operation_log(ROOT):
        try:
            actions = build_models(InputPaths.from_project())
            LOGGER.info("模型重建结果 | %s", report_json(actions))
            print(report_json(actions, indent=2))
        except (ValueError, OSError, KeyError, TypeError) as exc:
            LOGGER.exception("模型重建失败 | %s", exc)
            raise SystemExit(f"Model build failed: {exc}")
