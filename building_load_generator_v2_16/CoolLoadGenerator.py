#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""使用附件中的天气数据库和负荷系数表生成电脑当前年份的逐时建筑冷负荷。

Windows 运行：
    python -m pip install openpyxl
    python CoolLoadGenerator.py

把 weather_database.db 和 coefficients.xlsx 放在本脚本同一文件夹，
或同一文件夹的 upload 子文件夹；找不到文件时 GUI 会提示选择。
气象数据无年份，须覆盖电脑当前年份的全部小时；周一至周五为工作日，
周六与周日为非工作日，不按法定节假日或调休另行调整。
仅输出 CSV；前 7 列沿用《负荷分析表》，H～L 列为五项冷负荷，M 列为开机负荷；热负荷列留空。
无图形界面的试算：
    python CoolLoadGenerator.py --no-gui --province 广西 --city 南宁 \
        --building 展览会场 --temp 26 --rh 50 --area 10000 --unit-load 200 --dry-run

这个模型生成空调测试曲线，不是建筑热工逐时模拟。原始太阳辐射被当作日照
代理值；没有朝向、遮阳、传热系数、通风量及室内设备等输入，
无法把输出解释为实测值或真实设计负荷。同一自然日内室外逐时干球温度
须至少连续 4 小时严格高于（室内设计干球温度-2℃），该日才按公式计算冷负荷，否则全天负荷为零。
该温度判据适用于全年每个自然日。
焓系数由室内外焓差计算；气压由 city_summary 海拔按标准大气估计。
"""

from __future__ import annotations

import argparse
import calendar
import csv
from datetime import date, datetime, timedelta
import math
from pathlib import Path
import sqlite3
import sys


YEAR = date.today().year
HOURS_IN_YEAR = (date(YEAR + 1, 1, 1) - date(YEAR, 1, 1)).days * 24
VERSION = "2.20"
GUI_DEFAULT_DATE_RANGE = ((4, 1), (10, 31))
GUI_DEFAULT_HOURS = (8, 18)
GUI_DEFAULT_WEEKEND_OFF = True
ROOT = Path(__file__).resolve().parent
DB_NAME = "weather_database.db"
BOOK_NAME = "coefficients.xlsx"

ANALYSIS_HEADERS = [
    "月(Month)", "日(Day)", "时(Hour)", "冷负荷(kW)(CoolingLoad)",
    "热负荷(kW)(HeatingLoad)", "逐时干球温度(℃)(DryBulb)",
    "逐时湿球温度(℃)(WetBulb)",
    "围护结构负荷(kW)(EnvelopeLoad)",
    "太阳得热负荷(kW)(SolarGainLoad)",
    "人员负荷(kW)(OccupantLoad)",
    "新风负荷(kW)(OutdoorAirLoad)",
    "其他负荷(kW)(OtherLoad)",
    "开机负荷(kW)(StartupLoad)",
]


def find_input(name: str) -> Path | None:
    for candidate in (ROOT / name, ROOT / "upload" / name,
                      ROOT.parent / "upload" / name):
        if candidate.is_file():
            return candidate
    return None


def provinces_and_cities(db_path: Path) -> dict[str, list[str]]:
    with sqlite3.connect(db_path) as con:
        rows = con.execute('SELECT "省份(Province)", "城市(City)" '
                           'FROM city_summary WHERE "数据完整性(DataComplete)"=? '
                           'ORDER BY 1, 2', ("是",)).fetchall()
    if not rows:
        raise ValueError("天气数据库 city_summary 没有标记为完整的城市")
    result: dict[str, list[str]] = {}
    for province, city in rows:
        result.setdefault(str(province), []).append(str(city))
    return result


def building_types(book_path: Path) -> list[str]:
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl。请运行：python -m pip install openpyxl") from exc
    wb = openpyxl.load_workbook(book_path, read_only=True, data_only=True)
    try:
        types = sorted({str(row[1]) for row in wb["负荷构成"].iter_rows(
            min_row=2, values_only=True) if row[1]})
        if not types:
            raise ValueError("负荷构成表中没有建筑类型")
        return types
    finally:
        wb.close()


def read_building_coefficients(book_path: Path, building: str):
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl。请运行：python -m pip install openpyxl") from exc
    wb = openpyxl.load_workbook(book_path, read_only=True, data_only=True)
    try:
        expected = {"负荷构成", "系数"}
        if not expected.issubset(wb.sheetnames):
            raise ValueError(f"系数表缺少工作表：{sorted(expected - set(wb.sheetnames))}")
        composition = {}
        building_id = None
        for row in wb["负荷构成"].iter_rows(min_row=2, values_only=True):
            if row[1] == building:
                if building_id is not None and building_id != row[0]:
                    raise ValueError(f"{building}对应多个建筑编号")
                building_id = row[0]
                code = str(row[2]); fraction = float(row[4]) / 100
                if code in composition:
                    raise ValueError(f"负荷构成重复：{code}")
                composition[code] = fraction
        if set(composition) != {"Q1", "Q2", "Q3", "Q4", "Q5"}:
            raise ValueError(f"{building}负荷构成必须有 Q1～Q5")
        if any(x < 0 for x in composition.values()) or not math.isclose(
                sum(composition.values()), 1.0, abs_tol=1e-9):
            raise ValueError(f"{building}负荷占比必须非负，且总和等于 100%")
        people: dict[str, dict[int, float]] = {"工作日": {}, "非工作日": {}}
        hours: dict[str, dict[int, float]] = {"工作日": {}, "非工作日": {}}
        for row in wb["系数"].iter_rows(min_row=2, values_only=True):
            if row[0] == building_id:
                if row[1] != building or row[2] not in ("工作日", "非工作日(节假日)"):
                    raise ValueError(f"{building}的系数表建筑名称或日类型无效")
                kind = "工作日" if row[2] == "工作日" else "非工作日"
                hour_cell = row[3]
                if isinstance(hour_cell, str):
                    start, end = hour_cell.split("~")
                    hour = int(start.split(":")[0])
                    if (not 0 <= hour <= 23 or start != f"{hour:02d}:00"
                            or end != f"{(hour + 1) % 24:02d}:00"):
                        raise ValueError(f"{building}系数时间段无效：{hour_cell}")
                else:
                    hour = int(hour_cell)
                value, hour_value = float(row[4]) / 100, float(row[6]) / 100
                if hour in people[kind]:
                    raise ValueError(f"重复的{kind}系数：{hour}时")
                people[kind][hour] = value
                hours[kind][hour] = hour_value
        if any(set(v) != set(range(24)) for v in (*people.values(), *hours.values())):
            raise ValueError(f"{building}小时系数与两种人员系数都必须覆盖 0～23 时")
        if any(not math.isfinite(x) or not 0 <= x <= 1
               for values in (*people.values(), *hours.values()) for x in values.values()):
            raise ValueError("人员/小时系数必须为 0～100% 的有限值")
        return composition, people, hours
    finally:
        wb.close()


def load_weather(db_path: Path, province: str, city: str):
    query = ('SELECT "小时序号(HourIndex)", "月(Month)", "日(Day)", '
             '"时(Hour)", "干球温度(℃)(DryBulb)", '
             '"湿球温度(℃)(WetBulb)", "太阳辐射(W/㎡)(Solar)" '
             'FROM temperature_hourly WHERE "省份(Province)"=? '
             'AND "城市(City)"=? ORDER BY CAST("小时序号(HourIndex)" AS INTEGER)')
    with sqlite3.connect(db_path) as con:
        data = con.execute(query, (province, city)).fetchall()
    fill_feb29 = calendar.isleap(YEAR) and len(data) == 8760
    if len(data) != HOURS_IN_YEAR and not fill_feb29:
        raise ValueError(f"{province}-{city} 气象记录 {len(data)} 条；{YEAR} 年要求 "
                         f"{HOURS_IN_YEAR} 条（闰年也可使用 8760 条平年数据，复制 2 月 28 日）")
    source_start = datetime(2025 if fill_feb29 else YEAR, 1, 1)
    result = []
    clips = 0
    for i, row in enumerate(data):
        hour_index, month, day, hour = map(int, row[:4])
        source_stamp = source_start + timedelta(hours=i)
        if (hour_index, month, day, hour) != (
                i, source_stamp.month, source_stamp.day, source_stamp.hour):
            raise ValueError(f"{province}-{city} 第 {i + 1} 条气象时间/序号异常")
        stamp = datetime(YEAR, month, day, hour)
        try:
            t, tw, solar = map(float, row[4:])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{province}-{city} 第 {i + 1} 条气象值缺失或非数值") from exc
        if not all(map(math.isfinite, (t, tw, solar))) or solar < 0:
            raise ValueError(f"第 {i + 1} 条气象值无效")
        clipped = tw > t
        clips += clipped
        if fill_feb29 and (month, day, hour) == (3, 1, 0):
            feb28 = result[-24:]
            if len(feb28) != 24 or feb28[0][0] != datetime(YEAR, 2, 28):
                raise ValueError("无法从气象记录复制 2 月 28 日的 24 小时数据")
            result.extend((old_stamp + timedelta(days=1), old_t, old_tw,
                           old_used_tw, old_solar, old_clipped)
                          for old_stamp, old_t, old_tw, old_used_tw, old_solar, old_clipped in feb28)
            clips += sum(old[5] for old in feb28)
        result.append((stamp, t, tw, min(tw, t), solar, clipped))
    if len(result) != HOURS_IN_YEAR:
        raise AssertionError("补齐后的逐时气象记录数异常")
    return result, clips


def city_pressure(db_path: Path, province: str, city: str):
    with sqlite3.connect(db_path) as con:
        row = con.execute('SELECT "海拔(m)(Elevation)" FROM city_summary '
                          'WHERE "省份(Province)"=? AND "城市(City)"=?',
                          (province, city)).fetchone()
    if row is None or row[0] is None:
        raise ValueError(f"{province}-{city} 未提供海拔，请使用 weather_database.db")
    altitude = float(row[0])
    if not math.isfinite(altitude) or not -500 <= altitude <= 11000:
        raise ValueError(f"{province}-{city} 海拔数值无效")
    pressure = 101325 * (1 - 2.25577e-5 * altitude) ** 5.2559
    return altitude, pressure


def saturation_vapor_pressure(t: float) -> float:
    """ASHRAE 冰面/水面饱和水蒸气压，Pa。"""
    kelvin = t + 273.15
    if t <= 0.01:
        log_p = (-5674.5359 / kelvin + 6.3925247 - 0.009677843 * kelvin
                 + 6.2215701e-7 * kelvin ** 2 + 2.0747825e-9 * kelvin ** 3
                 - 9.484024e-13 * kelvin ** 4 + 4.1635019 * math.log(kelvin))
    else:
        log_p = (-5800.2206 / kelvin + 1.3914993 - 0.048640239 * kelvin
                 + 4.1764768e-5 * kelvin ** 2 - 1.4452093e-8 * kelvin ** 3
                 + 6.5459673 * math.log(kelvin))
    return math.exp(log_p)


def air_enthalpy(t: float, pressure: float, *, wet_bulb: float | None = None,
                 rh_percent: float | None = None) -> float:
    """干球+湿球，或干球+相对湿度的焓值，kJ/kg 干空气。"""
    if wet_bulb is not None:
        tw = min(t, wet_bulb)
        vapor = saturation_vapor_pressure(tw)
        ws = 0.621945 * vapor / (pressure - vapor)
        if tw >= 0:
            w = ((2501 - 2.326 * tw) * ws - 1.006 * (t - tw)) / (
                2501 + 1.86 * t - 4.186 * tw)
        else:
            w = ((2830 - 0.24 * tw) * ws - 1.006 * (t - tw)) / (
                2830 + 1.86 * t - 2.1 * tw)
        w = max(0.0, w)
    else:
        vapor = saturation_vapor_pressure(t) * rh_percent / 100
        w = 0.621945 * vapor / (pressure - vapor)
    return 1.006 * t + w * (2501 + 1.86 * t)


def is_workday(day: date) -> bool:
    return day.weekday() < 5


def qualifying_days(weather, indoor_t: float) -> set[date]:
    """同一自然日连续至少 4 个整点干球温度严格高于（室内设计温度-2℃）。"""
    threshold = indoor_t - 2.0
    qualified: set[date] = set()
    seen: set[date] = set()
    current_day = None
    streak = 0
    for stamp, dry, *_ in weather:
        day = stamp.date()
        seen.add(day)
        if day != current_day:
            current_day, streak = day, 0
        streak = streak + 1 if dry > threshold else 0
        if streak >= 4:
            qualified.add(day)
    if len(seen) != HOURS_IN_YEAR // 24:
        raise ValueError("气象数据日数异常")
    return qualified


def is_on_hour(hour: int, start: int | None, end: int | None) -> bool:
    """开机时刻含、关机时刻不含；相同时刻表示全天连续开机。"""
    if start is None:
        return True
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def build_rows(db_path: Path, book_path: Path, province: str, city: str,
               indoor_t: float, indoor_rh: float, peak_kw: float,
               building: str = "展览会场", start_day: date | None = None,
               end_day: date | None = None, operating_start: int | None = None,
               operating_end: int | None = None, weekend_off: bool = False):
    start_day = start_day or date(YEAR, 1, 1)
    end_day = end_day or date(YEAR, 12, 31)
    if (start_day.year != YEAR or end_day.year != YEAR
            or start_day > end_day):
        raise ValueError(f"起止日期必须位于 {YEAR} 年，且开始日不得晚于结束日")
    if (not all(map(math.isfinite, (indoor_t, indoor_rh, peak_kw)))
            or not (15 <= indoor_t <= 35 and 10 <= indoor_rh <= 90 and peak_kw > 0)):
        raise ValueError("设计温度须为 15～35℃，相对湿度为 10～90%，峰值须大于 0 kW")
    if ((operating_start is None) != (operating_end is None)
            or any(not isinstance(value, int) or not 0 <= value <= 23
                   for value in (operating_start, operating_end) if value is not None)):
        raise ValueError("开机与关机小时必须同时指定，且均为 0～23")
    if city not in provinces_and_cities(db_path).get(province, []):
        raise ValueError(f"{province}-{city} 不在天气库的完整城市清单中；请检查城市和数据库的完整性标记")
    comp, people, hours = read_building_coefficients(book_path, building)
    weather, _ = load_weather(db_path, province, city)
    altitude, pressure = city_pressure(db_path, province, city)
    indoor_h = air_enthalpy(indoor_t, pressure, rh_percent=indoor_rh)
    qualified = qualifying_days(weather, indoor_t)
    outdoor_h = [air_enthalpy(dry, pressure, wet_bulb=used_tw)
                 for stamp, dry, raw_tw, used_tw, solar, clipped in weather]
    max_delta_h = max(0.0, *(h - indoor_h for h in outdoor_h))
    max_delta_t = max(0.0, *(row[1] - indoor_t for row in weather))
    max_solar = max(row[4] for row in weather)
    q_v, q_e, q_s, q_p, q_o = (peak_kw * comp[f"Q{i}"] for i in range(1, 6))

    raw_rows = []
    for (stamp, dry, raw_tw, used_tw, solar, clipped), h in zip(weather, outdoor_h):
        d = stamp.date()
        kind = "工作日" if is_workday(d) else "非工作日"
        kh = hours[kind][stamp.hour]
        he = max(0.0, h - indoor_h) / max_delta_h if max_delta_h else 0.0
        td = max(0.0, dry - indoor_t) / max_delta_t if max_delta_t else 0.0
        sr = solar / max_solar if max_solar else 0.0
        pf = people[kind][stamp.hour]
        running = (d in qualified and (not weekend_off or is_workday(d))
                   and is_on_hour(stamp.hour, operating_start, operating_end))
        if running:
            # 五项依次为 Q1 新风、Q2 围护、Q3 太阳、Q4 人员、Q5 其他。
            parts = (q_v * he * pf, q_e * td, q_s * sr,
                     q_p * pf, q_o * kh)
        else:
            parts = (0.0,) * 5
        startup_candidate = (max(0.0, peak_kw / 50 * 1000 * 4.183 *
                                 (raw_tw - 7) / 3600)
                             if (operating_start is not None
                                 and operating_start != operating_end
                                 and stamp.hour == operating_start
                                 and running) else 0.0)
        raw_rows.append((stamp, dry, raw_tw, solar, h, he, td, sr, pf, kh,
                         parts, startup_candidate))
    fmax = max(sum(r[-2]) for r in raw_rows)
    scale = peak_kw / fmax if fmax > 0 else 0.0
    annual_rows = []
    for stamp, dry, raw_tw, solar, h, he, td, sr, pf, kh, parts, candidate in raw_rows:
        base_total = round(sum(parts) * scale, 2)
        startup = round(min(candidate, max(0.0, round(peak_kw, 2) - base_total)), 2)
        total = round(base_total + startup, 2)
        # 按累计值差分分配分位尾差，五项合计等于增项前的时段负荷。
        cumulative = 0.0
        previous = 0.0
        values = []
        for part in parts:
            cumulative += part * scale
            current = round(cumulative, 2)
            values.append(round(current - previous, 2))
            previous = current
        annual_rows.append({"stamp": stamp, "dry": dry, "wet": raw_tw,
                       "solar": solar, "enthalpy": h, "enthalpy_factor": he,
                       "dry_factor": td, "radiation_factor": sr,
                       "personnel_factor": pf, "hour_factor": kh,
                       "parts": values, "startup": startup,
                       "base_cooling": base_total, "cooling": total})
    if len(annual_rows) != HOURS_IN_YEAR:
        raise AssertionError(f"全年逐时计算必须恰好得到 {HOURS_IN_YEAR} 条记录")
    if round(max(r["cooling"] for r in annual_rows), 2) != (round(peak_kw, 2) if fmax > 0 else 0):
        raise AssertionError("全年设计峰值校验失败")
    result = [r for r in annual_rows if start_day <= r["stamp"].date() <= end_day]
    totals = [r["cooling"] for r in result]
    base_totals = [r["base_cooling"] for r in result]
    if len(result) != 24 * ((end_day - start_day).days + 1):
        raise AssertionError("输出条数校验失败")
    if any(abs(sum(r["parts"]) - r["base_cooling"]) > 0.001
           or abs(r["base_cooling"] + r["startup"] - r["cooling"]) > 0.001
           or r["cooling"] > round(peak_kw, 2)
           for r in result):
        raise AssertionError("五项、开机增项或设计峰值校验失败")
    if any(r["cooling"] != 0 for r in result
           if r["stamp"].date() not in qualified):
        raise AssertionError("未满足连续 4 小时干球判据的日期仍有冷负荷")
    if any(r["cooling"] != 0 for r in result
           if not is_on_hour(r["stamp"].hour, operating_start, operating_end)):
        raise AssertionError("关机时段仍有冷负荷")
    if weekend_off and any(r["cooling"] != 0 for r in result
                           if not is_workday(r["stamp"].date())):
        raise AssertionError("周末关机时段仍有冷负荷")
    qualified_in_range = sum(start_day <= day <= end_day for day in qualified)
    summary = {
        "起始日": start_day.isoformat(), "结束日": end_day.isoformat(),
        "记录数": len(result), "五项基础负荷区间峰值(kW)": max(base_totals),
        "含开机增项的区间峰值(kW)": max(totals),
        "峰值时刻": (result[totals.index(max(totals))]["stamp"].strftime("%Y-%m-%d %H:%M")
                 if max(totals) > 0 else "无正负荷"),
        "零负荷时数(h)": sum(v == 0 for v in totals),
        "开机附加负荷时数(h)": sum(r["startup"] > 0 for r in result),
        "最大开机附加负荷(kW)": max(r["startup"] for r in result),
        "未满足连续4小时判据天数(d)": (end_day - start_day).days + 1 - qualified_in_range,
        "连续判据小时数(h)": 4,
        "干球判据(℃)": round(indoor_t - 2.0, 2),
        "五项基础负荷区间冷量(kWh)": round(sum(base_totals), 2),
        "含开机增项的区间冷量(kWh)": round(sum(totals), 2),
        "湿球超过干球的修正时数(h)": sum(row[5] for row in weather
                                              if start_day <= row[0].date() <= end_day),
        "城市海拔(m)": altitude,
        "标准大气压(kPa)": round(pressure / 1000, 3),
        "室内设计焓值(kJ/kg干空气)": round(indoor_h, 2),
        "干球温差归一化分母(℃)": round(max_delta_t, 2),
        "焓差归一化分母(kJ/kg干空气)": round(max_delta_h, 2),
        "太阳辐射归一化分母(W/m²)": max_solar,
        "全年峰值标定系数": round(scale, 6),
    }
    return result, summary


def completion_info(summary) -> str:
    """完成对话框仅展示室内设计焓值及其之前的摘要。"""
    shown = []
    for key, value in summary.items():
        shown.append(f"{key}：{value}")
        if key == "室内设计焓值(kJ/kg干空气)":
            break
    return "\n".join(shown)


def write_analysis_csv(path: Path, rows):
    """D 为五项与开机增项的合计，H～L 为原五项负荷，M 为开机增项。"""
    if path.suffix.lower() != ".csv":
        raise ValueError("输出路径必须以 .csv 结尾")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(ANALYSIS_HEADERS)
        for row in rows:
            stamp = row["stamp"]
            month, day, hour = stamp.month, stamp.day, stamp.hour
            cooling, dry, wet = row["cooling"], row["dry"], row["wet"]
            fresh, envelope, solar_gain, people, other = row["parts"]
            writer.writerow([month, day, hour, f"{cooling:.2f}", "",
                             f"{dry:.2f}", f"{wet:.2f}",
                             f"{envelope:.2f}", f"{solar_gain:.2f}",
                             f"{people:.2f}", f"{fresh:.2f}", f"{other:.2f}",
                             f'{row["startup"]:.2f}'])
    return path


def design_peak_kw(area_m2: float, unit_w_m2: float) -> float:
    if (not math.isfinite(area_m2) or not math.isfinite(unit_w_m2)
            or area_m2 <= 0 or unit_w_m2 <= 0):
        raise ValueError("建筑面积和单位面积冷负荷均须为大于零的有限数值")
    peak_kw = area_m2 * unit_w_m2 / 1000
    if not math.isfinite(peak_kw):
        raise ValueError("面积与单位面积冷负荷换算后的峰值超出数值范围")
    return peak_kw


def gui_main():
    import tkinter as tk
    from tkinter import filedialog, ttk

    if not getattr(sys, "frozen", False):
        sys.path.append(str(Path(__file__).resolve().parents[1]))
    from app.ui.localization import chinese_message, tk_notice
    from app.ui.tk_task import export_file_task

    root = tk.Tk()
    root.withdraw()

    def center(window, width, height):
        x = (window.winfo_screenwidth() - width) // 2
        y = (window.winfo_screenheight() - height) // 2
        window.geometry(f"{width}x{height}+{x}+{y}")

    inputs = (
        ("室内设计干球温度（℃）", "26"),
        ("室内设计相对湿度（%）", "50"),
        ("建筑面积（m²）", "10000"),
        ("单位面积冷负荷（W/m²）", "200"),
    )
    def show_parameters(initial_values):
        dialog = tk.Toplevel(root)
        dialog.title("建筑设计参数")
        dialog.resizable(False, False)
        center(dialog, 390, 245)
        panel = ttk.Frame(dialog, padding=18)
        panel.pack(fill="both", expand=True)
        entries = []
        for i, ((label, _), initial) in enumerate(zip(inputs, initial_values)):
            ttk.Label(panel, text=label).grid(row=i, column=0, sticky="w", pady=5)
            entry = ttk.Entry(panel, width=22)
            entry.insert(0, initial)
            entry.grid(row=i, column=1, padx=(12, 0), pady=5)
            entries.append(entry)
        parameters = []

        def next_step(_event=None):
            try:
                temp, rh, area, unit_load = (float(entry.get()) for entry in entries)
                if not (15 <= temp <= 35 and 10 <= rh <= 90):
                    raise ValueError("设计温度须为 15～35℃，相对湿度须为 10～90%")
                peak_kw = design_peak_kw(area, unit_load)
            except ValueError as exc:
                tk_notice(dialog, "输入错误", chinese_message(exc))
                return
            parameters.extend((temp, rh, area, unit_load, peak_kw))
            dialog.destroy()

        ttk.Button(panel, text="下一步", command=next_step).grid(
            row=len(inputs), column=0, columnspan=2, pady=(12, 0))
        dialog.bind("<Return>", next_step)
        entries[0].focus_set()
        dialog.wait_visibility()
        dialog.grab_set()
        root.wait_window(dialog)
        return tuple(parameters) if parameters else None

    initial_values = [value for _, value in inputs]
    parameters = show_parameters(initial_values)
    if parameters is None:
        root.destroy(); return
    temp, rh, area, unit_load, peak_kw = parameters
    db_path = find_input(DB_NAME)
    book_path = find_input(BOOK_NAME)
    if db_path is None:
        selected = filedialog.askopenfilename(parent=root, title="选择全国天气数据库",
                                              filetypes=[("SQLite 数据库", "*.db")])
        if not selected:
            root.destroy(); return
        db_path = Path(selected)
    if book_path is None:
        selected = filedialog.askopenfilename(parent=root, title="选择 coefficients.xlsx 系数表",
                                              filetypes=[("Excel 文件", "*.xlsx")])
        if not selected:
            root.destroy(); return
        book_path = Path(selected)
    try:
        city_map = provinces_and_cities(db_path)
    except Exception as exc:
        tk_notice(root, "数据文件错误", chinese_message(exc))
        root.destroy(); return
    try:
        types = building_types(book_path)
    except Exception as exc:
        tk_notice(root, "系数表错误", chinese_message(exc))
        root.destroy(); return
    root.title(f"{YEAR} 年建筑冷负荷生成器 V{VERSION}")
    center(root, 730, 320)
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    design_label = ttk.Label(frame, text=f"室内设计：{temp:.2f}℃ / {rh:.2f}%   年份：{YEAR}")
    design_label.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))
    ttk.Label(frame, text="建筑类型").grid(row=1, column=0, sticky="w", pady=5)
    ttk.Label(frame, text="省份").grid(row=2, column=0, sticky="w", pady=5)
    ttk.Label(frame, text="城市").grid(row=3, column=0, sticky="w", pady=5)
    ttk.Label(frame, text="生成日期范围").grid(row=4, column=0, sticky="w", pady=5)
    peak_label = ttk.Label(frame, text=f"峰值：{area:g} m² × {unit_load:g} W/m² ÷ 1000 = {peak_kw:.2f} kW")
    peak_label.grid(row=5, column=0, columnspan=2, sticky="w", pady=5)

    def tinted_color(color, transparency=0.7):
        """Tk 按钮无独立 alpha：将按钮色按透明度与窗口背景混合。"""
        source = root.winfo_rgb(color)
        backdrop = root.winfo_rgb(root.cget("bg"))
        channels = (round(((1 - transparency) * a + transparency * b) / 257)
                    for a, b in zip(source, backdrop))
        return "#" + "".join(f"{channel:02x}" for channel in channels)

    calendar_red = tinted_color("#e57373")
    calendar_green = tinted_color("#81c784")
    operation_purple = tinted_color("#b39ddb")
    generate_blue = tinted_color("#64b5f6")
    selected_building = tk.StringVar(value="展览会场" if "展览会场" in types else types[0])
    selected_province = tk.StringVar(value="广西" if "广西" in city_map else sorted(city_map)[0])
    selected_city = tk.StringVar()
    start, end = GUI_DEFAULT_DATE_RANGE
    selected_start = tk.StringVar(value=date(YEAR, *start).isoformat())
    selected_end = tk.StringVar(value=date(YEAR, *end).isoformat())
    operating_hours = [GUI_DEFAULT_HOURS]
    weekend_closed = [GUI_DEFAULT_WEEKEND_OFF]

    def operation_text(hours, weekend_off):
        first, last = hours or (None, None)
        if first is None or first == last:
            text = "全天24h"
        else:
            text = f"{first:02d}开～{last:02d}关" + ("跨日" if first > last else "")
        return text + ("；周末关机" if weekend_off else "")

    operation_status = tk.StringVar(value=operation_text(operating_hours[0], weekend_closed[0]))
    building_menu = ttk.Combobox(frame, textvariable=selected_building,
                                 values=types, state="readonly", width=36)
    province_menu = ttk.Combobox(frame, textvariable=selected_province,
                                 values=sorted(city_map), state="readonly", width=36)
    city_menu = ttk.Combobox(frame, textvariable=selected_city, state="readonly", width=36)
    building_menu.grid(row=1, column=1, sticky="ew", padx=10)
    province_menu.grid(row=2, column=1, sticky="ew", padx=10)
    city_menu.grid(row=3, column=1, sticky="ew", padx=10)
    range_panel = ttk.Frame(frame)
    range_panel.grid(row=4, column=1, sticky="w", padx=10)
    ttk.Label(range_panel, textvariable=selected_start).pack(side="left")
    ttk.Label(range_panel, text="  至  ").pack(side="left")
    ttk.Label(range_panel, textvariable=selected_end).pack(side="left")

    def update_cities(_event=None):
        names = city_map[selected_province.get()]
        city_menu["values"] = names
        selected_city.set("南宁" if "南宁" in names else names[0])

    update_cities()
    province_menu.bind("<<ComboboxSelected>>", update_cities)

    def choose_range():
        picker = tk.Toplevel(root)
        picker.title("日历：依次点选开始日、结束日（均包含）")
        picker.resizable(False, False)
        center(picker, 350, 340)
        first = date.fromisoformat(selected_start.get())
        last = date.fromisoformat(selected_end.get())
        current_month = first.month
        panel = ttk.Frame(picker, padding=12)
        panel.pack(fill="both", expand=True)
        navigation = ttk.Frame(panel)
        navigation.pack()
        month_label = ttk.Label(navigation, width=15, anchor="center")
        grid = ttk.Frame(panel)
        grid.pack(pady=10)
        status = ttk.Label(panel, text=f"开始日：{first}   结束日：{last}")
        status.pack(pady=5)

        def draw():
            month_label.config(text=f"{YEAR} 年 {current_month} 月")
            prev_button.config(state="normal" if current_month > 1 else "disabled")
            next_button.config(state="normal" if current_month < 12 else "disabled")
            for child in grid.winfo_children():
                child.destroy()
            for column, heading in enumerate(("一", "二", "三", "四", "五", "六", "日")):
                ttk.Label(grid, text=heading, width=5, anchor="center").grid(row=0, column=column)
            for week_no, week in enumerate(calendar.monthcalendar(YEAR, current_month), 1):
                for column, number in enumerate(week):
                    if number:
                        chosen = date(YEAR, current_month, number)
                        selected = chosen == first or chosen == last
                        between = first is not None and last is not None and first < chosen < last
                        button = tk.Button(grid, text=str(number), width=4,
                                           bg="#86baf2" if selected else ("#dcecff" if between else picker.cget("bg")),
                                           command=lambda day=chosen: pick(day))
                        button.grid(row=week_no, column=column, padx=1, pady=1)

        def pick(chosen):
            nonlocal first, last
            if first is None or last is not None or chosen < first:
                first, last = chosen, None
            else:
                last = chosen
            status.config(text=(f"开始日：{first}   结束日：{last}"
                                if last else f"开始日：{first}；请点选结束日"))
            draw()

        def change_month(step):
            nonlocal current_month
            current_month += step
            draw()

        prev_button = ttk.Button(navigation, text="◀", width=4,
                                 command=lambda: change_month(-1))
        prev_button.pack(side="left")
        month_label.pack(side="left", padx=5)
        next_button = ttk.Button(navigation, text="▶", width=4,
                                 command=lambda: change_month(1))
        next_button.pack(side="left")

        def accept():
            if first is None or last is None:
                tk_notice(picker, "日期未选完", "请依次点选开始日和结束日，同一天请点选两次。")
                return
            selected_start.set(first.isoformat())
            selected_end.set(last.isoformat())
            calendar_button.config(bg=calendar_green, activebackground=calendar_green)
            picker.destroy()

        ttk.Button(panel, text="确定日期范围", command=accept).pack(pady=6)
        draw()
        picker.wait_visibility()
        picker.grab_set()
        root.wait_window(picker)

    calendar_button = tk.Button(range_panel, text="日历选择", command=choose_range,
                                bg=calendar_red, activebackground=calendar_red)
    calendar_button.pack(side="left", padx=(10, 0))

    def choose_operation():
        picker = tk.Toplevel(root)
        picker.title("点选每日开机时间和关机时间（关机时刻停止）")
        picker.resizable(False, False)
        center(picker, 460, 350)
        current = operating_hours[0]
        first, last = current if current is not None else (None, None)
        weekend_selected = weekend_closed[0]
        panel = ttk.Frame(picker, padding=15)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="先点开机时刻，再点关机时刻；支持跨午夜，相同时刻为全天连续开机。").pack(pady=(0, 8))
        hours_grid = ttk.Frame(panel)
        hours_grid.pack()
        status = ttk.Label(panel, text="全天24h" if current is None else
                           f"开机 {first:02d}:00；关机 {last:02d}:00")
        status.pack(pady=8)
        weekend_status = ttk.Label(panel)
        weekend_status.pack()

        def update_weekend_status():
            weekend_status.config(text="周末关机：已选" if weekend_selected else "周末关机：未选")
            color = calendar_red if weekend_selected else calendar_green
            weekend_button.config(bg=color, activebackground=color)

        def redraw():
            for child in hours_grid.winfo_children():
                child.destroy()
            for hour in range(24):
                chosen = hour == first or hour == last
                between = (first is not None and last is not None and
                           is_on_hour(hour, first, last))
                button = tk.Button(hours_grid, text=f"{hour:02d}:00", width=6,
                                   bg=(calendar_green if chosen else
                                       tinted_color("#b5e8b7") if between else picker.cget("bg")),
                                   command=lambda h=hour: pick(h))
                button.grid(row=hour // 6, column=hour % 6, padx=2, pady=2)

        def pick(hour):
            nonlocal first, last
            if first is None or last is not None:
                first, last = hour, None
            else:
                last = hour
            status.config(text=(f"开机：{first:02d}:00；请点关机时刻"
                                if last is None else
                                f"开机 {first:02d}:00；关机 {last:02d}:00"
                                + ("（跨午夜）" if first > last else "")))
            redraw()

        def accept():
            if (first is None) != (last is None):
                tk_notice(picker, "时段未选完", "请依次点选开机和关机时刻。全天连续开机可点选相同小时。")
                return
            operating_hours[0] = (first, last) if first is not None else None
            weekend_closed[0] = weekend_selected
            operation_status.set(operation_text(operating_hours[0], weekend_closed[0]))
            operation_button.config(bg=calendar_green, activebackground=calendar_green)
            picker.destroy()

        def toggle_weekend():
            nonlocal weekend_selected
            weekend_selected = not weekend_selected
            update_weekend_status()

        actions = ttk.Frame(panel)
        actions.pack(pady=5)
        weekend_button = tk.Button(actions, text="周末关机", command=toggle_weekend)
        weekend_button.pack(side="left", padx=6)
        tk.Button(actions, text="确定开关机时段", command=accept,
                  bg=calendar_green, activebackground=calendar_green).pack(side="left", padx=6)
        update_weekend_status()
        redraw()
        picker.wait_visibility()
        picker.grab_set()
        root.wait_window(picker)

    operation_button = tk.Button(range_panel, text="开关机时段", command=choose_operation,
                                 bg=operation_purple, activebackground=operation_purple)
    operation_button.pack(side="left", padx=(8, 0))
    ttk.Label(range_panel, textvariable=operation_status).pack(side="left", padx=(6, 0))

    def previous_step():
        nonlocal temp, rh, area, unit_load, peak_kw
        root.withdraw()
        try:
            updated = show_parameters([f"{v:g}" for v in (temp, rh, area, unit_load)])
            if updated is not None:
                temp, rh, area, unit_load, peak_kw = updated
                design_label.config(text=f"室内设计：{temp:.2f}℃ / {rh:.2f}%   年份：{YEAR}")
                peak_label.config(text=f"峰值：{area:g} m² × {unit_load:g} W/m² ÷ 1000 = {peak_kw:.2f} kW")
        finally:
            root.deiconify()

    def generate():
        root.withdraw()
        try:
            name = (f"{selected_start.get()}_{selected_end.get()}_"
                    f"{selected_province.get()}_{selected_city.get()}_"
                    f"{selected_building.get()}_{peak_kw:g}kW"
                    + (f"_{operating_hours[0][0]:02d}-{operating_hours[0][1]:02d}时"
                       if operating_hours[0] is not None else "")
                    + ("_周末关机" if weekend_closed[0] else "") + ".csv")
            target = filedialog.asksaveasfilename(parent=root, title="保存负荷分析表",
                                                   initialfile=name, defaultextension=".csv",
                                                   confirmoverwrite=False,
                                                   filetypes=[("CSV 文件", "*.csv")])
            if not target:
                root.destroy()
                return
            if Path(target).exists() and not tk_notice(
                    root, "文件已存在", f"{target}\n是否覆盖？", confirm="覆盖"):
                root.deiconify()
                return
            root.deiconify()
            start, end = operating_hours[0] or (None, None)
            info = export_file_task(
                root, "生成测试负荷", "generate_standalone_load", target,
                script=str(Path(__file__).resolve()), db=str(Path(db_path).resolve()),
                book=str(Path(book_path).resolve()), province=selected_province.get(),
                city=selected_city.get(), indoor_t=temp, indoor_rh=rh, peak_kw=peak_kw,
                building=selected_building.get(), start_day=selected_start.get(),
                end_day=selected_end.get(), operating_start=start, operating_end=end,
                weekend_off=weekend_closed[0])
            if info is None:
                return
            tk_notice(root, "生成完成", f"已生成负荷文件：{target}\n\n{info}")
            root.destroy()
        except Exception as exc:
            tk_notice(root, "生成失败", chinese_message(exc))
            root.deiconify()

    buttons = ttk.Frame(frame)
    buttons.grid(row=6, column=0, columnspan=2, pady=12)
    ttk.Button(buttons, text="上一步", command=previous_step).pack(side="left", padx=(0, 14))
    tk.Button(buttons, text="生成测试负荷", command=generate,
              bg=generate_blue, activebackground=generate_blue).pack(side="left")
    ttk.Label(frame, text=f"只列出数据库标记为完整的城市；结果是 {YEAR} 年测试曲线。",
              foreground="#555555").grid(row=7, column=0, columnspan=2, sticky="w")
    root.deiconify()
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-gui", action="store_true", help="无图形界面运行")
    parser.add_argument("--db", type=Path, help="天气数据库路径")
    parser.add_argument("--coeff", type=Path, help="负荷系数表路径")
    parser.add_argument("--province", default="广西")
    parser.add_argument("--city", default="南宁")
    parser.add_argument("--building", default="展览会场", help="建筑类型，取自系数表")
    parser.add_argument("--temp", type=float, default=26)
    parser.add_argument("--rh", type=float, default=50)
    parser.add_argument("--area", type=float, default=10000, help="建筑面积，m²")
    parser.add_argument("--unit-load", type=float, default=200, help="单位面积冷负荷，W/m²")
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(YEAR, 1, 1),
                        help="起始日，格式 YYYY-MM-DD，含当日")
    parser.add_argument("--end-date", type=date.fromisoformat, default=date(YEAR, 12, 31),
                        help="结束日，格式 YYYY-MM-DD，含当日")
    parser.add_argument("--output", type=Path, help="输出 CSV 路径")
    parser.add_argument("--operating-start", type=int, help="每日开机时刻（0～23，含此小时）")
    parser.add_argument("--operating-end", type=int, help="每日关机时刻（0～23，不含此小时）；与开机相同表示全天连续")
    parser.add_argument("--weekend-off", action="store_true", help="周六、周日全时段关机")
    parser.add_argument("--dry-run", action="store_true", help="只计算和检查，不保存文件")
    args = parser.parse_args()
    if (args.operating_start is None) != (args.operating_end is None):
        parser.error("--operating-start 和 --operating-end 必须同时指定")
    if not args.no_gui:
        gui_main()
        return
    db_path = args.db or find_input(DB_NAME)
    book_path = args.coeff or find_input(BOOK_NAME)
    if not db_path or not book_path:
        parser.error("找不到输入文件；请用 --db 和 --coeff 指定路径")
    peak_kw = design_peak_kw(args.area, args.unit_load)
    rows, summary = build_rows(db_path, book_path, args.province, args.city,
                               args.temp, args.rh, peak_kw, args.building,
                               args.start_date, args.end_date,
                               args.operating_start, args.operating_end, args.weekend_off)
    if not args.dry_run:
        target = args.output or ROOT / (f"{args.start_date}_{args.end_date}_"
                                        f"{args.province}_{args.city}_{args.building}_{peak_kw:g}kW"
                                        + (f"_{args.operating_start:02d}-{args.operating_end:02d}时"
                                           if args.operating_start is not None else "")
                                        + ("_周末关机" if args.weekend_off else "") + ".csv")
        csv_path = write_analysis_csv(target, rows)
        print("输出文件：", csv_path)
    print(f"设计峰值(kW)：{args.area:g} m² × {args.unit_load:g} W/m² ÷ 1000 = {peak_kw:.2f}")
    for key, value in summary.items():
        print(f"{key}：{value}")
    print("前 10 条（时间、干球、湿球、辐射、总冷负荷）：")
    for row in rows[:10]:
        print(row["stamp"].strftime("%Y-%m-%d %H:%M"),
              f'{row["dry"]:.2f}', f'{row["wet"]:.2f}',
              f'{row["solar"]:.2f}', f'{row["cooling"]:.2f}')


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        print(f"错误：{error}", file=sys.stderr)
        sys.exit(1)
