"""水泵源表存在扬程驼峰段时，按厂家允许运行区间限定可用工况并拟合辨识曲线。"""

import os
import shutil
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE = Path(__file__).resolve().parents[1]

from engine.io.config import InputPaths, load_plant  # noqa: E402
from engine.models.pump_lookup import (curve_value, feasible_flow_limits,  # noqa: E402
                                       fit_pump_model, flow_limits,
                                       operating_flow_range, set_operating_flow_range,
                                       solve_pump)

EXAMPLE = BASE / "projects" / "示例工程"

FLOWS = (30., 50., 70., 85., 95., 105., 115., 125.)
HEADS = (46., 43., 40.5, 39.2, 39.6, 38.5, 35., 30.)
EFFICIENCIES = (0.42, 0.68, 0.80, 0.84, 0.83, 0.79, 0.70, 0.55)


def _source_points(scale=1.0, head_scale=1.0):
    points, efficiency = [], []
    for flow, head, eta in zip(FLOWS, HEADS, EFFICIENCIES):
        q, h = flow * scale, head * head_scale
        shaft = 1000 * 9.80665 * q * h / 3600000 / eta
        points.append((q, h, shaft))
        efficiency.append((q, eta, eta))
    return points, efficiency


def _device(allowed=(60., 105.), variable="否"):
    points, efficiency = _source_points()
    device = {"id": "P-01", "kind": "冷冻水泵", "points": points,
              "efficiency_points": efficiency, "model_grade": "C",
              "额定流量": 100., "额定扬程": 38.5,
              "是否采用变频水泵": variable, "变频专用电机": "否",
              "最低运行频率": 50., "最高运行频率": 50.,
              "工频最小流量": allowed[0], "工频最大流量": allowed[1]}
    operating_range = set_operating_flow_range(device, points)
    device["curve_model"] = fit_pump_model(points, 100., 38.5, "C", operating_range)
    return device


def test_curve_calibrates_rated_point_and_peak_efficiency():
    device = _device()
    assert curve_value(device, 100.)[0] == pytest.approx(38.5)
    assert curve_value(device, 85.)[1] == pytest.approx(0.84)
    assert curve_value(device, 50.) is None  # 越出厂家允许区间


def test_operating_range_clips_to_manufacturer_limits():
    assert operating_flow_range(_device()) == pytest.approx((60., 105.))
    assert flow_limits(_device()) == pytest.approx((60., 105.))
    assert flow_limits(_device(allowed=(50., 120.))) == pytest.approx((50., 120.))


def test_solve_pump_rejects_flow_outside_manufacturer_range():
    device = _device()
    assert solve_pump(device, 80., 30.)["frequency_hz"] == pytest.approx(50.)
    assert solve_pump(device, 50., 30.) is None
    assert solve_pump(device, 80., 45.) is None


def test_feasible_limits_scan_droop_and_pick_widest_run():
    device = _device()
    limits = feasible_flow_limits(device, 38.7)
    assert limits is not None
    assert limits[0] == pytest.approx(60.)
    assert limits[1] == pytest.approx(98.97, abs=0.5)


def _write_droop_table(path):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["Lion Plant Optimizer ｜水泵性能参数表"])
    sheet.append([None, "水量比例", "水量", "水泵扬程", "效率"])
    sheet.append(["单位", "%", "CMH", "M.H2O", "%"])
    for flow, head, eta in zip(FLOWS, HEADS, EFFICIENCIES):
        sheet.append([None, flow / 100., flow, head, eta])
    book.save(path)


def test_load_plant_fits_nonmonotone_source_curve(tmp_path):
    target = tmp_path / "工程"
    shutil.copytree(EXAMPLE, target, ignore=shutil.ignore_patterns("output"))
    table = target / "input" / "Equipment Specification Sheet" / "冷冻水泵性能参数VB9.7.xlsx"
    _write_droop_table(table)

    plant = load_plant(InputPaths.from_project(target))
    pump = plant["equipment"]["CHWP-01"]
    assert pump["curve_model"]["method"] == "Q-H cubic + Q-eta piecewise quadratic"
    assert "系数辨识" in pump["model_selection_reason"]
    low, high = flow_limits(pump)
    assert operating_flow_range(pump) == pytest.approx((40.0, 166.7), abs=0.2)
    assert low == pytest.approx(24.0, abs=0.05)    # 30 Hz 下限
    assert high == pytest.approx(166.7, abs=0.2)
    assert solve_pump(pump, 120., 20.) is not None
