"""C-grade accuracy checks; other models report accuracy as diagnostics."""

import json
from math import isfinite
from engine.models.calibrated_validation import METHOD as CALIBRATED_VALIDATION_METHOD


LIMITS = {"scope": "C_only", "purpose": "segmentation",
          "cop_mape_or_p95_percent": 5.0}

C_SEGMENTATION_STANDARD = "C-only-overall-MAPE-or-P95-5-v1"


def meets_c_segmentation_standard(statistics):
    return any(isfinite(float(statistics.get(key, float('nan')))) and
               float(statistics[key]) <= 5+1e-9
               for key in ('cop_mape_percent', 'cop_p95_percent'))


def all_c_methods_failed(data, identifier):
    attempts = {a['method']: a for a in data.get('model_selection', {}).get('attempts', [])}
    for method in ('eir_poly2', 'eir_poly4', 'piecewise_quadratic_rsm', 'c_anchored_interpolation'):
        attempt = attempts.get(method)
        if attempt is None:
            return False
        checks = [c for c in attempt.get('checks', []) if c.get('id') in (None, identifier)]
        if checks:
            if not all(c.get('passed') is False for c in checks):
                return False
        elif attempt.get('passed') is not False or not attempt.get('reason'):
            return False
    return True


def assess_models(plant, root):
    report = {}
    for chiller in plant["equipment"].values():
        if chiller["kind"] != "主机" or chiller["备用设备"] == "是":
            continue
        if chiller.get("model_grade") == "A":
            calibration = chiller["model_calibration"]
            if abs(calibration["target_cop"] - calibration["predicted_cop"]) > 1e-8:
                raise ValueError(f"A级额定点校准失败: {chiller['id']}")
            report[chiller["id"]] = {
                "source_file": chiller["file"].name if chiller["file"] else None,
                "predictor_type": chiller["power_model"].predictor_type,
                "status": "rated_point_calibrated", "reasons": [], "validation": {},
                "threshold_applicable": False,
                "calibration": calibration,
                "accuracy_note": "仅验证额定点；非额定工况无独立误差验证，不声称达到5%"}
            continue
        data = json.loads((root / chiller["model_file"]).read_text(encoding="utf-8"))
        splits = {key: data.get(key) for key in ("validation", "test") if data.get(key) is not None}
        grade = chiller.get('model_grade')
        if grade is None:
            grade = 'C' if chiller['power_model'].predictor_type in {
                'piecewise_quadratic_rsm', 'eir_poly2+calibrated_carnot',
                'eir_poly4+calibrated_carnot', 'c_anchored_interpolation'} else 'B'
        if grade != 'C':
            calibration = chiller.get('model_calibration', {})
            report[chiller['id']] = {
                'source_file': chiller['file'].name if chiller['file'] else None,
                'predictor_type': chiller['power_model'].predictor_type,
                'status': 'diagnostic_only', 'threshold_applicable': False,
                'reasons': [], 'validation': splits, 'rated_calibration': calibration,
                'post_calibration_fit': calibration.get('source_fit_after_calibration'),
                'model_downgrade': chiller.get('model_downgrade'),
                'accuracy_notes': ['该建模方法不适用C级5%分段阈值'] +
                    ([] if splits else ['无独立验证；误差统计保留为诊断，不拦截运行'])}
            continue
        failed_sequence = all_c_methods_failed(data, chiller['id'])
        reasons = ['四种C级候选方法均未满足误差门槛'] if failed_sequence else []
        raw_splits = splits
        calibration = chiller.get('model_calibration', {})
        independent = calibration.get('independent_validation')
        if independent is not None:
            if (independent.get('status') == 'evaluated' and
                    independent.get('method') == CALIBRATED_VALIDATION_METHOD and
                    independent.get('source_sha256') == data.get('source_sha256') and
                    independent.get('predictor_type') == chiller['power_model'].predictor_type and
                    independent.get('selection_policy') == getattr(chiller['power_model'], 'selection_policy', None) and
                    independent.get('training_set_signature') ==
                    data.get('training_set', {}).get('signature') and
                    independent.get('reference_conditions') == calibration.get('reference_conditions') and
                    independent.get('target_cop') == calibration.get('target_cop') and
                    independent.get('train_samples', 0) > 0 and
                    independent.get('validation_samples', 0) > 0):
                splits = {'validation_after_calibration': independent}
            else:
                splits = {}
                reasons.append('校准后独立验证未完成或与当前模型/额定配置不匹配：' +
                               independent.get('reason', '请重新验证'))
        elif splits and abs(calibration.get('calibration_factor', 1.)-1.) > 1e-10:
            reasons.append('原独立验证指标对应校准前模型；额定点调整后须重新验证，不能沿用原pass')
        if not splits and independent is None:
            reasons.append("没有独立留组验证；无法确认模型误差是否达标")
        fit = calibration.get('source_fit_after_calibration')
        if fit:
            mape, p95 = fit['cop_mape_percent'], fit['cop_p95_percent']
            if min(mape, p95) > 5+1e-9:
                reasons.append(f'校准后回代COP MAPE={mape:.2f}%、P95={p95:.2f}% 均超过5.00%')
        for split_name, split in splits.items():
            if not all(key in split for key in ("cop_mape_percent", "cop_p95_percent")):
                reasons.append(f"{split_name} 缺少验收指标；请重新建模")
                continue
            mape, p95 = float(split["cop_mape_percent"]), float(split["cop_p95_percent"])
            if not (isfinite(mape) and mape <= 5 + 1e-9 or
                    isfinite(p95) and p95 <= 5 + 1e-9):
                reasons.append(f"{split_name} COP MAPE={mape:.2f}%、P95={p95:.2f}% 均超过 5.00%")
        report[chiller["id"]] = {
            "source_file": chiller["file"].name if chiller["file"] else None,
            "predictor_type": chiller["power_model"].predictor_type,
            "status": "pass" if not reasons else "review_required",
            "threshold_applicable": True,
            "downgrade_available": failed_sequence,
            "reasons": reasons, "validation": splits,
            "pre_calibration_validation": raw_splits,
            "rated_calibration": calibration,
            "post_calibration_fit": fit,
        }
    pending = [item for item in report.values() if item['status'] == 'review_required']
    can_downgrade = bool(pending) and all(item.get('downgrade_available') for item in pending)
    return {"limits": LIMITS, "chillers": report, "review_required": bool(pending),
            "downgrade_available": can_downgrade,
            "decision_prompt": "C级模型需复核，是否降为B级模型？" if can_downgrade else None}


