"""Format and write bilingual interval results and JSON reports.

This module only prepares output files; plant loading and dispatch stay in runner.
"""

import csv
import json

from engine.dispatch.chiller_scheduling import startup_full_power_kw, startup_multiplier
from engine.io.report_format import format_number, report_json


CSV_LABELS = {
    "chw_flow_control_mode": "冷冻水末端流量控制方式", "chw_flow_alpha": "负荷-流量指数",
    "system_load_ratio": "系统负荷率", "chw_supply_control_mode": "冷冻水出水温度控制方式",
    "chw_delta_control_status": "冷冻水温差控制状态",
    "row": "源表行号", "time": "时间", "hours": "时长小时", "load_kw": "冷负荷千瓦",
    "wet_bulb_c": "湿球温度摄氏度", "dry_bulb_c": "干球温度摄氏度",
    "chillers": "运行主机", "chiller_settings": "冷水机组工况",
    "started_chillers": "启动主机",
    "cycle_phase": "运行阶段", "duty": "占空比", "chw_supply_c": "冷冻水供水温度摄氏度",
    "start_delay_hours": "时段内等待开机小时",
    "chw_return_c": "冷冻水进主机混合回水温度摄氏度", "cw_supply_c": "冷却水供水温度摄氏度",
    "chw_terminal_return_c": "系统末端回水温度摄氏度",
    "chiller_chw_inlet_c": "主机冷冻水进水温度摄氏度",
    "cw_return_c": "冷却水回水温度摄氏度", "chw_branch_flow_m3h": "冷冻水末端需求流量立方米每小时",
    "chw_pump_flow_m3h": "冷冻水泵流量立方米每小时", "chw_bypass_m3h": "冷冻水旁通流量立方米每小时",
    "cw_flow_m3h": "冷却水流量立方米每小时",
    "cw_tower_flow_m3h": "冷却塔布水量立方米每小时",
    "cw_tower_bypass_m3h": "冷却塔旁通流量立方米每小时",
    "cw_tower_outlet_c": "冷却塔出水温度摄氏度",
    "cw_mixed_inlet_c": "旁通混合后进主机温度摄氏度",
    "chw_pump_settings": "冷冻水泵设置",
    "cw_pump_settings": "冷却水泵设置", "tower_settings": "冷却塔设置",
    "chiller_kw": "主机功率千瓦", "chw_pump_kw": "冷冻水泵功率千瓦",
    "cw_pump_kw": "冷却水泵功率千瓦", "tower_fan_kw": "冷却塔风机功率千瓦",
    "running_energy_kwh": "运行电耗千瓦时", "startup_energy_kwh": "启动电耗千瓦时",
    "interval_energy_kwh": "时段电耗千瓦时", "flags": "标记",
    "calculation_time_s": "计算耗时秒",
    "device_states": "设备连续开停状态", "device_events": "实际启停事件",
    "decision_reason": "调度原因", "group_cop": "主机组合COP",
    "cw_inlet_target_c": "冷却水进主机目标温度摄氏度",
    "cw_inlet_deviation_c": "冷却水进主机温度偏差摄氏度",
    "cw_inlet_control_status": "冷却水进主机温度控制状态",
    "available_capacity_kw": "可调用主机容量千瓦", "capacity_shortfall_kw": "主机制冷量缺口千瓦",
    "overload_factor": "超负荷系数", "overload_supply_c": "超负荷供水目标摄氏度",
    "overload_delta_c": "超负荷冷冻水温差目标摄氏度",
    "overload_cw_delta_max_c": "超负荷冷却水温差搜索上限摄氏度",
    "rejection_kw": "冷却塔排热需求千瓦", "tower_capacity_kw": "冷却塔工况最大排热能力千瓦",
    "tower_margin_kw": "冷却塔排热余量千瓦",
    **{f"{side}_delta_{field}_c": f"{label}温差{meaning}摄氏度"
       for side, label in (("chw", "末端冷冻水"), ("cw", "冷却水"))
       for field, meaning in (("target", "目标"), ("actual", "实际"), ("deviation", "偏差"))},
}


def write_json(path, data):
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")




