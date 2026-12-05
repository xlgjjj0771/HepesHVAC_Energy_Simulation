"""Regression checks for bypass, model-grade flow limits, and interval cycling."""

import unittest
from unittest.mock import patch

from engine.dispatch.control_strategies import (MODES, OVERLOAD_SUPPLY_LIMIT_C, choose, mode_plant, overload_search_plant,
                                                overload_setpoints, schedule_strategy, strategy_candidates,
                                                transition)
from engine.dispatch.chiller_scheduling import startup_full_power_kw
from engine.dispatch.mpc_optimizer import MPCPlanner
from engine.dispatch.flow_allocation import chilled_operation, chiller_flow_bounds, header_chillers
from engine.dispatch.optimize_utils import (condenser_tower_operation, large_chiller_duty_allowed,
                                            low_load_duty_allowed, running_load_candidates)
from engine.io import config
from engine.io.load_generate import read_intervals
from engine.models.model_quality import resolve_model_decision
from engine.models.power_models import WATER_FACTOR, condenser_flows


class DispatchRuleUpdateTests(unittest.TestCase):
    def test_wet_bulb_correction_changes_load_temperature_and_clips(self):
        from engine.dispatch.optimize_utils import supply_temperature

        plant = {
            "by_row": {6: 1000.0, 10: 7.0, 11: 9.0},
            "equipment": {
                "CH-1": {"kind": "主机", "额定制冷量": 1000.0, "最小负荷率": 10.0}
            },
            "system": {"湿球-冷冻水修正系数": 0.2, "参考湿球温度": 28.0},
            "active_mode": "M3",
        }

        base = supply_temperature(500.0, plant)
        self.assertAlmostEqual(supply_temperature(500.0, plant, 30.0), min(9.0, base + 0.4))
        self.assertEqual(supply_temperature(500.0, plant, 18.0), 7.0)
        plant["system"]["湿球-冷冻水修正系数"] = 0.0
        self.assertAlmostEqual(supply_temperature(500.0, plant, 30.0), base)

    def test_restart_does_not_wait_with_legacy_minimum_off(self):
        plant = {"by_row": {28: .25, 30: .25, 31: .25},
                 "equipment": {"CH-1": {"id": "CH-1", "kind": "主机", "是否变频冷水机组": "是"}}}
        load = {"hours": .25, "time": "2026-06-01T12:30:00"}
        point = {"chillers": ["CH-1"], "duty": 1., "running_energy_kwh": 4.,
                 "power_kw": {"chiller": 16.}}
        for mode in MODES:
            with self.subTest(mode=mode), patch(
                    "engine.dispatch.control_strategies.startup_full_power_kw", return_value=20.):
                effective = mode_plant(plant, mode)
                states = {"CH-1": {"on": False, "on_hours": 0., "off_hours": 0.}}
                _, chosen, (_, events), started, startup, _, _ = choose(
                    [point], effective, states, load, mode)
                self.assertEqual(events, [{"id": "CH-1", "event": "start", "time": load["time"]}])
                self.assertEqual(chosen["start_delay_hours"], 0.)
                self.assertEqual(started, ["CH-1"])
                self.assertEqual(startup, 1.)
                self.assertIsNone(transition(states, {**point, "duty": .5}, load,
                                             effective["by_row"][30], effective["by_row"][31], states))
        self.assertEqual(plant["by_row"][31], .25)

    def test_old_workbook_restart_delay_is_ignored(self):
        from openpyxl import Workbook

        sheet = Workbook().active
        sheet["B34"], sheet["C34"] = "主机最短开机时间", .25
        sheet["B35"], sheet["C35"] = "主机最短停机时间", .25
        system, rows = config.system_values(sheet)
        self.assertEqual(rows[30], .25)
        self.assertEqual(rows[31], 0.)
        self.assertEqual(system["主机最短停机时间"], 0.)

    def test_global_load_boundaries_use_eligible_rated_chillers(self):
        small = {"id": "CH-small", "kind": "主机", "额定制冷量": 690.,
                 "最小负荷率": 20., "最大负荷率": 80.}
        large = {"id": "CH-large", "kind": "主机", "额定制冷量": 1648.,
                 "最小负荷率": 5., "最大负荷率": 75.}
        plant = {"equipment": {ch["id"]: ch for ch in (small, large)},
                 "all_equipment": {**{ch["id"]: ch for ch in (small, large)},
                                   "CH-reserve": {"kind": "主机", "额定制冷量": 9000.}},
                 "by_row": {10: 7., 12: 25., 15: 5., 17: 6.}}
        self.assertTrue(low_load_duty_allowed(137.99, plant))
        self.assertFalse(low_load_duty_allowed(138., plant))
        self.assertFalse(low_load_duty_allowed(138.01, plant))
        self.assertIsNone(overload_setpoints({"load_kw": 2338.}, plant))
        self.assertAlmostEqual(overload_setpoints({"load_kw": 2338.01}, plant)["available_capacity_kw"], 2338.)
        with patch("engine.dispatch.optimize_utils.minimum_running_load", return_value=138.):
            self.assertEqual(list(running_load_candidates([small], 138., plant)), [138.])
            self.assertEqual(list(running_load_candidates([small], 139., plant)), [139.])

    def test_overload_supply_uses_independent_thirteen_degree_limit(self):
        chiller = {"id": "CH-1", "kind": "主机", "额定制冷量": 1000.,
                   "最大负荷率": 100., "model_runtime_bounds": {"t1_c": [7., 9.],
                                                              "t2_c": [20., 40.]}}
        plant = {"equipment": {"CH-1": chiller},
                 "by_row": {10: 7., 11: 9., 12: 25., 15: 5., 17: 6.},
                 "strategy_controls": {"M3": {}}, "strategy_flow_controls": {"M3": {}}}
        self.assertEqual(OVERLOAD_SUPPLY_LIMIT_C, 13.)
        exact_limit_demand = 1000. * (OVERLOAD_SUPPLY_LIMIT_C / 7.) ** (2. / 3.)
        for demand in (1200., 1500., exact_limit_demand):
            with self.subTest(demand=demand):
                setpoints = overload_setpoints({"load_kw": demand}, plant)
                expected = 7. * (demand / 1000.) ** 1.5
                self.assertLessEqual(expected, OVERLOAD_SUPPLY_LIMIT_C + 1e-7)
                trial = overload_search_plant(plant, "M3", setpoints)
                self.assertAlmostEqual(trial["by_row"][10], expected)
                self.assertAlmostEqual(trial["equipment"]["CH-1"]["model_runtime_bounds"]["t1_c"][1], expected)
                self.assertEqual(chiller["model_runtime_bounds"]["t1_c"], [7., 9.])
        hot = {"load_kw": exact_limit_demand + .01}
        self.assertGreater(overload_setpoints(hot, plant)["overload_supply_c"], OVERLOAD_SUPPLY_LIMIT_C)
        for mode in ("M1", "M1A", "M2", "M3", "M4", "M5"):
            with self.subTest(mode=mode):
                self.assertEqual(strategy_candidates(hot, plant, {}, mode, "lionOPT"), [])
        with patch("engine.dispatch.control_strategies.constrained_plant", return_value=plant):
            self.assertEqual(MPCPlanner(plant)._options(hot, {}), [])

    def test_overload_startup_power_uses_the_temporary_temperature_domain(self):
        paths = config.InputPaths.from_project()
        plant = config.load_plant(paths)
        resolve_model_decision(plant, paths.root)
        chiller = next(device for device in plant["equipment"].values() if device["kind"] == "主机")
        supply = chiller["model_runtime_bounds"]["t1_c"][1] + 1.
        point = {"chillers": [chiller["id"]], "chw_supply_c": supply,
                 "cw_return_c": chiller["model_reference_conditions"]["t2_c"]}
        with self.assertRaises(ValueError):
            startup_full_power_kw(chiller, point)
        self.assertGreater(startup_full_power_kw(chiller, {**point, "overload_factor": 1.1}), 0.)
        self.assertLessEqual(chiller["model_runtime_bounds"]["t1_c"][1], supply - 1.)

    def test_normal_load_cannot_cycle_even_if_candidate_does(self):
        plant = {"equipment": {"CH-1": {"kind": "主机", "额定制冷量": 690.,
                                          "最小负荷率": 20.}}}
        states = {"CH-1": {"on": False, "on_hours": 0., "off_hours": 1.}}
        candidate = {"chillers": ["CH-1"], "duty": .5, "chw_pumps": {},
                     "cw_pumps": {}, "towers": {}}
        load = {"load_kw": 139., "hours": 1., "time": "2026-06-01T00:00:00"}
        self.assertIsNone(transition(states, candidate, load, .25, .25, {"CH-1"}, plant))
        load["load_kw"] = 60.
        self.assertIsNotNone(transition(states, candidate, load, .25, .25, {"CH-1"}, plant))

    def test_m3_large_unit_can_cycle_above_global_low_threshold(self):
        small = {"id": "CH-small", "kind": "主机", "额定制冷量": 690.,
                 "最小负荷率": 20., "最大负荷率": 100.}
        large = {"id": "CH-large", "kind": "主机", "额定制冷量": 1648.,
                 "最小负荷率": 20., "最大负荷率": 100.}
        plant = {"active_mode": "M3", "equipment": {ch["id"]: ch for ch in (small, large)}}
        states = {ch["id"]: {"on": False, "on_hours": 0., "off_hours": 1.}
                  for ch in (small, large)}
        load = {"load_kw": 139., "hours": 1., "time": "2026-06-01T00:00:00"}
        self.assertFalse(low_load_duty_allowed(139., plant))
        self.assertTrue(large_chiller_duty_allowed([large], 139., plant))
        self.assertFalse(large_chiller_duty_allowed([small], 139., plant))
        with patch("engine.dispatch.optimize_utils.minimum_running_load", return_value=329.6):
            self.assertEqual(list(running_load_candidates([large], 139., plant)), [])
            self.assertEqual(next(running_load_candidates([large], 139., plant,
                                                          allow_large_duty=True)), 329.6)
        point = {"chillers": ["CH-large"], "duty": 139. / 350., "chw_pumps": {},
                 "cw_pumps": {}, "towers": {}}
        self.assertIsNotNone(transition(states, point, load, .25, .25, set(states), plant))
        self.assertIsNone(transition(states, {**point, "chillers": ["CH-small"]},
                                     load, .25, .25, set(states), plant))
        self.assertIsNone(transition(states, point, load, .25, .25, set(states),
                                     {**plant, "active_mode": "M2"}))

    def test_chilled_bypass_is_not_limited_by_legacy_percentage(self):
        plant = {"active_mode": "M2", "topology": {"paired_pump": "公共母管自由组合"},
                 "by_row": {14: 2., 15: 5., 18: 100., 19: 20., 20: 100.,
                            24: "是", 25: 1., 33: 1000.}}
        chiller = {"id": "CH-1", "额定制冷量": 500., "蒸发器最小流量": 100.,
                   "蒸发器最大流量": 150.}
        with patch("engine.dispatch.optimize_utils.cooling_bank",
                   return_value={"power_kw": 5., "devices": {}}):
            result = chilled_operation([chiller], [300.], 60., 130., [], plant)
        self.assertIsNotNone(result)
        self.assertEqual(result["chiller_chw_flows_m3h"], [130.])

    def test_m1a_header_allocation_stops_water_at_off_chillers(self):
        chillers = {"CH-1": {"id": "CH-1", "kind": "主机"},
                    "CH-2": {"id": "CH-2", "kind": "主机"}}
        plant = {"active_mode": "M1A", "equipment": chillers, "header_equipment": chillers,
                 "topology": {"paired_pump": "公共母管自由组合",
                              "paired_cw_pump": "公共母管自由组合"}}
        running = [chillers["CH-1"]]
        for connection in ("paired_pump", "paired_cw_pump"):
            self.assertEqual(header_chillers(running, plant, connection), running)
        plant["active_mode"] = "M1"
        for connection in ("paired_pump", "paired_cw_pump"):
            self.assertEqual(len(header_chillers(running, plant, connection)), 2)

    def test_tower_bypass_keeps_full_rejection_and_mixing_balance(self):
        tower = {"id": "CT-1", "rated_rejection_kw": 1000.,
                 "rated_water_m3h": 100., "最低布水量比例": 30.,
                 "最高布水量比例": 80.}
        plant = {"by_row": {26: "是", 27: 1., 33: 1000., 34: 1.2},
                 "topology": {"paired_tower": "公共母管自由组合"}}
        def dispatch(_group, water, _heat, *_args):
            return ({"power_kw": 5., "flags": [], "devices": {"CT-1": {"flow_m3h": water}}}
                    if 30. <= water <= 80. else None)
        with patch("engine.dispatch.optimize_utils.tower_dispatch", side_effect=dispatch):
            result = condenser_tower_operation([tower], [], [], [], [],
                                               100., 100., 35., 25., plant)
            self.assertIsNotNone(result)
            self.assertEqual(result["cw_tower_flow_m3h"], 80.)
            self.assertEqual(result["cw_tower_bypass_m3h"], 20.)
            self.assertAlmostEqual(WATER_FACTOR * 80. *
                                   (35. - result["cw_tower_outlet_c"]), 100.)
            self.assertAlmostEqual(result["cw_mixed_inlet_c"],
                                   35. - 100. / (WATER_FACTOR * 100.))
            plant["by_row"][26] = "否"
            self.assertIsNone(condenser_tower_operation([tower], [], [], [], [],
                                                        100., 100., 35., 25., plant))

    def test_mixed_grade_disables_both_chiller_flow_checks(self):
        paths = config.InputPaths.from_project()
        from engine.models.train_chiller_models import build_models
        def one_b_grade(*args, **kwargs):
            actions = build_models(*args, **kwargs)
            actions[0]["predictor_type"] = "anchored_curve"
            return actions
        with patch("engine.models.train_chiller_models.build_models", side_effect=one_b_grade):
            plant = config.load_plant(paths)
        self.assertFalse(plant["check_chiller_flow_limits"])
        chiller = next(d for d in plant["equipment"].values() if d["kind"] == "主机")
        self.assertEqual(chiller_flow_bounds(chiller, plant, "chw")[0], 0.)
        self.assertGreater(chiller_flow_bounds(chiller, plant, "cw")[1],
                           chiller["冷凝器最大流量"])
        self.assertIsNotNone(condenser_flows([chiller], [100.], [5.],
                                             chiller["冷凝器最大流量"] * 1.2))

    def test_standby_a_grade_does_not_disable_active_c_grade_flow_checks(self):
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from openpyxl import load_workbook

        paths = config.InputPaths.from_project()
        with TemporaryDirectory() as tmp:
            workbook = load_workbook(paths.configuration_workbook)
            sheet = workbook["设备配置"]
            for original in list(sheet.iter_rows(min_row=5, values_only=True)):
                if original[1] != "CH-01":
                    continue
                row = list(original)
                row[1] = "CH-standby"
                row[4] = None
                row[5] = "无"
                if row[6] == "备用设备":
                    row[7] = "备用设备"
                sheet.append(row)
            workbook_path = Path(tmp) / "机房配置审核表_含备用主机.xlsx"
            workbook.save(workbook_path)
            workbook.close()
            plant = config.load_plant(replace(paths, configuration_workbook=workbook_path))

        self.assertEqual(plant["all_equipment"]["CH-standby"]["model_grade"], "A")
        self.assertTrue(all(ch["model_grade"] == "C" for ch in plant["equipment"].values()
                            if ch["kind"] == "主机"))
        self.assertTrue(plant["check_chiller_flow_limits"])
        self.assertTrue(all(ch["check_chiller_flow_limits"] for ch in plant["equipment"].values()
                            if ch["kind"] == "主机"))
        chiller = plant["equipment"]["CH-01"]
        self.assertEqual(chiller_flow_bounds(chiller, plant, "chw"),
                         (chiller["蒸发器最小流量"], chiller["蒸发器最大流量"]))
        self.assertEqual(chiller_flow_bounds(chiller, plant, "cw"),
                         (chiller["冷凝器最小流量"], chiller["冷凝器最大流量"]))

    def test_blank_load_flow_exponent_defaults_to_one(self):
        original = config.system_values
        def without_alpha(sheet):
            system, rows = original(sheet)
            system["负荷-流量指数 α"] = None
            return system, rows
        with patch.object(config, "system_values", side_effect=without_alpha):
            plant = config.load_plant(config.InputPaths.from_project())
        self.assertEqual(plant["strategy_flow_controls"]["M0"]["alpha"], 1.)
        self.assertEqual(plant["strategy_flow_controls"]["M3"]["alpha"], 1.)

    def test_every_mode_can_use_low_load_duty(self):
        paths = config.InputPaths.from_project()
        plant = config.load_plant(paths)
        resolve_model_decision(plant, paths.root)
        for setting in plant["strategy_flow_controls"].values():
            if setting["mode"] == "负荷-流量模型":
                setting["alpha"] = 1.
        row = read_intervals(paths.cooling_load_workbook, minimum_hours=.25)[0][0][8]
        load = {**row, "load_kw": 100., "hours": 2.}
        for mode in ("M0", "M1", "M2", "M3", "M4", "M5"):
            with self.subTest(mode=mode):
                result = schedule_strategy([[load]], plant, mode, "lionOPT")
                self.assertEqual(result["status"], "complete")
                point = result["segments"][0]["rows"][0]
                self.assertLess(point["duty"], 1.)
                self.assertGreaterEqual(point["on_hours"], plant["by_row"][30] - 1e-7)
                self.assertAlmostEqual(point["duty"] * point["instantaneous_cooling_kw"],
                                       load["load_kw"])


if __name__ == "__main__":
    unittest.main()
