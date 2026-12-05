"""水力计算核心算法。

已用多组实测输入/输出复核的结论：
- 沿程阻力 R = λ·ρ·v²/(2d)，ΔPy = R·L；
- 局部阻力 ΔPj = ξ·ρ·v²/2，总阻力 = ΔPy + ΔPj；
- λ：Re < 临界值时取 64/Re，否则用柯尔布鲁克公式（逐点吻合）；
- 水流量由负荷换算：Q(kg/h) = 860·P(kW)/Δt；
- 矩形风管当量直径 d = 2ab/(a+b)；圆形取直径；
- 风管"管壁粗糙度修正系数"直接乘在 R 上（实测系数 2 → R 翻倍）；
- 空气密度按湿空气计算（修正按钮），运动粘度保持用户输入值。
"""

import math

from data import STEEL_DN, WATER_PROPS

RE_CRIT = 2320.0          # 层流/紊流分界（实测切换发生在 Re 2311~2327 之间）
LOAD_TO_FLOW = 860.0      # kcal/h 换算：Q(kg/h) = 860·P(kW)/Δt


def water_props(temp_c):
    """按水温线性插值取 (运动粘度 ν, 密度 ρ)，单位 1e-6 m²/s、kg/m³。"""
    table = WATER_PROPS
    if temp_c <= table[0][0]:
        return table[0][1] * 1e-6, table[0][2]
    if temp_c >= table[-1][0]:
        return table[-1][1] * 1e-6, table[-1][2]
    lo = table[0]
    hi = table[-1]
    for i in range(len(table) - 1):
        if table[i][0] <= temp_c <= table[i + 1][0]:
            lo, hi = table[i], table[i + 1]
            break
    k = (temp_c - lo[0]) / float(hi[0] - lo[0])
    visc = (lo[1] + (hi[1] - lo[1]) * k) * 1e-6
    rho = lo[2] + (hi[2] - lo[2]) * k
    return visc, rho


def colebrook(re, rel_rough):
    """柯尔布鲁克公式求 λ（迭代求解）。"""
    lam = 0.02
    for _ in range(60):
        f = -2.0 * math.log10(rel_rough / 3.7 + 2.51 / (re * math.sqrt(lam)))
        new = 1.0 / (f * f)
        if abs(new - lam) < 1e-12:
            lam = new
            break
        lam = new
    return lam


def friction_factor(re, rel_rough):
    if re <= 0:
        return 0.0
    if re < RE_CRIT:
        return 64.0 / re
    return colebrook(re, rel_rough)


def hydraulic(d, rho, visc, v, rough_m):
    """圆管/当量圆管：返回 (ν雷诺数, λ, R Pa/m, 动压 Pa)。"""
    if d <= 0 or rho <= 0 or visc <= 0:
        return 0.0, 0.0, 0.0, 0.0
    re = v * d / visc
    lam = friction_factor(re, rough_m / d)
    dyn = 0.5 * rho * v * v
    r = lam * dyn / d
    return re, lam, r, dyn


def equivalent_diameter(width_mm, height_mm):
    a = width_mm / 1000.0
    b = height_mm / 1000.0
    if a <= 0 or b <= 0:
        return 0.0
    return 2.0 * a * b / (a + b)


def air_density(pressure_pa, temp_c, rh_percent):
    """湿空气密度：干空气 + 水蒸气分压（与实测修正结果一致）。"""
    t = temp_c + 273.15
    if t <= 0:
        return 0.0
    psat = 610.78 * math.exp(17.2694 * temp_c / (temp_c + 238.29))
    pv = max(0.0, min(1.0, rh_percent / 100.0)) * psat
    pd = max(0.0, pressure_pa - pv)
    return pd / (287.05 * t) + pv / (461.5 * t)


# ---------------- 水管 ----------------

FLOW_UNITS = ["m^3/s", "m^3/h", "kg/h", "L/s", "L/h"]


def flow_to_kg_h(value, unit, rho):
    if unit == "kg/h":
        return value
    if unit == "m^3/s":
        return value * rho * 3600.0
    if unit == "m^3/h":
        return value * rho
    if unit == "L/s":
        return value * rho * 3.6
    if unit == "L/h":
        return value * rho / 1000.0
    return value


def kg_h_to_flow(value_kg_h, unit, rho):
    if unit == "kg/h":
        return value_kg_h
    if unit == "m^3/s":
        return value_kg_h / (rho * 3600.0)
    if unit == "m^3/h":
        return value_kg_h / rho
    if unit == "L/s":
        return value_kg_h / (rho * 3.6)
    if unit == "L/h":
        return value_kg_h * 1000.0 / rho
    return value_kg_h


def water_row(load, flow_kg_h, dn_index, length, xi, rho, visc, rough_m,
              mode, control, rmax):
    """计算单段水管。

    mode: 'v' 计算流速、阻力；'d' 计算管径、阻力
    control: 'v' 控制流速；'r' 控制比摩阻（仅 mode='d' 时有效）
    返回 dict: dn_index, flow_kg_h, load_kw, v, re, r, dpy, xi, dyn, dpj, total
    """
    res = {
        "dn_index": dn_index, "flow_kg_h": flow_kg_h, "load_kw": load,
        "d": 0.0, "v": 0.0, "re": 0.0, "r": 0.0, "dpy": 0.0,
        "dyn": 0.0, "dpj": 0.0, "total": 0.0, "xi": xi,
    }

    def evaluate(idx):
        d = STEEL_DN[idx][1] / 1000.0
        area = math.pi * d * d / 4.0
        v = (flow_kg_h / 3600.0 / rho) / area if area > 0 else 0.0
        re, lam, r, dyn = hydraulic(d, rho, visc, v, rough_m)
        return d, v, re, r, dyn

    if mode == "d":
        chosen = None
        for i in range(len(STEEL_DN)):
            d, v, re, r, dyn = evaluate(i)
            if control == "r":
                if r <= rmax:
                    chosen = i
                    break
            else:
                if v <= STEEL_DN[i][3]:
                    chosen = i
                    break
        if chosen is None:
            chosen = len(STEEL_DN) - 1
        dn_index = chosen

    d, v, re, r, dyn = evaluate(dn_index)
    res.update({
        "dn_index": dn_index, "d": d, "v": v, "re": re, "r": r, "dyn": dyn,
        "dpy": r * length, "dpj": xi * dyn,
    })
    res["total"] = res["dpy"] + res["dpj"]
    return res


# ---------------- 风管 ----------------


def air_row(flow_m3_h, width_mm, height_mm, diameter_mm, length, xi,
            rho, visc, rough_m, coef, circular):
    d = diameter_mm / 1000.0 if circular else equivalent_diameter(width_mm, height_mm)
    area = (math.pi * d * d / 4.0) if circular else (width_mm / 1000.0) * (height_mm / 1000.0)
    q = flow_m3_h / 3600.0
    v = q / area if area > 0 else 0.0
    re, lam, r, dyn = hydraulic(d, rho, visc, v, rough_m)
    r *= coef
    dpy = r * length
    dpj = xi * dyn
    return {
        "d": d, "v": v, "re": re, "r": r, "dpy": dpy,
        "dyn": dyn, "dpj": dpj, "total": dpy + dpj,
    }
