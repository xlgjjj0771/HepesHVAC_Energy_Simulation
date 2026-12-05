"""设备性能表校验与 A/B/C 分级预判。

解析与分级直接复用引擎（`LionOPT_Engine_V11.14.12`）的读取器与
分级门，避免在 GUI 侧重写表头别名与覆盖率规则，保证预判等级与引擎
`equipment_models.grade` 口径一致：

- 机组：`read_samples` + `selected_predictor_type`（响应面 C／锚定曲线 B／其余 A）；
- 水泵：`read_pump_data` + `pump_grade_for_points`（≥6 点且效率峰两侧足够 C／3–5 点 B）；
- 冷却塔：`read_tower_points` + `tower_grade`（3×3×5 且 ≥45 点 C／≥2 水量档、≥2 风量档、每组 ≥5 湿球且 ≥20 点 B；B 不要求风量档相同）。

无法被引擎解析的性能表（缺列、单位错误、数值越界、重复工况点）直接拒绝，
不落位到工程输入目录。
"""

import csv
from pathlib import Path

from openpyxl import load_workbook

from app.domain import schema
from app.services import engine_adapter  # noqa: F401  引入后引擎包位于 sys.path

from engine.models.pump_lookup import pump_grade_for_points, read_pump_data
from engine.models.tower_models import read_tower_points, tower_grade
from engine.models.train_chiller_model import read_samples, selected_predictor_type

KIND_LABELS = {"chiller": "冷水机组", "chw_pump": "冷冻水泵",
               "cw_pump": "冷却水泵", "tower": "冷却塔"}

CHILLER_GRADES = {"eir_poly2+calibrated_carnot": "C",
                  "eir_poly4+calibrated_carnot": "C", "anchored_local": "B"}


class PerformanceError(ValueError):
    """性能表不满足引擎输入要求。"""


def validate(path, kind):
    """校验性能表并预判等级，返回 {kind,file,grade,points,model_name,coverage,note}。

    不满足引擎要求时抛出 `PerformanceError`；等级为 A 表示该表不足以建立
    B/C 级模型，引擎将按审核表额定点建模。
    """
    path = Path(path)
    if not path.is_file():
        raise PerformanceError(f"性能表文件不存在：{path}")
    if kind == "chiller":
        return _chiller(path)
    if kind in ("chw_pump", "cw_pump"):
        return _pump(path, kind)
    if kind == "tower":
        return _tower(path)
    raise PerformanceError(f"{KIND_LABELS.get(kind, kind)}无需设备性能表")


def _chiller(path):
    try:
        x, _eir, _points, _rated, model_name = read_samples(path)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise PerformanceError(f"机组性能表无法解析：{exc}") from exc
    grade = CHILLER_GRADES.get(selected_predictor_type(x, _points), "A")
    coverage = {"冷冻水出水温度档位": len(set(x[:, 0].tolist())),
                "负荷率档位": len(set(x[:, 2].tolist()))}
    return _result("chiller", path, grade, len(x), model_name or None, coverage)


def _pump(path, kind):
    try:
        points, _metadata = read_pump_data(path)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise PerformanceError(f"{KIND_LABELS[kind]}性能表无法解析：{exc}") from exc
    if not points:
        raise PerformanceError(
            f"{KIND_LABELS[kind]}性能表缺少 水量／水泵扬程／效率 列，或没有有效工况点")
    coverage = {"水量档位": len({round(point[0], 6) for point in points})}
    return _result(kind, path, pump_grade_for_points(points), len(points),
                   _model_name(path), coverage)


def _tower(path):
    try:
        points = read_tower_points(path)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise PerformanceError(f"冷却塔性能表无法解析：{exc}") from exc
    if not points:
        raise PerformanceError(
            "冷却塔性能表缺少 进风湿球温度／进塔水温／出塔水温／冷却水量／风机风量 表头，"
            "或没有有效工况点")
    coverage = {"湿球档位": len({round(point[0], 6) for point in points}),
                "布水量档位": len({round(point[3], 6) for point in points}),
                "风量档位": len({round(point[4], 6) for point in points})}
    return _result("tower", path, tower_grade(points), len(points),
                   _model_name(path), coverage)


def _rows(path):
    """读取性能表全部行：xlsx 取活动工作表，csv 兼容 UTF-8 与 GB18030。"""
    if path.suffix.lower() == ".csv":
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = path.read_text(encoding="gb18030")
        return list(csv.reader(text.splitlines()))
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        return [list(row) for row in book.active.values]
    finally:
        book.close()


