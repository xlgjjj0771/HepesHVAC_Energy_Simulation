"""引擎适配层：定位引擎包、调用审核与计算。"""

import sys
from pathlib import Path

from app.domain.schema import DEFAULT_OPTIMIZER
from app.runtime import base_dir

ENGINE_ROOT = base_dir() / "LionOPT_Engine_V11.14.12"

# The frozen app uses PyInstaller's engine archive, not editable on-disk modules.
if not getattr(sys, "frozen", False) and str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from engine.io.config import InputPaths  # noqa: E402
from engine.runner import MODES, preflight, run_modes  # noqa: E402


def audit(project_root):
    """审核工程输入，返回引擎的 input_audit 结构。"""
    return preflight(InputPaths.from_project(Path(project_root).resolve()))


def calculate(project_root, modes=("M0", "M1", "M2", "M3", "M4"), *,
              optimizer=DEFAULT_OPTIMIZER, model_decision=None):
    """运行选定模式，结果写入工程目录 output/。"""
    selected = tuple(modes)
    if not selected or any(mode not in MODES for mode in selected):
        raise ValueError("modes must be a non-empty selection from " + ", ".join(MODES))
    return run_modes(InputPaths.from_project(Path(project_root).resolve()), selected,
                     optimizer_method=optimizer, model_decision=model_decision)


def requires_model_decision(inspection):
    """C级模型需复核时停止调度；仅在四项均失败后可显式确认降B。"""
    return bool((inspection.get("model_quality") or {}).get("review_required"))


def summarize(inspection):
    """把审核结果压缩成界面可直接展示的摘要。"""
    quality = inspection.get("model_quality") or {}
    grades = {}
    for device_id, item in (inspection.get("equipment_models") or {}).items():
        grade = item.get("grade")
        if grade:
            grades.setdefault(grade, []).append(device_id)
    return {
        "equipment_counts": dict(inspection.get("equipment_counts") or {}),
        "connections": dict(inspection.get("equipment_connections") or {}),
        "grades": grades,
        "review_required": bool(quality.get("review_required")),
        "load_rows": (inspection.get("cooling_load") or {}).get("rows"),
        "load_discontinuities": (inspection.get("cooling_load") or {}).get("discontinuities"),
        "issues": inspection.get("strategy_input_issues") or [],
    }
