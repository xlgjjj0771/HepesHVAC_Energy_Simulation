"""建筑冷负荷生成与导入校验。"""

import csv
import math
from datetime import date, datetime
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.services import engine_adapter  # noqa: F401
from engine.io.load_generate import legacy_display_year, load_timestamp

# 与生成器"负荷分析表"前 7 列一致；热负荷无计算模型，单元格留空。
HEADERS = ("月(Month)", "日(Day)", "时(Hour)", "冷负荷(kW)(CoolingLoad)",
           "热负荷(kW)(HeatingLoad)", "逐时干球温度(℃)(DryBulb)",
           "逐时湿球温度(℃)(WetBulb)")
_FIELDS = {"time": ("时间", "时间戳", "datetime", "timestamp"),
           "month": ("月", "month"), "day": ("日", "day"), "hour": ("时", "小时", "时刻", "hour"),
           "cooling": ("冷负荷", "冷量", "制冷负荷", "coolingload"),
           "wet": ("湿球温度", "逐时湿球温度", "进风湿球温度", "wetbulb"),
           "dry": ("逐时干球温度", "干球温度", "进风干球温度", "drybulb")}
PROFILE_POINTS = 1200


class LoadError(ValueError):
    """冷负荷文件不满足引擎输入要求。"""


def _generator():
    from building_load_generator_v2_16 import CoolLoadGenerator

    return CoolLoadGenerator


def catalog():
    """返回可选省份、城市、建筑类型与生成器界面预设。"""
    generator = _generator()
    db = generator.find_input(generator.DB_NAME)
    if db is None:
        raise LoadError("找不到 weather_database.db")
    return {"provinces": generator.provinces_and_cities(db),
            "buildings": generator.building_types(),
            "year": generator.YEAR,
            "date_range": generator.GUI_DEFAULT_DATE_RANGE,
            "operating_hours": generator.GUI_DEFAULT_HOURS,
            "weekend_off": generator.GUI_DEFAULT_WEEKEND_OFF}


def generate(directory, *, province, city, building, indoor_t, indoor_rh, peak_kw,
             start_date, end_date, operating_start=None, operating_end=None, weekend_off=False):
    """生成逐时测试负荷并写入 CSV（完整 7 列中英双语表头），返回路径与摘要。"""
    generator = _generator()
    db = generator.find_input(generator.DB_NAME)
    if db is None:
        raise LoadError("找不到 weather_database.db")
    rows, summary = generator.build_rows(
        db, province, city, indoor_t, indoor_rh, peak_kw, building,
        start_date, end_date, operating_start, operating_end, weekend_off)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / _file_name(generator.YEAR, start_date, end_date,
                                    operating_start, operating_end, weekend_off)
    _write(target, rows)
    stats = validate(target)
    params = {"province": province, "city": city, "building": building,
              "indoor_t": indoor_t, "indoor_rh": indoor_rh, "peak_kw": peak_kw,
              "start_date": start_date.isoformat(), "end_date": end_date.isoformat(),
              "operating_start": operating_start, "operating_end": operating_end,
              "weekend_off": weekend_off}
    return target, summary, stats, params


def _file_name(year, start, end, operating_start, operating_end, weekend_off):
    if start == date(year, 1, 1) and end == date(year, 12, 31):
        label = f"{year}全年"
    else:
        label = f"{start:%Y%m%d}-{end:%Y%m%d}"
    if operating_start is not None:
        label += f"_{operating_start:02d}-{operating_end:02d}时"
    if weekend_off:
        label += "_周末关机"
    return f"测试负荷_{label}.csv"


def _write(target, rows):
    """测试负荷导出为 CSV（7 列中英双语表头，温湿度保留 2 位小数）。"""
    with target.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADERS)
        for row in rows:
            stamp = row["stamp"]
            writer.writerow([stamp.month, stamp.day, stamp.hour, row["cooling"], "",
                             round(row["dry"], 2), round(row["wet"], 2)])