def write_schedule_csv(path, rows, plant):
    chillers = {item["id"]: item for item in plant["equipment"].values()
                if item["kind"] == "主机"}
    reference_hours = plant["by_row"][28]
    fields = [
        "row", "time", "hours", "load_kw", "wet_bulb_c", "dry_bulb_c", "chillers",
        "started_chillers", "cycle_phase", "duty", "start_delay_hours", "chw_supply_c", "chw_return_c", "chw_terminal_return_c", "chiller_chw_inlet_c",
        "cw_supply_c", "cw_return_c", "chw_branch_flow_m3h", "chw_pump_flow_m3h",
        "chw_bypass_m3h", "cw_flow_m3h", "cw_tower_flow_m3h",
        "cw_tower_bypass_m3h", "cw_tower_outlet_c", "cw_mixed_inlet_c", "chiller_settings",
        "chw_pump_settings", "cw_pump_settings",
        "tower_settings", "chiller_kw", "chw_pump_kw", "cw_pump_kw", "tower_fan_kw",
        "running_energy_kwh", "startup_energy_kwh", "interval_energy_kwh", "flags",
        "group_cop", "decision_reason", "device_states", "device_events",
        "cw_inlet_target_c", "cw_inlet_deviation_c", "cw_inlet_control_status",
        "chw_delta_target_c", "chw_delta_actual_c", "chw_delta_deviation_c",
        "chw_flow_control_mode", "chw_flow_alpha", "system_load_ratio", "chw_supply_control_mode",
        "chw_delta_control_status",
        "cw_delta_target_c", "cw_delta_actual_c", "cw_delta_deviation_c",
        "calculation_time_s",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writerow({key: f"{CSV_LABELS[key]}/{key}" for key in fields})

        def write_row(record):
            writer.writerow({key: format_number(value)
                             if key != "row" and type(value) in (int, float) else value
                             for key, value in record.items()})

        for row in rows:
            if row.get("warning"):
                if row["warning"]["code"] == "LOW_LOAD_PUMP_ONLY_UNSERVED":
                    write_row({**{key: row.get(key) for key in fields},
                               "chillers": "", "started_chillers": "",
                               "chiller_settings": "{}", "chw_pump_settings": report_json(row["chw_pumps"]),
                               "cw_pump_settings": "{}", "tower_settings": "{}",
                               "chiller_kw": 0., "chw_pump_kw": row["power_kw"]["chw_pump"],
                               "cw_pump_kw": 0., "tower_fan_kw": 0.,
                               "flags": ",".join(row["flags"]),
                               "device_states": report_json(row["device_states"])})
                    continue
                write_row({key: (row.get(key) if key in fields[:6] or key == "calculation_time_s" else
                                       row["warning"]["code"] if key == "flags" else "null")
                                 for key in fields})
                continue
            power = row["power_kw"]
            settings = {}
            for identifier in sorted(chillers):
                if identifier not in row["chillers"]:
                    header = row.get("chiller_header_flows", {}).get(identifier, {})
                    settings[identifier] = {
                        "status": "off", "cooling_kw": 0, "plr": 0,
                        "cop": None, "power_kw": 0, "chw_flow_m3h": header.get("chw_flow_m3h", 0),
                        "chw_effective_flow_m3h": header.get("chw_effective_flow_m3h", 0),
                        "cw_flow_m3h": header.get("cw_flow_m3h", 0), "duty": 0, "on_hours": 0,
                        "chw_inlet_c": row["chw_supply_c"] if header.get("chw_flow_m3h") else None,
                        "chw_outlet_c": row["chw_supply_c"] if header.get("chw_flow_m3h") else None,
                        "cw_inlet_c": row["cw_supply_c"] if header.get("cw_flow_m3h") else None,
                        "cw_outlet_c": header.get("cw_outlet_c"),
                        "running_energy_kwh": 0, "startup_energy_kwh": 0,
                    }
                    continue
                index = row["chillers"].index(identifier)
                cooling = row["chiller_loads_kw"][index]
                cop = row["chiller_cop"][index]
                unit_power = cooling / cop
                share = cooling / row["instantaneous_cooling_kw"]
                settings[identifier] = {
                    "status": ("running" if row["duty"] >= 1 - 1e-8
                               else "cycling"),
                    "cooling_kw": cooling,
                    "plr": cooling / chillers[identifier]["额定制冷量"],
                    "cop": cop,
                    "power_kw": unit_power,
                    "chw_flow_m3h": row["chiller_chw_flows_m3h"][index] if row.get("chiller_chw_flows_m3h") else row["chw_pump_flow_m3h"]*share,
                    "chw_effective_flow_m3h": row["chiller_chw_effective_flows_m3h"][index] if row.get("chiller_chw_effective_flows_m3h") else row["chw_branch_flow_m3h"]*share,
                    "cw_flow_m3h": row["chiller_cw_flows_m3h"][index],
                    "model_file": chillers[identifier]["model_file"],
                    "cop_multiplier": chillers[identifier]["cop_multiplier"],
                    "variable_speed_chiller": chillers[identifier]["是否变频冷水机组"],
                    "startup_penalty_fraction": startup_multiplier(chillers[identifier]),
                    "startup_full_load_power_kw": startup_full_power_kw(chillers[identifier], row),
                    "chw_inlet_c": row["chw_supply_c"]+cooling/(1.163*row["chiller_chw_flows_m3h"][index]) if row.get("chiller_chw_flows_m3h") else row["chw_return_c"],
                    "chw_outlet_c": row["chw_supply_c"],
                    "cw_inlet_c": row["cw_supply_c"],
                    "cw_outlet_c": row.get("cw_outlets_c", [row["cw_return_c"]]*len(row["chillers"]))[index],
                    "duty": row["duty"], "on_hours": row["duty"] * row["hours"],
                    "running_energy_kwh": unit_power * row["duty"] * row["hours"],
                    "startup_energy_kwh": (startup_full_power_kw(chillers[identifier], row) * reference_hours *
                                            startup_multiplier(chillers[identifier])
                                            if identifier in row["started_chillers"] else 0),
                }
            write_row({**{key: row.get(key) for key in fields},
                             "chiller_chw_inlet_c": row.get("chiller_chw_inlet_c", row.get("chw_return_c")),
                             "chillers": ",".join(row["chillers"]),
                             "chiller_settings": report_json(settings),
                             "started_chillers": ",".join(row["started_chillers"]),
                             "chw_pump_settings": report_json(row.get("chw_pumps", {})),
                             "cw_pump_settings": report_json(row.get("cw_pumps", {})),
                             "tower_settings": report_json(row.get("towers", {})),
                             "chiller_kw": power["chiller"], "chw_pump_kw": power["chw_pump"],
                             "cw_pump_kw": power["cw_pump"], "tower_fan_kw": power["tower_fan"],
                             "device_states": report_json(row.get("device_states", {})),
                             "device_events": report_json(row.get("device_events", [])),
                             "flags": ",".join(row["flags"])})