def _model_name(path):
    """取型号列的首个非空值；无该列或无值时返回 None（调用方回落文件名）。

    引擎的水泵与冷却塔读取器只返回工况点，不返回型号，这里按与机组相同的
    表头口径单独读取，供工程内性能表识别型号。表头兼容「型号名称」（机组模板）与
    「型号」（水泵／冷却塔模板）两种写法。
    """
    try:
        rows = _rows(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    header, column = None, None
    for index, row in enumerate(rows):
        labels = [str(cell or "").strip() for cell in row]
        column = next((i for i, label in enumerate(labels) if label.startswith("型号")), None)
        if column is not None:
            header = index
            break
    if header is None:
        return None
    for row in rows[header + 1:]:
        if column < len(row):
            value = str(row[column] or "").strip()
            if value:
                return value
    return None


def _result(kind, path, grade, points, model_name, coverage):
    note = "" if grade != "A" else "有效工况点或覆盖率不足，引擎按审核表额定点建立 A 级模型"
    return {"kind": kind, "file": path.name, "grade": grade, "points": points,
            "model_name": model_name, "coverage": coverage, "note": note}


RATED_PLR = 100.0
RATED_CHILLER_OUTLET_C = 7.0
RATED_CHILLER_INLET_C = 30.0


def rated_point(path, outlet_c=RATED_CHILLER_OUTLET_C, inlet_c=RATED_CHILLER_INLET_C):
    """取机组性能表中最接近 (冷冻水出水 7℃, 冷却水进水 30℃, PLR=100%) 的工况点。

    返回 `{"capacity_kw", "cop", "outlet_c", "inlet_c", "plr"}`；表中没有
    PLR=100% 的行或缺少制冷量／COP 列时返回 None。温度按欧氏距离取最近，
    距离相同时取表中靠前的一行。
    """
    path = Path(path)
    try:
        rows = _rows(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    labels_needed = ("冷冻水出水温度", "冷却水进水温度", "部分负荷率", "制冷量", "COP")
    header, columns = None, None
    for index, row in enumerate(rows):
        labels = [str(cell or "").strip() for cell in row]
        found = {}
        for label in labels_needed:
            position = next((i for i, text in enumerate(labels) if text.startswith(label)), None)
            if position is not None:
                found[label] = position
        if len(found) == len(labels_needed):
            header, columns = index, found
            break
    if header is None:
        return None
    best = None
    for row in rows[header + 1:]:
        if max(columns.values()) >= len(row):
            continue
        try:
            outlet = float(row[columns["冷冻水出水温度"]])
            inlet = float(row[columns["冷却水进水温度"]])
            plr = float(row[columns["部分负荷率"]])
            capacity = float(row[columns["制冷量"]])
            cop = float(row[columns["COP"]])
        except (TypeError, ValueError):
            continue
        if abs(plr - RATED_PLR) > 1e-6 or capacity <= 0 or cop <= 0:
            continue
        distance = (outlet - float(outlet_c)) ** 2 + (inlet - float(inlet_c)) ** 2
        if best is None or distance < best[0]:
            best = (distance, {"capacity_kw": capacity, "cop": cop,
                               "outlet_c": outlet, "inlet_c": inlet, "plr": plr})
    return best[1] if best else None


RATED_TOWER_WET_C = 28.0
RATED_TOWER_HOT_C = 37.0
RATED_TOWER_COLD_C = 32.0


def rated_pump_point(path):
    """取水量比例 100%（1.0）的工况点；无比例列或无有效行时返回 None。"""
    path = Path(path)
    try:
        rows = _rows(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    header, columns = None, None
    for index, row in enumerate(rows):
        labels = [str(cell or "").strip() for cell in row]
        ratio = next((i for i, text in enumerate(labels)
                      if text.startswith(("水量比例", "流量比例"))), None)
        flow = next((i for i, text in enumerate(labels)
                     if text.startswith(("水量", "流量"))
                     and not text.startswith(("水量比例", "流量比例"))), None)
        head = next((i for i, text in enumerate(labels)
                     if text.startswith(("水泵扬程", "扬程"))), None)
        if flow is not None and head is not None and ratio is not None:
            header, columns = index, {"flow": flow, "head": head, "ratio": ratio}
            break
    if header is None:
        return None
    best = None
    for row in rows[header + 1:]:
        if max(columns.values()) >= len(row):
            continue
        try:
            flow = float(row[columns["flow"]])
            head = float(row[columns["head"]])
            ratio = float(row[columns["ratio"]])
        except (TypeError, ValueError):
            continue
        if flow <= 0 or head <= 0 or ratio <= 0:
            continue
        distance = abs(ratio - 1.0)
        if best is None or distance < best[0]:
            best = (distance, {"flow_m3h": flow, "head_m": head, "ratio": ratio})
    return best[1] if best else None


def rated_tower_point(path):
    """取最接近 (湿球 28℃, 进塔 37℃, 出塔 32℃) 的工况；同温湿度取冷却水量最大者。"""
    path = Path(path)
    try:
        rows = _rows(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    labels_needed = ("进风湿球温度", "进塔水温", "出塔水温", "冷却水量", "风机风量")
    header, columns = None, None
    for index, row in enumerate(rows):
        labels = [str(cell or "").strip() for cell in row]
        found = {}
        for label in labels_needed:
            position = next((i for i, text in enumerate(labels) if text.startswith(label)), None)
            if position is not None:
                found[label] = position
        if len(found) == len(labels_needed):
            header, columns = index, found
            break
    if header is None:
        return None
    points = []
    for row in rows[header + 1:]:
        if max(columns.values()) >= len(row):
            continue
        try:
            wet = float(row[columns["进风湿球温度"]])
            hot = float(row[columns["进塔水温"]])
            cold = float(row[columns["出塔水温"]])
            water = float(row[columns["冷却水量"]])
            air = float(row[columns["风机风量"]])
        except (TypeError, ValueError):
            continue
        if water <= 0 or air <= 0:
            continue
        distance = ((wet - RATED_TOWER_WET_C) ** 2 + (hot - RATED_TOWER_HOT_C) ** 2
                    + (cold - RATED_TOWER_COLD_C) ** 2)
        points.append((distance, water, air, wet, hot, cold))
    if not points:
        return None
    nearest = min(point[0] for point in points)
    _distance, water, air, wet, hot, cold = max(
        (point for point in points if point[0] <= nearest + 1e-9),
        key=lambda point: (point[1], point[2]))
    return {"water_m3h": water, "air_m3h": air, "wet_c": wet, "hot_c": hot, "cold_c": cold}


def rated_params(kind, path, params=None):
    """按设备类型取额定工况点，返回 `(需要写回的设备参数, 取用说明)`。

    机组固定为 冷冻水出水 7℃／冷却水进水 30℃／PLR=100%；水泵为水量比例 100%；
    冷却塔为湿球 28℃／进塔 37℃／出塔 32℃。`params` 仅用于计算机组两侧额定流量。
    取不到工况点时返回空字典与原因。
    """
    params = params or {}
    if kind == "chiller":
        point = rated_point(path)
        if point is None:
            return {}, "性能表无 PLR=100% 工况点，额定参数未变"
        values = {"额定制冷量": point["capacity_kw"], "额定COP": point["cop"]}
        chw_flow, cw_flow = schema.chiller_flow_rates({**params, **values})
        values.update({"冷冻水额定流量": chw_flow, "冷却水额定流量": cw_flow})
        return values, (f"额定点 {point['outlet_c']:.1f}℃/{point['inlet_c']:.1f}℃ "
                        f"PLR=100%")
    if kind in ("chw_pump", "cw_pump"):
        point = rated_pump_point(path)
        if point is None:
            return {}, "性能表无水量比例 100% 的工况点，额定参数未变"
        return ({"额定流量": point["flow_m3h"], "额定扬程": point["head_m"]},
                f"额定点 水量比例 {point['ratio']:.0%}（{point['flow_m3h']:.1f} m³/h）")
    point = rated_tower_point(path)
    if point is None:
        return {}, "性能表无冷却塔工况点，额定参数未变"
    return ({"额定冷却水量": point["water_m3h"], "风机风量": point["air_m3h"],
             "额定进塔水温": point["hot_c"], "额定出塔水温": point["cold_c"],
             "额定湿球温度": point["wet_c"]},
            f"额定点 湿球 {point['wet_c']:.1f}℃／进 {point['hot_c']:.1f}℃／"
            f"出 {point['cold_c']:.1f}℃")
