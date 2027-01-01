"""Approved calendar decoupling: preserve physical intervals and current report dates."""
import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.services import audit_export, engine_adapter, load_service, project_store
from engine.io.load_generate import _load_rows, read_intervals
from engine.runner import _load_digest
from test_building_temperature_valley import _plant


def _rows(root, mode):
    data=json.loads((root/"output"/mode/"dispatch_result.json").read_text(encoding="utf-8"))
    return [r for segment in data["segments"] for r in segment["rows"]]


def _legacy(path, stamps):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(load_service.HEADERS)
        for t in stamps:
            writer.writerow((t.month, t.day, t.hour, 300, 40, 32, 25))
    return path


def _explicit(path, stamps, cooling=500, wet=25):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('时间','冷负荷','湿球温度','干球温度'))
        writer.writerows((t.isoformat(), cooling, wet, 32) for t in stamps)
    return path


def _stamps(year, month=1, day=1, hours=24):
    start = datetime(year, month, day)
    return [start + timedelta(hours=i) for i in range(hours)]


@pytest.mark.parametrize('year,hours', [(2026,8760),(2027,8760),(2028,8784)])
def test_generated_year_and_calendar_coverage(tmp_path, year, hours):
    times = _stamps(year, hours=hours)
    file = _legacy(tmp_path / f'测试负荷_{year}全年.csv', times)
    assert load_service.validate(file) == {'rows': hours, 'zero_rows': 0, 'gaps': 0}
    assert [r[1] for r in _load_rows(file)] == times
    assert [r[1] for r in load_service._records(file)] == times
    segments, _ = read_intervals(file)
    assert len(segments) == 1 and len(segments[0]) == hours
    assert sum(r['hours'] for r in segments[0]) == hours


def test_yearless_leap_and_import_rename_preserve_dates(tmp_path):
    legacy = _legacy(tmp_path / 'no-year.csv', _stamps(2028, 2, 28, 72))
    assert load_service.validate(legacy)['gaps'] == 0
    stamps = [r[1] for r in _load_rows(legacy)]
    assert stamps[24].month == 2 and stamps[24].day == 29
    generated = _legacy(tmp_path / '测试负荷_20270618-20270618.csv', _stamps(2027,6,18))
    renamed = tmp_path / 'renamed.xlsx'
    load_service.csv_to_xlsx(generated, renamed)
    assert _load_rows(renamed) == _load_rows(generated)
    assert load_service._records(renamed) == load_service._records(generated)
    # The explicit time column, not the filename, controls a dated input.
    explicit = _explicit(tmp_path / '测试负荷_2026全年.csv', _stamps(2028,2,29))
    assert load_service._records(explicit)[0][1] == datetime(2028,2,29)


def test_calendar_signature_retains_leap_gap_and_physical_changes(tmp_path):
    a = _explicit(tmp_path/'a.csv', _stamps(2026,7,1))
    b = _explicit(tmp_path/'b.csv', _stamps(2027,7,1))
    def digest(p): return _load_digest(read_intervals(p)[0])
    assert digest(a) == digest(b)
    _explicit(b, _stamps(2027,7,1), wet=26)
    assert digest(a) != digest(b)
    dates = [datetime(2026,2,28,22),datetime(2026,2,28,23),datetime(2026,3,1),datetime(2026,3,1,1)]
    _explicit(a, dates)
    _explicit(b, [t.replace(year=2028) for t in dates])
    assert digest(a) != digest(b)
    assert len(read_intervals(a)[0]) == 1 and len(read_intervals(b)[0]) == 2


def test_real_engine_reuses_year_only_and_relabels_reports(tmp_path):
    root = tmp_path/'engine'
    project = _plant(root)
    directory=root/'input'/'Cooling Load'
    original=directory/'wet.csv'
    times=[datetime(2026,7,1,8),datetime(2026,7,1,9)]
    _explicit(original,times)
    audit_export.export(project,root)
    modes=('M0','M1','M2','M3','M4')
    first=engine_adapter.calculate(root,modes,optimizer='grid')
    assert first['reused_modes']==[]
    before={mode:_rows(root,mode) for mode in modes}
    assert all(len(rows)==2 and all(not r.get('warning') for r in rows) for rows in before.values())
    renamed=directory/'wet_2027.csv'
    _explicit(renamed,[t.replace(year=2027) for t in times])
    project['load']['file']=renamed.name; project_store.save(project,root); audit_export.export(project,root)
    second=engine_adapter.calculate(root,modes,optimizer='grid')
    assert set(second['reused_modes'])==set(modes)
    for mode, old_rows in before.items():
        new_rows=_rows(root,mode)
        for old,new in zip(old_rows,new_rows):
            assert new['time']==old['time'].replace('2026','2027')
            for key in ('interval_energy_kwh','served_cooling_kwh','chillers','chw_supply_c','chw_pump_flow_m3h','cw_flow_m3h','power_kw','chiller_cop','device_states'):
                assert new.get(key)==old.get(key)
            assert new.get('device_events',[])==[{**e,'time':e['time'].replace('2026','2027')} for e in old.get('device_events',[])]
        folder=root/'output'/mode
        schedule=next(folder.glob('dispatch_schedule*.csv')).read_text(encoding='utf-8-sig')
        assert '2027-07-01' in schedule and '2026-07-01' not in schedule
        result=json.loads((folder/'dispatch_result.json').read_text(encoding='utf-8'))
        assert result['cooling_load_workbook']==renamed.name
    assert all(t['time'].startswith('2027-') for t in second['aligned_times'])
    assert set(engine_adapter.calculate(root,modes,optimizer='grid')['reused_modes'])==set(modes)
    _explicit(renamed,[t.replace(year=2027) for t in times],wet=26)
    assert engine_adapter.calculate(root,('M0',),optimizer='grid')['reused_modes']==[]


def test_real_five_modes_run_through_february_29(tmp_path):
    root=tmp_path/'leap'
    project=_plant(root)
    name='测试负荷_20280228-20280229.csv'
    load=root/'input'/'Cooling Load'/name
    load.write_text('月,日,时,冷负荷,湿球温度,干球温度\n2,28,22,500,25,32\n2,28,23,500,25,32\n2,29,0,500,25,32\n2,29,1,500,25,32\n',encoding='utf-8-sig')
    project['load']['file']=name; project_store.save(project,root); audit_export.export(project,root)
    modes=('M0','M1','M2','M3','M4'); result=engine_adapter.calculate(root,modes,optimizer='grid')
    assert all(r['valid_intervals']==4 and r['excluded_intervals']==0 for r in result['comparison'])
    assert all(_rows(root,m)[2]['time']=='2028-02-29T00:00:00' for m in modes)