def _read_rows(path):
    """按扩展名读取负荷表，返回行值列表；CSV 单元格会自动转数字。"""
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            return [[_to_number(value) for value in row] for row in csv.reader(stream)]
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        return list(book.active.values)
    finally:
        book.close()


def _to_number(value):
    """CSV 单元格转数字；时间等非数字内容保持文本，空单元格转 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() else number


def csv_to_xlsx(source, target):
    """转换为引擎可读的 Excel，保留数值和时间文本。"""
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Sheet")
    values = _read_rows(Path(source))
    header = _find_header(values)
    # Import may rename the file. Preserve its resolved calendar in the
    # internal Excel copy, without changing the user-facing CSV template.
    if (header is not None and header[1]['time'] is None and
            legacy_display_year(source, values, header) != legacy_display_year(target, values, header)):
        index, fields = header
        year = legacy_display_year(source, values, header)
        width = max(map(len, values))
        for i, row in enumerate(values):
            row = list(row) + [None] * (width - len(row))
            if i == index:
                row.append('时间')
            elif i > index and any(v not in (None, '') for v in row):
                row.append(load_timestamp(row, fields, year))
            sheet.append(row)
    else:
        for row in values:
            sheet.append(row)
    book.save(target)


def _records(path):
    """解析负荷表，返回 [(行号, 时间, 冷负荷, 湿球温度, 干球温度或 None)]。"""
    path = Path(path)
    if not path.is_file():
        raise LoadError(f"冷负荷文件不存在：{path}")
    try:
        values = _read_rows(path)
    except (OSError, ValueError, BadZipFile, InvalidFileException) as exc:
        raise LoadError(f"无法读取冷负荷文件 {path.name}：{exc}") from exc
    header = _find_header(values)
    if header is None:
        raise LoadError("冷负荷表需要时间（或月/日/时）、冷负荷、湿球温度表头")
    index, fields = header
    display_year = legacy_display_year(path, values, header)
    required = ["cooling", "wet"]
    required.extend(("time",) if fields["time"] is not None else ("month", "day", "hour"))
    last_required = max(fields[key] for key in required)
    records = []
    for number, row in enumerate(values[index + 1:], index + 2):
        if not any(value not in (None, "") for value in row):
            continue
        if len(row) <= last_required:
            raise LoadError(f"第{number}行缺少必填的负荷、湿球温度或时间数据")
        cooling = row[fields["cooling"]]
        wet = row[fields["wet"]]
        if not _number(cooling) or cooling < 0:
            raise LoadError(f"第{number}行冷负荷无效：须为非负数")
        if not _number(wet) or not -50 <= wet <= 60:
            raise LoadError(f"第{number}行湿球温度无效：须为 -50～60℃")
        dry_column = fields["dry"]
        dry = row[dry_column] if dry_column is not None and dry_column < len(row) else None
        records.append((number, _stamp(row, fields, number, display_year), float(cooling), float(wet),
                        float(dry) if _number(dry) else None))
    if not records:
        raise LoadError("冷负荷表没有数据行")
    return records


def validate(path):
    """校验时间连续性、重复时刻、湿球温度与负荷非负。返回统计。"""
    return _statistics(_records(path))


def _statistics(records):
    zero_rows = sum(record[2] == 0 for record in records)
    gaps = 0
    for previous, current in zip(records, records[1:]):
        elapsed = (current[1] - previous[1]).total_seconds() / 3600
        if elapsed <= 0:
            raise LoadError(f"第{current[0]}行时间重复或倒序")
        if elapsed != 1:
            gaps += 1
    return {"rows": len(records), "zero_rows": zero_rows, "gaps": gaps}


_PEAK_CACHE = {}  # (路径, 修改时间, 大小) -> (峰值, 最小正负荷或None)


def _building_load_extrema(path):
    """建筑负荷总的最大值（kW）= max{0, 冷负荷最大值}。

    文件缺失、不可解析或没有数据时返回 0.0；冷负荷负值在解析时已被拒绝，
    因此该值恒为非负。按文件修改时间与大小缓存，避免界面刷新时重复解析整表。
    """
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return 0.0, None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _PEAK_CACHE:
        try:
            records = _records(path)
            loads = [float(record[2]) for record in records]
            value = max(loads, default=0.0), min((q for q in loads if q > 0), default=None)
        except (LoadError, OSError, ValueError):
            value = 0.0, None
        _PEAK_CACHE.clear()
        _PEAK_CACHE[key] = value
    return _PEAK_CACHE[key]


def building_load_peak(path):
    return _building_load_extrema(path)[0]


def building_load_valley(path):
    """最小非零建筑冷负荷；无正负荷或未导入时返回None。"""
    return _building_load_extrema(path)[1]


def profile(path, limit=PROFILE_POINTS):
    """读取负荷文件并抽样，返回预览曲线数据。

    按文件真实记录数抽样，保留冷负荷极值。温度曲线沿用同一组时间点。
    """
    records = _records(path)
    stats = _statistics(records)
    wet = [record[3] for record in records]
    dry = [record[4] for record in records]
    values = {"cooling": [record[2] for record in records], "wet": wet}
    if all(value is not None for value in dry):
        values["dry"] = dry
    # 仅以冷负荷抽样一次，三条曲线共用同一组索引，保证悬停时同刻对齐。
    index = _lttb(values["cooling"], limit)
    curves = {}
    for name, series in values.items():
        curves[name] = {"time": [records[i][1] for i in index],
                        "values": [series[i] for i in index]}
    return {"rows": len(records), "stats": stats, "curves": curves,
            "points": max(len(curve["values"]) for curve in curves.values()),
            "dry_violations": sum(1 for value, bulb in zip(dry, wet)
                                  if value is not None and value < bulb)}


def _lttb(values, limit):
    """LTTB（最大三角形三桶）抽样，返回保序且不重复的原始索引。"""
    count = len(values)
    if limit < 3 or limit >= count:
        return list(range(count))
    step = (count - 2) / (limit - 2)
    picked = [0]
    anchor = 0
    for i in range(limit - 2):
        start = int(i * step) + 1
        end = min(int((i + 1) * step) + 1, count)
        following = min(int((i + 2) * step) + 1, count)
        if end <= start:
            end = start + 1
        if following <= end:
            following = min(end + 1, count)
        span = following - end
        # 下一桶的平均点作为三角形第三个顶点，避免固定步长与日周期混叠。
        average_x = (end + following - 1) / 2
        average_y = sum(values[end:following]) / span if span else values[-1]
        best, area = start, -1.0
        for index in range(start, end):
            current = abs((anchor - average_x) * (values[index] - values[anchor])
                          - (anchor - index) * (average_y - values[anchor]))
            if current > area:
                area, best = current, index
        picked.append(best)
        anchor = best
    picked.append(count - 1)
    # 强制保留全局最大／最小点，避免单点尖峰落在桶内被误判丢弃。
    picked.append(values.index(max(values)))
    picked.append(values.index(min(values)))
    return sorted(set(picked))


def _find_header(values):
    for index, row in enumerate(values[:20]):
        labels = [str(value or "").strip().lower().replace("_", "").replace(" ", "")
                  for value in row]
        fields = {key: next((j for j, label in enumerate(labels)
                             if any(label.startswith(name.lower()) for name in names)), None)
                  for key, names in _FIELDS.items()}
        if fields["cooling"] is not None and fields["wet"] is not None and (
                fields["time"] is not None or
                all(fields[key] is not None for key in ("month", "day", "hour"))):
            return index, fields
    return None


def _stamp(row, fields, number, display_year):
    try:
        return load_timestamp(row, fields, display_year)
    except (TypeError, ValueError, IndexError) as exc:
        raise LoadError(f"第{number}行时间无效") from exc


def _number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))