def require_decision(quality, decision=None):
    """Stop by default; only explicit B-grade confirmation permits rebuilding."""
    if not quality["review_required"]:
        return ('passed' if any(d.get('threshold_applicable', True)
                               for d in quality['chillers'].values())
                else 'not_applicable_to_non_c')
    if quality.get('downgrade_available'):
        if decision == 'downgrade_to_b':
            return 'downgrade_to_b'
        raise ModelQualityRejected('C级模型需复核，已停止调度；是否降为B级模型？默认否。', quality)
    raise ModelQualityRejected('C级模型需复核，已停止调度；尚未确认四种方法均未达标，请检查数据与验证记录。', quality)


def resolve_model_decision(plant, root, decision=None):
    quality = assess_models(plant, root)
    if quality['review_required'] and callable(decision):
        decision = decision(quality)
    action = require_decision(quality, decision)
    if action != 'downgrade_to_b':
        return quality, action
    from engine.models.anchored_curve import build_anchored_curve
    from engine.models.model_interface import ChillerPredictor
    from engine.models.rated_models import calibrate_chiller
    prepared = []
    for identifier, review in quality['chillers'].items():
        if review['status'] != 'review_required':
            continue
        item = plant['equipment'][identifier]
        candidate = dict(item)
        c_data = json.loads((root/item['model_file']).read_text(encoding='utf-8'))
        path = root/'models'/f"{item['file'].stem}_{c_data['source_sha256'][:16]}_B_predictor.json"
        try:
            build_anchored_curve(item['file'], path)
            candidate.update(power_model=ChillerPredictor.load(path, item['file']),
                             model_grade='B', model_file=str(path.relative_to(root)))
            calibrate_chiller(candidate)
        except (ValueError, OverflowError) as exc:
            raise ModelQualityRejected(f'{identifier}: B级重建或额定校准失败，停止调度：{exc}', quality) from exc
        candidate['model_downgrade'] = {
            'from_grade': 'C', 'to_grade': 'B', 'confirmed_by_user': True,
            'c_model_file': item['model_file'], 'c_attempts': c_data['model_selection']['attempts'],
            'c_review_reasons': review['reasons']}
        candidate['model_selection_reason'] = '用户确认C级降为B级；按原始点锚定、局部插值与标记外推重新建模'
        prepared.append((item, candidate))
    for item, candidate in prepared:
        item.update(candidate)
    updated = assess_models(plant, root)
    require_decision(updated)
    return updated, 'downgraded_to_b_by_user'


class ModelQualityRejected(ValueError):
    def __init__(self, message, quality=None):
        super().__init__(message)
        self.quality = quality
