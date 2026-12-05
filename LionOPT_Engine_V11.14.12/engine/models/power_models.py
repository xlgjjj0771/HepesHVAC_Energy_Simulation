"""FCG three-input chiller response surface and cooling tower model."""

WATER_FACTOR = 1.163  # kW/(m3/h.K), per project configuration
C1, C2, C3 = 4.2, 1.32, 1.11


def chiller_cop(chiller: dict, plr: float, chw_supply_c: float,
                cw_inlet_c: float, cw_outlet_c: float) -> tuple[float, bool] | None:
    # T1 is chilled outlet; T2 is condenser return to the tower.
    # cw_inlet_c stays in the signature for the rest of the dispatch interface.
    return chiller["power_model"].cop(chw_supply_c, cw_outlet_c, plr,
                                       chiller["最大负荷率"] / 100,
                                       chiller.get("model_runtime_bounds"),
                                       chiller.get("model_reference_conditions"),
                                       chiller.get("cop_multiplier", 1.0))


def chiller_power(chillers: list[dict], run_loads_kw: list[float],
                  chw_supply_c: float, tower_hot_c: float, cw_flow_m3h: float,
                  cw_inlet_limits: tuple[float, float], flow_weights=None) -> dict | None:
    total_load = sum(run_loads_kw)
    power = 0.0
    cop_values = []
    extrapolated = False
    model_estimate = False
    plr_extrapolated = any(load / chiller["额定制冷量"] > max(chiller["plr_axis"]) + 1e-8
                           for chiller, load in zip(chillers, run_loads_kw))
    if cw_flow_m3h <= 0:
        return None
    for chiller, load in zip(chillers, run_loads_kw):
        value = chiller_cop(chiller, load / chiller["额定制冷量"],
                            chw_supply_c, 0, tower_hot_c)
        if value is None:
            return None
        cop, outside_table = value
        extrapolated |= outside_table
        model_estimate |= chiller["power_model"].uses_estimator(
            chw_supply_c, tower_hot_c, load / chiller["额定制冷量"])
        power += load / cop
        cop_values.append(cop)
    cw_inlet = tower_hot_c - (total_load + power) / (WATER_FACTOR * cw_flow_m3h)
    if not cw_inlet_limits[0] <= cw_inlet <= cw_inlet_limits[1]:
        return None
    flows = condenser_flows(chillers, run_loads_kw, cop_values, cw_flow_m3h, flow_weights)
    if flows is None:
        return None
    return {"power_kw": power, "cop": cop_values, "cw_inlet_c": cw_inlet, "cw_flows_m3h": flows,
            "rejection_kw": total_load + power, "extrapolated": extrapolated,
            "plr_extrapolated": plr_extrapolated, "model_estimate": model_estimate}


def condenser_flows(chillers, loads, cops, total_flow, flow_weights=None):
    weights = (flow_weights if flow_weights is not None else
               [q * (1 + 1 / cop) for q, cop in zip(loads, cops)])
    flows = [total_flow * weight / sum(weights) for weight in weights]
    if any(ch.get("check_chiller_flow_limits", True) and
           not ch["冷凝器最小流量"] - 1e-7 <= flow <= ch["冷凝器最大流量"] + 1e-7
           for ch, flow in zip(chillers, flows)):
        return None
    return flows


def tower_capacity_kw(tower: dict, flow_m3h: float, fan_speed: float,
                      hot_c: float, wet_bulb_c: float, density_water: float,
                      density_air: float) -> float:
    if tower.get('tower_model'):
        from engine.models.tower_models import capacity_kw
        return (tower.get('calibration_factor', 1.) * tower.get('tower_capacity_factor', 1.) *
                capacity_kw(tower['tower_model'], flow_m3h,
                            tower['rated_air_m3h'] * fan_speed, hot_c, wet_bulb_c, density_air))
    water_kg_s = density_water * flow_m3h / 3600
    air_kg_s = density_air * tower["rated_air_m3h"] * fan_speed / 3600
    if hot_c <= wet_bulb_c or air_kg_s <= 0:
        return 0.0
    # 系数可由配置覆盖（A 级额定点模型）；缺省与内置常量一致。
    c1 = tower.get("tower_c1", C1)
    c2 = tower.get("tower_c2", C2)
    c3 = tower.get("tower_c3", C3)
    return (tower.get("calibration_factor", 1.0) * tower.get("tower_capacity_factor", 1.0) * c1 * water_kg_s ** c3 /
            (1 + c2 * (water_kg_s / air_kg_s) ** c3) * (hot_c - wet_bulb_c))


def tower_min_approach_c(wet_bulb_c: float, capacity_ratio: float) -> float:
    return (0.004 * wet_bulb_c ** 2 - 0.4803 * wet_bulb_c + 14.287) * capacity_ratio


def _rated_tower_speed(tower: dict, flow_m3h: float, heat_kw: float,
                       hot_c: float, wet_bulb_c: float,
                       density_water: float, density_air: float) -> float | None:
    """Invert the explicit A-level tower curve for the variable-fan speed."""
    if tower.get("tower_model") or heat_kw <= 0 or hot_c <= wet_bulb_c:
        return None
    water = density_water * flow_m3h / 3600
    air = density_air * tower["rated_air_m3h"] / 3600
    c1, c2, c3 = (tower.get(key, default) for key, default in
                   (("tower_c1", C1), ("tower_c2", C2), ("tower_c3", C3)))
    base = tower.get("calibration_factor", 1.) * tower.get("tower_capacity_factor", 1.) * c1 * water ** c3 * (hot_c - wet_bulb_c)
    ratio = c2 * (water / air) ** c3
    denominator = base / heat_kw - 1.
    if base <= 0 or ratio < 0 or denominator <= 0:
        return None
    return (ratio / denominator) ** (1 / c3)


