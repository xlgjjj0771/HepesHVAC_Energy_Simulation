# -*- coding: utf-8 -*-
"""
湿空气热力学计算核心
公式体系:
  - 饱和水蒸气分压力: ASHRAE 公式 (水面上 0~200℃, 冰面上 <0℃)
  - 含湿量: d = 622·Pv/(P−Pv)  g/kg
  - 比焓:   h = 1.01t + 0.001d(2500 + 1.84t)  kJ/kg
  - 湿球温度: 热力学湿球方程迭代 (特征常数 2500-2.347Tw)
  - 密度:   理想气体混合, 干空气气体常数 0.2871 kPa·m³/(kg·K)
  - 显冷计算: 干空气比热 1.005, 水蒸气比热 1.8468 kJ/(kg·K)
"""
import math

# ---- 计算常数 ----
CP_AIR = 1.01        # kJ/(kg·K) 干空气定压比热 (焓公式用)
CP_VAPOR = 1.84      # kJ/(kg·K) 水蒸气定压比热
LATENT_0C = 2500.0   # kJ/kg     0℃ 水的汽化潜热
CP_WATER = 4.187     # kJ/(kg·K) 液态水比热 (湿球方程用)
WB_COEF = 2.347      #           湿球方程 2500-2.347·Tw
R_DRY = 0.2871       # kPa·m³/(kg·K) 干空气气体常数
R_VAP = 0.4615       # kPa·m³/(kg·K) 水蒸气气体常数
SENS_CP = 1.005      # kJ/(kg·K) 显冷计算干空气比热
SENS_CP_VAP = 1.8468  # kJ/(kg·K) 显冷计算水蒸气比热
ADP_RH = 0.95        # 机器露点近似: 表冷器出口相对湿度 95%

# 露点迭代边界 (-30 / 65 / 70)
_TD_LO, _TD_HI = -30.0, 65.0


def p_ws(t):
    """饱和水蒸气分压力 (kPa), t 为干球温度 ℃, ASHRAE 公式"""
    T = t + 273.15
    if t >= 0.0:
        c1, c2, c3, c4, c5, c6 = (-5800.2206, 1.3914993, -0.048640239,
                                  4.1764768e-5, -1.4452093e-8, 6.5459673)
        ln_p = c1 / T + c2 + c3 * T + c4 * T ** 2 + c5 * T ** 3 + c6 * math.log(T)
    else:
        c1, c2, c3, c4, c5, c6, c7 = (-5674.5359, 6.3925247, -0.009677843,
                                      6.22115701e-7, 2.0747825e-9,
                                      -9.484024e-13, 4.1635019)
        ln_p = (c1 / T + c2 + c3 * T + c4 * T ** 2 + c5 * T ** 3
                + c6 * T ** 4 + c7 * math.log(T))
    return math.exp(ln_p) / 1000.0


def w_from_pv(pv, p):
    """由水蒸气分压力求含湿量 (g/kg)"""
    return 622.0 * pv / (p - pv)


def pv_from_w(w, p):
    """由含湿量求水蒸气分压力 (kPa)"""
    return p * w / (622.0 + w)


def h_from(t, w):
    """比焓 (kJ/kg): h = 1.01t + 0.001d(2500+1.84t)"""
    return CP_AIR * t + 0.001 * w * (LATENT_0C + CP_VAPOR * t)


def w_from_h(h, t):
    """由比焓反求含湿量 (g/kg)"""
    return (h - CP_AIR * t) / (0.001 * (LATENT_0C + CP_VAPOR * t))


def dew_point(pv):
    """露点温度 (℃): 二分求解 p_ws(Td) = Pv"""
    lo, hi = _TD_LO, _TD_HI
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if p_ws(mid) < pv:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _w_of_wet_bulb(t, tw, p):
    """热力学湿球方程: 由 (t, Tw) 求含湿量 W"""
    pws = p_ws(tw)
    ws = 622.0 * pws / (p - pws)
    num = 0.001 * ws * (LATENT_0C - WB_COEF * tw) + CP_AIR * (tw - t)
    den = 0.001 * (LATENT_0C + CP_VAPOR * t) - 0.001 * CP_WATER * tw
    return num / den


def wet_bulb(t, w, p):
    """湿球温度 (℃): 二分求解, 定义域 [t-50, t]"""
    lo, hi = t - 50.0, t
    if _w_of_wet_bulb(t, hi, p) <= w:   # 已饱和或过饱和
        return t
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if _w_of_wet_bulb(t, mid, p) < w:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def apparatus_dew_point(pv):
    """机器露点 (℃): 表冷器出口状态近似为 φ=95% 的饱和温度"""
    return dew_point(pv / ADP_RH)


def density(pv, t, p):
    """湿空气密度 (kg/m³): 理想气体混合"""
    T = t + 273.15
    return (p - pv) / (R_DRY * T) + pv / (R_VAP * T)


