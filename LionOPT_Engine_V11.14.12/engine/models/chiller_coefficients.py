"""Built-in A-grade chiller shape and B-grade temperature fallback."""

from functools import lru_cache


TEMPERATURE_BOUNDS = ((6., 10.), (29., 36.))

# Peak PLR at 7/35 °C (fraction), part-load curvature, temperature sensitivity (1/°C).
_COEFFICIENT_ROWS = (
    ('水冷定频螺杆', (0.9348290599695684, 2.8, 0.02)),
    ('水冷变频螺杆', (0.4593001293468933, 1.5, 0.025)),
    ('水冷定频离心', (0.8786093668954358, 2.2, 0.03)),
    ('水冷变频离心', (0.8079999999999999, 1.2, 0.035)),
    ('水冷磁悬浮（定频、变频共用）', (0.6400582236387181, 1.5, 0.035)),
    ('其他', (0.95, 2.5, 0.025)),
)
# PLR slopes (fraction/°C) for chilled/condenser leaving water, and peak PLR floor.
_MIGRATION_ROWS = (
    ('水冷定频螺杆', 0.09358974166989568, -0.026282050586587218, 0.2),
    ('水冷变频螺杆', 0.017847089404556423, -0.00336081169298834, 0.2),
    ('水冷定频离心', 0.009009438867541833, 0.00401928246854054, 0.2),
    ('水冷变频离心', -0.0019822108692164565, 0.014737134858575047, 0.2),
    ('水冷磁悬浮（定频、变频共用）', -0.021506610558490707, 0.05548158724085215, 0.1),
)


@lru_cache(maxsize=1)
def peak_migrations():
    curves = coefficients()
    return {
        name: {'base': curves[name][0], 'chilled_slope': chilled,
               'condenser_slope': condenser, 'minimum': minimum,
               't1_c': TEMPERATURE_BOUNDS[0], 't2_c': TEMPERATURE_BOUNDS[1],
               'reference_t1_c': 7., 'reference_t2_c': 35.}
        for name, chilled, condenser, minimum in _MIGRATION_ROWS
    }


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
    return dict(_COEFFICIENT_ROWS)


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
