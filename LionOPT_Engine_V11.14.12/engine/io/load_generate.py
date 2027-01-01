"""Inspect the supplied cooling-load workbook without filling missing periods.

The reference project uses this root-level module for CSV and synthetic loads;
FCG V1.0 instead reads the separately classified Excel source.
"""

import csv
from datetime import date, datetime
import calendar
import re
from io import StringIO
from math import isfinite
from pathlib import Path
from statistics import median

from openpyxl import load_workbook


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


LOAD_FIELDS = {
    'month': ('月', 'month', '月份'), 'day': ('日', 'day', '日期'),
    'hour': ('时', 'hour', '小时', '时刻'),
    'time': ('时间', '时间戳', 'datetime', 'timestamp', '日期时间', 'date time'),
    'cooling': ('冷负荷', 'coolingload', 'cooling load', '冷量', '制冷负荷'),
    'wet': ('逐时湿球温度', '湿球温度', '进风湿球温度', 'wetbulb', 'wet bulb'),
    'dry': ('逐时干球温度', '干球温度', '进风干球温度', 'drybulb', 'dry bulb'),
}


# Undated legacy tables need a calendar only to display a date and calculate
# elapsed time. Preserve the existing non-leap display label for compatibility.
# No particular civil year is a physical simulation input.
LEGACY_DISPLAY_YEAR = 2026
LEGACY_LEAP_DISPLAY_YEAR = 2024


def legacy_display_year(path, values, header):
    """Recognize generated filenames; otherwise infer the calendar from Feb 29.

    Explicit time columns are authoritative. An undated file with no meaningful
    year label uses a stable display calendar, never the computer's current year.
    """
    index, fields = header
    if fields['time'] is not None:
        return None
    name = Path(path).stem
    match = re.search(r'测试负荷_(\d{4})(?:全年|\d{4}-\d{8})(?:_|$)', name)
    if match is None:
        # Standalone generator uses two ISO dates before its city/building label.
        match = re.search(r'(?:^|_)(\d{4})-\d{2}-\d{2}_\1-\d{2}-\d{2}(?:_|$)', name)
    year = int(match.group(1)) if match else None
    leap = False
    for row in values[index + 1:]:
        try:
            if float(row[fields['month']]) == 2 and float(row[fields['day']]) == 29:
                leap = True
                break
        except (ValueError, TypeError, IndexError):
            continue
    if year is not None and 1 <= year <= 9999 and (not leap or calendar.isleap(year)):
        return year
    return LEGACY_LEAP_DISPLAY_YEAR if leap else LEGACY_DISPLAY_YEAR


def load_timestamp(row, fields, display_year):
    """Convert a source time to a report timestamp; retain explicit dates."""
    if fields['time'] is not None:
        stamp = row[fields['time']]
        if isinstance(stamp, date) and not isinstance(stamp, datetime):
            stamp = datetime.combine(stamp, datetime.min.time())
        if isinstance(stamp, str):
            stamp = datetime.fromisoformat(stamp.strip())
        if not isinstance(stamp, datetime):
            raise ValueError('无效日期时间')
        return stamp
    values = [row[fields[key]] for key in ('month', 'day', 'hour')]
    values = [float(v) if isinstance(v, str) else v for v in values]
    if not all(_number(v) and int(v) == v for v in values):
        raise ValueError('无效月/日/时')
    return datetime(display_year, *map(int, values))


def _load_rows(path):
    """Map Excel/CSV headers and retain source row numbers."""
    is_csv = path.suffix.lower() == '.csv'
    if is_csv:
        try:
            text = path.read_text(encoding='utf-8-sig')
        except UnicodeDecodeError:
            text = path.read_text(encoding='gb18030')
        values = list(csv.reader(StringIO(text)))
    else:
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            values = list(book.active.values)
        finally:
            book.close()
    header = None
    for index, row in enumerate(values[:20]):
        labels = [str(value or '').strip().lower().replace('_', '').replace(' ', '')
                  for value in row]
        fields = {key: next((j for j, label in enumerate(labels)
                             if any(label.startswith(name.replace(' ', '')) for name in names)), None)
                  for key, names in LOAD_FIELDS.items()}
        if fields['cooling'] is not None and fields['wet'] is not None and (
                fields['time'] is not None or all(fields[k] is not None for k in ('month', 'day', 'hour'))):
            header = index, fields
            break
    if header is None:
        raise ValueError('冷负荷表需要时间或月/日/时、冷负荷、湿球温度表头')
    header_index, fields = header
    display_year = legacy_display_year(path, values, header)
    rows = []
    for number, row in enumerate(values[header_index + 1:], header_index + 2):
        if not any(value not in (None, '') for value in row):
            continue
        try:
            cooling, wet = (row[fields[key]] for key in ('cooling', 'wet'))
            if is_csv:
                cooling, wet = float(cooling), float(wet)
            if not _number(cooling) or cooling < 0 or not _number(wet):
                raise ValueError('无效冷负荷或湿球温度')
            dry_column = fields['dry']
            dry = row[dry_column] if dry_column is not None and dry_column < len(row) else None
            if is_csv and dry not in (None, ''):
                try:
                    dry = float(dry)
                except ValueError:
                    dry = None
            dry = float(dry) if _number(dry) else None
            stamp = load_timestamp(row, fields, display_year)
        except (ValueError, TypeError, IndexError) as exc:
            raise ValueError(f'冷负荷表第{number}行输入无效：{exc}') from exc
        rows.append((number, stamp, float(cooling), float(wet), dry))
    if not rows:
        raise ValueError('Cooling load table is empty')
    return rows


