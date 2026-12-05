"""Regression tests for chiller-grade calculation grouping."""

import unittest
from unittest.mock import patch

from engine.dispatch import optimize_utils
from engine.dispatch.flow_allocation import pump_checks_enabled, pump_flow_limits
from engine.models.power_models import tower_capacity_kw, tower_dispatch
from engine.models.pump_lookup import solve_pump


def plant_with_grades(*grades):
    return {
        "equipment": {
            f"CH-{index:02d}": {
                "kind": "主机", "备用设备": "否", "model_grade": grade,
            }
            for index, grade in enumerate(grades, 1)
        },
    }


class CalculationProfileTests(unittest.TestCase):
    def test_groups_are_all_a_all_c_or_other(self):
        all_a = optimize_utils.calculation_profile(plant_with_grades("A"))
        all_c = optimize_utils.calculation_profile(plant_with_grades("C", "C"))
        self.assertEqual((all_a["group"], all_a["calculation_class"]), ("全部A级", "1类计算"))
        self.assertFalse(all_a["tower_checks"])
        self.assertFalse(all_a["pump_checks"])
        self.assertEqual((all_c["group"], all_c["calculation_class"]), ("全部C级", "3类计算"))
        self.assertTrue(all_c["tower_checks"])
        self.assertTrue(all_c["pump_checks"])
        for grades in (("B",), ("A", "B"), ("A", "C"), ("B", "C"), ("A", "B", "C")):
            profile = optimize_utils.calculation_profile(plant_with_grades(*grades))
            self.assertEqual((profile["group"], profile["calculation_class"]), ("不含C且包含B", "2类计算"))
            self.assertFalse(profile["tower_checks"])
            self.assertTrue(profile["pump_checks"])

    def test_class_one_skips_pump_flow_limits(self):
        coefficients = [40., 0., -10.]
        def head(flow):
            return sum(c*(flow/100.)**i for i, c in enumerate(coefficients))
        pump = {"id": "P1", "kind": "冷冻水泵", "model_grade": "B", "额定流量": 100.,
                "points": [(q, head(q), 1000*9.80665*q*head(q)/3600000/.8) for q in (30., 80., 130.)],
                "operating_flow_m3h_50hz": [30., 130.], "是否采用变频水泵": "是",
                "变频专用电机": "是", "最低运行频率": 30.,
                "curve_model": {"rated_flow_m3h": 100., "head_coefficients": coefficients,
                                "efficiency_coefficients": [.8]}}
        plant = plant_with_grades("A")
        plant["equipment"]["P1"] = pump
        self.assertFalse(pump_checks_enabled(plant))
        low, high = pump_flow_limits(pump, plant)
        self.assertLess(low, 30.)
        self.assertGreater(high, 130.)
        self.assertIsNone(solve_pump(pump, 12., 10.))
        self.assertIsNotNone(solve_pump(pump, 12., 10., False))
        plant["equipment"]["CH-01"]["model_grade"] = "C"
        plant.pop("_pump_checks_enabled")
        self.assertTrue(pump_checks_enabled(plant))
        self.assertEqual(pump_flow_limits(pump, plant), (30.*30./50., 130.))

    def test_standby_chiller_does_not_change_group(self):
        plant = plant_with_grades("A", "C")
        plant["equipment"]["CH-02"]["备用设备"] = "是"
        self.assertEqual(optimize_utils.calculation_profile(plant)["group"], "全部A级")

    def test_only_all_c_uses_adaptive_refinement(self):
        load = {"load_kw": 100.0, "wet_bulb_c": 20.0}
        for grades, expected_calls in ((('A',), 0), (('B',), 0),
                                       (('A', 'C'), 0), (('C', 'C'), 1)):
            plant = plant_with_grades(*grades)
            with (patch.object(optimize_utils, "supply_temperature", return_value=7.0),
                  patch.object(optimize_utils, "running_load_candidates",
                               side_effect=lambda *args, **kwargs: iter((100.0,))),
                  patch.object(optimize_utils, "_best_mode_at_running_load", return_value=None),
                  patch.object(optimize_utils, "_fine_mode_at_running_load",
                               return_value={"flags": []}) as fine):
                optimize_utils.best_mode(load, list(plant["equipment"].values()), plant)
            self.assertEqual(fine.call_count, expected_calls)

    def test_non_class_three_tower_limits_do_not_reject_candidate(self):
        tower = {
            "id": "CT-01", "rated_rejection_kw": 1000., "rated_water_m3h": 100.,
            "最低布水量比例": 30., "最高布水量比例": 80., "风机是否变频": "是",
            "最低风机频率": 30., "rated_air_m3h": 180000., "rated_fan_kw": 10.,
        }
        hot, wet, rho_water, rho_air = 37., 28., 1000., 1.2
        capacity = tower_capacity_kw(tower, 100., 1., hot, wet, rho_water, rho_air)
        self.assertIsNone(tower_dispatch([tower], 100., capacity * 1.2, hot, wet,
                                          rho_water, rho_air))
        result = tower_dispatch([tower], 100., capacity * 1.2, hot, wet,
                                rho_water, rho_air, check_constraints=False)
        self.assertIsNotNone(result)
        self.assertGreater(result["devices"]["CT-01"]["frequency_hz"], 50.)
        self.assertIn("tower_constraints_skipped", result["flags"])

    def test_class_three_merkel_tower_inverse_preserves_heat_balance(self):
        tower = {
            "id": "CT-C", "rated_rejection_kw": 1000., "rated_water_m3h": 100.,
            "最低布水量比例": 30., "最高布水量比例": 100., "风机是否变频": "是",
            "最低风机频率": 30., "rated_air_m3h": 180000., "rated_fan_kw": 10.,
            "tower_model": {
                "type": "merkel_scheier", "ua_ref_kw_per_k": 120.,
                "water_ref_m3h": 100., "air_ref_m3h": 180000., "wet_ref_c": 28.,
                "water_exponent": .65, "air_exponent": .8,
                "wetbulb_coefficient_per_c": 0., "pressure_pa": 101325.,
            },
            "calibration_factor": 1., "tower_capacity_factor": 1.,
        }
        hot, wet, rho_water, rho_air = 37., 28., 1000., 1.2
        rated = tower_capacity_kw(tower, 100., 1., hot, wet, rho_water, rho_air)
        heat = rated * .8
        result = tower_dispatch([tower], 100., heat, hot, wet, rho_water, rho_air)
        self.assertIsNotNone(result)
        device = result["devices"]["CT-C"]
        self.assertGreater(device["frequency_hz"], 30.)
        self.assertLess(device["frequency_hz"], 50.)
        actual = tower_capacity_kw(tower, 100., device["frequency_hz"] / 50.,
                                   hot, wet, rho_water, rho_air)
        self.assertAlmostEqual(actual, heat, places=4)


if __name__ == "__main__":
    unittest.main()
