from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


def test_psychrometric_mixing_conserves_enthalpy_and_moisture():
    root = Path(__file__).resolve().parents[1]
    path = next(root.glob("Psychrometric_Calculation*_1.0/psychro.py"))
    spec = spec_from_file_location("psychro", path)
    psychro = module_from_spec(spec)
    spec.loader.exec_module(psychro)

    fresh = psychro.calc_state(38, 101.325, "相对湿度", 80)
    room = psychro.calc_state(15, 101.325, "相对湿度", 30)
    mix = psychro.calc_mix(fresh, room, 50)
    for field in ("比焓", "含湿量"):
        assert mix[field] == pytest.approx((fresh[field] + room[field]) / 2)
    assert psychro.h_from(mix["干球温度"], mix["含湿量"]) == pytest.approx(mix["比焓"])

    with pytest.raises(ValueError, match="含湿量为负"):
        psychro.calc_state(26, 101.325, "含湿量", -622)