def inspect_cooling_load(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(path)
    rows = [(number, stamp, cooling) for number, stamp, cooling, _wet, _dry in _load_rows(path)]
    gaps = []
    for previous, current in zip(rows, rows[1:]):
        elapsed = (current[1] - previous[1]).total_seconds() / 3600
        if elapsed <= 0:
            raise ValueError(f"Duplicate/reversed time at row {current[0]}")
        if elapsed != 1:
            gaps.append({"from_row": previous[0], "to_row": current[0], "elapsed_hours": elapsed})
    return {
        "rows": len(rows),
        "zero_load_rows": sum(value == 0 for _, _, value in rows),
        "discontinuities": gaps,
        "duration_assumed_from_previous_rows": [g["from_row"] for g in gaps] + [rows[-1][0]],
    }


def read_intervals(path: Path, minimum_hours: float = 0.25) -> tuple[list[list[dict]], list[dict]]:
    """Use previous continuous spacing, or nominal spacing for an isolated row.

    A gap is an interval over 1.5 times the median positive source spacing.
    No load is invented for the unrecorded time between segments.
    """
    rows = _load_rows(path)
    if len(rows) < 2:
        raise ValueError("At least two source times are needed")
    differences = [(b[1] - a[1]).total_seconds() / 3600 for a, b in zip(rows, rows[1:])]
    if any(value <= 0 for value in differences):
        raise ValueError("Load time is repeated or reversed")
    nominal = median(differences)
    segments, current, assumptions = [], [], []
    previous_continuous_hours = None
    for i, hours in enumerate(differences):
        source = rows[i]
        if hours > 1.5 * nominal:
            basis = "previous continuous interval" if previous_continuous_hours else "nominal interval"
            inferred_hours = previous_continuous_hours or nominal
            if inferred_hours < minimum_hours:
                raise ValueError(f"Interval shorter than minimum at row {source[0]}")
            current.append({"row": source[0], "time": source[1].isoformat(),
                            "hours": inferred_hours, "load_kw": source[2],
                            "wet_bulb_c": source[3], "dry_bulb_c": source[4]})
            if inferred_hours >= hours:
                raise ValueError(f"Inferred duration overlaps the next load row {source[0]}")
            assumptions.append({"row": source[0], "hours": inferred_hours,
                                "basis": basis, "gap_hours": hours,
                                "unrecorded_hours": hours - inferred_hours})
            segments.append(current)
            current = []
            previous_continuous_hours = None
            continue
        if hours < minimum_hours:
            raise ValueError(f"Interval shorter than minimum at row {source[0]}")
        current.append({"row": source[0], "time": source[1].isoformat(),
                        "hours": hours, "load_kw": source[2], "wet_bulb_c": source[3],
                        "dry_bulb_c": source[4]})
        previous_continuous_hours = hours
    basis = "previous continuous interval" if previous_continuous_hours else "nominal interval"
    inferred_hours = previous_continuous_hours or nominal
    if inferred_hours < minimum_hours:
        raise ValueError(f"Interval shorter than minimum at row {rows[-1][0]}")
    last = rows[-1]
    current.append({"row": last[0], "time": last[1].isoformat(),
                    "hours": inferred_hours, "load_kw": last[2],
                    "wet_bulb_c": last[3], "dry_bulb_c": last[4]})
    segments.append(current)
    assumptions.append({"row": last[0], "hours": inferred_hours,
                        "basis": basis})
    return segments, assumptions
