"""A-grade chiller shape and B-grade temperature fallback from the supplied table."""

from functools import lru_cache
from math import isfinite
from pathlib import Path

from openpyxl import load_workbook


TABLE = Path(__file__).resolve().parents[2] / 'config' / '通用冷水机组cop曲线趋势表.xlsx'
TEMPERATURE_BOUNDS = ((6., 10.), (29., 36.))


@lru_cache(maxsize=1)
def peak_migrations():
    book = load_workbook(TABLE, read_only=True, data_only=True)
    try:
        rows = list(book['峰值迁移'].iter_rows(min_row=3, max_row=7,
                                               min_col=1, max_col=9, values_only=True))
    finally:
        book.close()
    result = {}
    for name, base, chilled, cooling, _, _, _, _, minimum in rows:
        values = (float(base), float(chilled), float(cooling), float(minimum))
        if not all(map(isfinite, values)) or not 0 < minimum <= base <= 100:
            raise ValueError(f'峰值 PLR 温度迁移系数无效：{name}')
        result[str(name)] = {'base': base / 100, 'chilled_slope': chilled / 100,
                             'condenser_slope': cooling / 100, 'minimum': minimum / 100,
                             't1_c': TEMPERATURE_BOUNDS[0], 't2_c': TEMPERATURE_BOUNDS[1],
                             'reference_t1_c': 7., 'reference_t2_c': 35.}
    if set(result) != {'水冷定频螺杆', '水冷变频螺杆', '水冷定频离心',
                       '水冷变频离心', '水冷磁悬浮（定频、变频共用）'}:
        raise ValueError('峰值 PLR 温度迁移表须包含五类机组')
    return result


def peak_plr_at(chiller_type, t1_c, t2_c):
    migration = peak_migrations().get(chiller_type)
    if migration is None:
        return coefficients()[chiller_type][0]
    t1 = max(migration['t1_c'][0], min(t1_c, migration['t1_c'][1]))
    t2 = max(migration['t2_c'][0], min(t2_c, migration['t2_c'][1]))
    return min(1., max(migration['minimum'], migration['base'] +
                       migration['chilled_slope'] * (t1 - migration['reference_t1_c']) +
                       migration['condenser_slope'] * (t2 - migration['reference_t2_c'])))


@lru_cache(maxsize=1)
def coefficients():
    book = load_workbook(TABLE, read_only=True, data_only=True)
    try:
        rows = list(book.active.iter_rows(min_row=3, min_col=2, max_col=5, values_only=True))
    finally:
        book.close()
    migrations = peak_migrations()
    result = {str(name): (migrations[str(name)]['base'] if str(name) in migrations else float(peak),
                          float(curvature), float(sensitivity))
              for name, peak, curvature, sensitivity in rows if name is not None}
    expected = {'水冷定频螺杆', '水冷变频螺杆', '水冷定频离心', '水冷变频离心',
                '水冷磁悬浮（定频、变频共用）', '其他'}
    if set(result) != expected or any(not (all(map(isfinite, (p, c, k))) and
                                      0 < p <= 1 and c >= 0 and k >= 0)
                                      for p, c, k in result.values()):
        raise ValueError('通用冷水机组 COP 系数表的机型或参数无效')
    return result


def chiller_class(item):
    """An explicit class wins; infer only the previously identified source families."""
    name = item.get('冷水机组类型')
    if isinstance(name, str):
        name = name.strip()
    if name in coefficients():
        return name
    if name not in (None, '', '螺杆', '离心', '磁悬浮', '其他'):
        raise ValueError(f"{item['id']}: 未知冷水机组类型 {name!r}")
    if name == '其他':
        return '其他'
    if name is None or name == '':
        stem = item['file'].stem.upper() if item.get('file') else ''
        if stem.startswith('TWSFV'):
            return '水冷变频螺杆'
        if stem.startswith('TWSF'):
            return '水冷定频螺杆'
        if stem.startswith('TWCF'):
            return '水冷变频离心'
        if stem.startswith('TWCD'):
            return '水冷定频离心'
        if stem.startswith('WB'):
            return '水冷磁悬浮（定频、变频共用）'
        return '其他'
    if name == '磁悬浮':
        return '水冷磁悬浮（定频、变频共用）'
    frequency = {'是': '变频', '变频': '变频', '否': '定频', '定频': '定频'}.get(
        item.get('是否变频冷水机组'))
    if frequency is None:
        raise ValueError(f"{item['id']}: 需要填写是否变频冷水机组以确定系数")
    return f'水冷{frequency}{name}'