def calc_state(t, p, known, value):
    """
    完整状态点计算: 已知干球温度 + 任意一个其余参数
    known ∈ {'湿球', '露点', '相对湿度', '含湿量', '比焓', '含湿量(直)'}
    返回 dict, 或抛出 ValueError
    """
    if p is None or not (10.0 < p < 200.0):
        raise ValueError("大气压力输入无效 (kPa)")
    if t is None or not (-60.0 < t < 100.0):
        raise ValueError("干球温度必须输入 (必填, ℃)")
    if value is None or not math.isfinite(value):
        raise ValueError("已知参数必须为有限数值")

    if known == '相对湿度':
        if not (0.0 <= value <= 100.0):
            raise ValueError("相对湿度应在 0~100 %")
        pv = value / 100.0 * p_ws(t)
    elif known == '露点温度':
        if value > t:
            raise ValueError("露点温度不能高于干球温度")
        pv = p_ws(value)
    elif known == '湿球温度':
        w = _w_of_wet_bulb(t, min(value, t), p)
        pv = pv_from_w(w, p)
    elif known == '比焓':
        w = w_from_h(value, t)
        pv = pv_from_w(w, p)
    elif known == '含湿量':
        if value < 0.0:
            raise ValueError("含湿量为负, 参数无效")
        w = value
        pv = pv_from_w(w, p)
    else:
        raise ValueError("未知参数类型: %s" % known)

    if pv >= p:
        raise ValueError("水蒸气分压力超过大气压力, 参数无效")

    w = w_from_pv(pv, p)
    if w < 0.0:
        raise ValueError("含湿量为负, 参数无效")

    return {
        '干球温度': t,
        '大气压力': p,
        '含湿量': w,                                    # g/kg
        '比焓': h_from(t, w),                           # kJ/kg
        '相对湿度': min(100.0, pv / p_ws(t) * 100.0),    # %
        '露点温度': dew_point(pv),                      # ℃
        '湿球温度': wet_bulb(t, w, p),                  # ℃
        '机器露点': apparatus_dew_point(pv),            # ℃
        '密度': density(pv, t, p),                      # kg/m³
        '水蒸气分压力': pv,                             # kPa
    }


def calc_cooling(state_in, state_out, air_volume):
    """
    表冷器冷量计算
    state_in/state_out: calc_state() 结果; air_volume: 风量 m³/h
    返回 dict: 全制冷量/显冷量/潜冷量 (kW), 除(加)湿量 (kg/h)
    """
    if air_volume is None or air_volume <= 0:
        raise ValueError("风量必须大于 0 (m³/h)")
    t1, w1, h1 = state_in['干球温度'], state_in['含湿量'], state_in['比焓']
    t2, w2, h2 = state_out['干球温度'], state_out['含湿量'], state_out['比焓']

    rho1 = state_in['密度']
    total = air_volume * rho1              # 湿空气质量流量 kg/h
    g_dry = total / (1.0 + w1 / 1000.0)    # 干空气质量流量 kg/h

    q_total = g_dry * (h1 - h2) / 3600.0                                   # kW
    q_sens = g_dry * (SENS_CP + 0.001 * w1 * SENS_CP_VAP) * (t1 - t2) / 3600.0
    q_latent = q_total - q_sens
    moisture = g_dry * (w1 - w2) / 1000.0                                  # kg/h
    return {
        '全制冷量': q_total,
        '显冷量': q_sens,
        '潜冷量': q_latent,
        '除湿量': moisture,   # 正=除湿, 负=加湿
        '干空气流量': g_dry,  # kg/h
    }


def calc_mix(state_new, state_room, fresh_pct):
    """
    新风/回风混合点计算
    fresh_pct: 新风百分比 % (按干空气质量)
    返回混合点状态 dict
    """
    if not (0.0 <= fresh_pct <= 100.0):
        raise ValueError("新风比应在 0~100 %")
    g1 = fresh_pct / 100.0     # 新风
    g2 = 1.0 - g1              # 回风(室内)
    w3 = g1 * state_new['含湿量'] + g2 * state_room['含湿量']
    h3 = g1 * state_new['比焓'] + g2 * state_room['比焓']
    t3 = (h3 - 0.001 * w3 * LATENT_0C) / (CP_AIR + 0.001 * w3 * CP_VAPOR)
    p = state_new['大气压力']
    pv = pv_from_w(w3, p)
    return {
        '干球温度': t3,
        '大气压力': p,
        '含湿量': w3,
        '比焓': h3,
        '相对湿度': min(100.0, pv / p_ws(t3) * 100.0),
        '露点温度': dew_point(pv),
        '湿球温度': wet_bulb(t3, w3, p),
        '机器露点': apparatus_dew_point(pv),
        '密度': density(pv, t3, p),
        '水蒸气分压力': pv,
    }