def _tower_speed_for_capacity(tower: dict, flow_m3h: float, heat_kw: float,
                              hot_c: float, wet_bulb_c: float,
                              density_water: float, density_air: float,
                              low_speed: float, high_speed: float) -> float | None:
    if tower.get("tower_model"):
        from engine.models.tower_models import fan_speed_for_capacity
        scale = tower.get("calibration_factor", 1.) * tower.get("tower_capacity_factor", 1.)
        if scale <= 0:
            return None
        return fan_speed_for_capacity(
            tower["tower_model"], flow_m3h, tower["rated_air_m3h"], hot_c,
            wet_bulb_c, heat_kw / scale, density_air, low_speed, high_speed)
    speed = _rated_tower_speed(tower, flow_m3h, heat_kw, hot_c, wet_bulb_c,
                               density_water, density_air)
    return speed if speed is not None and low_speed - 1e-8 <= speed <= high_speed + 1e-8 else None


def tower_dispatch(towers: list[dict], total_flow: float, rejection_kw: float,
                   hot_c: float, wet_bulb_c: float, rho_water: float,
                   rho_air: float, allocation_key="rated_rejection_kw",
                   check_constraints=True) -> dict | None:
    if not towers:
        return None
    capacities = [tower[allocation_key] for tower in towers]
    total_capacity = sum(capacities)
    result, total_power, flags = {}, 0.0, []
    for tower, rated in zip(towers, capacities):
        flow = total_flow * rated / total_capacity
        if (check_constraints and
                not tower["rated_water_m3h"] * tower["最低布水量比例"] / 100 <= flow <=
                tower["rated_water_m3h"] * tower["最高布水量比例"] / 100):
            return None
        heat = rejection_kw * rated / total_capacity
        variable = tower["风机是否变频"] == "是"
        low = tower["最低风机频率"] / 50 if variable else 1.0
        high = 1.0  # All tower fans are capped at 50 Hz.
        q_low = tower_capacity_kw(tower, flow, low, hot_c, wet_bulb_c, rho_water, rho_air)
        q_high = tower_capacity_kw(tower, flow, high, hot_c, wet_bulb_c, rho_water, rho_air)
        if check_constraints and (heat > q_high + 1e-5 or q_low <= 0):
            return None
        if variable and check_constraints and heat >= q_low - 1e-7:
            speed = _tower_speed_for_capacity(
                tower, flow, heat, hot_c, wet_bulb_c, rho_water, rho_air, low, high)
            if speed is not None:
                fan_kw = tower["rated_fan_kw"] * speed ** 3
                total_power += fan_kw
                result[tower["id"]] = {"flow_m3h": flow, "frequency_hz": 50 * speed,
                                        "fan_duty": 1.0, "rejection_kw": heat, "power_kw": fan_kw}
                continue
        if not check_constraints and variable:
            # Class 1/2 still use the performance model, but do not reject a
            # candidate when the inferred frequency is outside the configured
            # minimum/50 Hz range. Expand the upper bracket when required.
            low, high = 0.0, 1.0
            speed = _rated_tower_speed(tower, flow, heat, hot_c, wet_bulb_c, rho_water, rho_air)
            if speed is not None:
                duty = 1.0
                flags.append("tower_constraints_skipped")
                fan_kw = tower["rated_fan_kw"] * speed ** 3 * duty
                total_power += fan_kw
                result[tower["id"]] = {"flow_m3h": flow, "frequency_hz": 50 * speed,
                                        "fan_duty": duty, "rejection_kw": heat, "power_kw": fan_kw}
                continue
            q_high = tower_capacity_kw(tower, flow, high, hot_c, wet_bulb_c, rho_water, rho_air)
            for _ in range(30):
                if q_high >= heat or q_high <= 0:
                    break
                high *= 2.0
                q_high = tower_capacity_kw(tower, flow, high, hot_c, wet_bulb_c, rho_water, rho_air)
            if q_high <= 0:
                speed, duty = 1.0, 1.0
            else:
                for _ in range(40):
                    mid = (low + high) / 2
                    if tower_capacity_kw(tower, flow, mid, hot_c, wet_bulb_c,
                                         rho_water, rho_air) < heat:
                        low = mid
                    else:
                        high = mid
                speed, duty = (low + high) / 2, 1.0
            flags.append("tower_constraints_skipped")
        elif heat < q_low:
            # Explicit time-average fan cycling approximation. The rated
            # instantaneous model remains at the minimum permitted frequency.
            speed, duty = low, heat / q_low
            flags.append("tower_fan_cycling_estimate")
        else:
            duty = 1.0
            for _ in range(30):
                mid = (low + high) / 2
                q = tower_capacity_kw(tower, flow, mid, hot_c, wet_bulb_c, rho_water, rho_air)
                if q < heat:
                    low = mid
                else:
                    high = mid
            speed = (low + high) / 2
        if not check_constraints and "tower_constraints_skipped" not in flags:
            flags.append("tower_constraints_skipped")
        fan_kw = tower["rated_fan_kw"] * speed ** 3 * duty
        total_power += fan_kw
        result[tower["id"]] = {"flow_m3h": flow, "frequency_hz": 50 * speed,
                                "fan_duty": duty, "rejection_kw": heat, "power_kw": fan_kw}
    return {"power_kw": total_power, "devices": result, "flags": sorted(set(flags))}
