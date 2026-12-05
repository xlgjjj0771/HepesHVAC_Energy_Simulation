"""冷却塔性能系数 c1/c2/c3 可配置化的生效验证。

覆盖：默认值沿用内置常量、c1 对换热量等比生效、额定点校准不吸收 c1，
以及审核表系数解析与范围校验。
"""

import sys
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.services import engine_adapter  # noqa: E402,F401  （把引擎包加入导入路径）
from engine.io.config import tower_coefficients  # noqa: E402
from engine.models.power_models import C1, tower_capacity_kw  # noqa: E402
from engine.models.rated_models import calibrate_tower  # noqa: E402

TOWER = {"id": "CT-01", "rated_air_m3h": 180000.0, "rated_water_m3h": 300.0,
         "rated_hot_c": 37.0, "rated_cw_outlet_c": 32.0, "rated_wet_bulb_c": 28.0,
         "rated_rejection_kw": 1.163 * 300.0 * 5.0}


def _capacity(**overrides):
    return tower_capacity_kw({**TOWER, **overrides}, 300.0, 1.0, 37.0, 28.0, 1000.0, 1.2)


def test_defaults_match_builtin_coefficients():
    assert _capacity() == pytest.approx(_capacity(tower_c1=4.2, tower_c2=1.32, tower_c3=1.11))


def test_c1_scales_capacity_linearly():
    base = _capacity()
    assert _capacity(tower_c1=C1 / 2) == pytest.approx(base / 2)


def test_c2_reduces_capacity():
    assert _capacity(tower_c2=1.32) < _capacity(tower_c2=0.62)


def test_calibration_stays_independent_of_user_coefficients():
    default = dict(TOWER)
    custom = dict(TOWER, tower_c1=2.1, tower_c2=0.9)
    calibrate_tower(default, 1000.0, 1.2)
    calibrate_tower(custom, 1000.0, 1.2)
    # 额定点用内置基准系数校准，用户系数不被 calibration_factor 抵消
    assert custom["calibration_factor"] == pytest.approx(default["calibration_factor"])


def test_config_reads_and_validates_coefficients():
    assert tower_coefficients({}) == [4.2, 1.32, 1.11]
    assert tower_coefficients({"冷却塔性能系数 c1": "3.1"}) == [3.1, 1.32, 1.11]
    with pytest.raises(ValueError):
        tower_coefficients({"冷却塔性能系数 c2": 1.5})
    with pytest.raises(ValueError):
        tower_coefficients({"冷却塔性能系数 c3": 0.0})
