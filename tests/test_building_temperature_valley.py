"""Building-side load/temperature anchors, independent of chiller packaging."""
import json
from datetime import datetime

import pytest
from PySide6.QtWidgets import QApplication
from app.domain import schema
from app.services import audit_export, engine_adapter, load_service, project_store
from app.ui.system_dialog import SystemDialog
from engine.dispatch.optimize_utils import supply_temperature_rule_cap
from engine.io.config import InputPaths, load_plant
from engine.runner import effective_peak_load, effective_valley_load, _config_digest
from pathlib import Path
import shutil
from datetime import timedelta
from engine.dispatch.control_strategies import fixed_supply_temperature
from engine.runner import RESULT_CACHE_SCHEMA


def make_load(path, start, count, step, loads):
    assert count == len(loads)
    path.write_text("时间,冷负荷,湿球温度,干球温度\n" + "".join(
        f"{(start+timedelta(minutes=i*step)).isoformat()},{q},25,32\n"
        for i,q in enumerate(loads)), encoding="utf-8-sig")


def _plant(root):
    example = Path(__file__).resolve().parents[1] / "projects" / "示例工程"
    shutil.copytree(example,root,ignore=shutil.ignore_patterns("output","runs","models"))
    p=project_store.open_project(root)
    p["devices"]=[d for d in p["devices"] if d["id"] in ("CH-01","CHWP-01","CWP-01","CT-01","LOAD-01")]
    p["system"].update(design_peak_load_kw=550.,design_peak_source="manual",
                       chw_supply_min_c=7.,chw_supply_max_c=9.,wet_bulb_chw_coefficient=0.)
    for m in ("M1","M2","M3"):
        p["control"][m].update(chw_supply_rule="负荷-温度规则",chw_supply_fixed_c=None)
    p["load"].update(source="import",file="wet.csv",active=True)
    make_load(root/"input"/"Cooling Load"/"wet.csv",datetime(2026,8,1),2,60,[500.,550.])
    project_store.save(p,root)
    return p


@pytest.mark.parametrize("observed,manual,expected", [
    (50.,None,.1*931.93),(100.,None,100.),(100.,50.,.1*931.93),(100.,200.,100.),
    (300.,None,300.),(300.,250.,250.),(300.,400.,300.),(300.,0.,.1*931.93)])
def test_building_anchors_not_equipment(observed, manual, expected):
    segments = [[{"load_kw": q} for q in (0., observed, 784.75, 931.93)]]
    plants = [{"by_row": {6: 900., 10: 5., 11: 9.}, "system": {"全年谷值负荷": manual},
               "equipment": {f"CH-{i}": {"kind": "主机", "额定制冷量": cap,
                                          "最小负荷率": minimum} for i in range(n)}}
              for n,cap,minimum in [(7,130.,50.), (1,910.,100*65/910)]]
    for plant in plants:
        assert effective_peak_load(plant, segments) == (900.,931.93)
        assert effective_valley_load(plant, segments) == (manual,expected)
        assert supply_temperature_rule_cap(784.75, plant) == pytest.approx(5+4*(931.93-784.75)/(931.93-expected))
        assert supply_temperature_rule_cap(0, plant) == 9.
        assert supply_temperature_rule_cap(931.93, plant) == 5.
    assert supply_temperature_rule_cap(784.75, plants[0]) == supply_temperature_rule_cap(784.75, plants[1])


def test_constant_and_zero_load_and_fixed_override():
    p={"by_row": {6: 100., 10: 5., 11: 9.}, "system": {}}
    assert effective_valley_load(p, [[{"load_kw":100.}]]) == (None,100.)
    assert supply_temperature_rule_cap(100.,p)==5.
    assert supply_temperature_rule_cap(99.,p)==9.
    assert effective_valley_load(p, [[{"load_kw":0.}]]) == (None,10.)
    assert fixed_supply_temperature(100.,[],p,{"chw_supply_rule":"固定出水温度","chw_supply_fixed_c":7.3})==7.3


def test_load_table_auto_optional_zero_saved_and_audit(tmp_path):
    app=QApplication.instance() or QApplication([])
    root=tmp_path/"valley"
    project=_plant(root)
    target=root/"input"/"Cooling Load"/"wet.csv"
    make_load(target, datetime(2026,8,1), 4,60,[0., 425., 475., 450.])
    assert load_service.building_load_peak(target)==475.
    assert load_service.building_load_valley(target)==425.
    assert load_service.building_load_valley(root/"missing.csv") is None
    dialog=SystemDialog(project, root)
    box=dialog.widgets["design_valley_load_kw"]
    assert box.text()=="" and "425.00" in box.placeholderText()
    box.setText("0")
    dialog.accept()
    assert project["system"]["design_valley_load_kw"]==0.
    project_store.save(project,root)
    reopened=project_store.open_project(root)
    assert reopened["system"]["design_valley_load_kw"]==0.
    audit=audit_export.export(reopened,root)
    dig=_config_digest(audit)
    assert load_plant(InputPaths.from_project(root))["system"]["全年谷值负荷"]==0.
    d=SystemDialog(reopened,root); d.widgets["design_valley_load_kw"].clear();d.accept()
    assert reopened["system"]["design_valley_load_kw"] is None
    audit=audit_export.export(reopened,root)
    assert _config_digest(audit)!=dig
    assert load_plant(InputPaths.from_project(root))["system"].get("全年谷值负荷") is None
    dialog.close();d.close();app.processEvents()


def test_real_entry_new_anchors_and_cache(tmp_path):
    root=tmp_path/"run";p=_plant(root)
    p["system"]["design_valley_load_kw"]=300.
    project_store.save(p,root);audit_export.export(p,root)
    modes=("M0","M1","M2","M3","M4")
    result=engine_adapter.calculate(root,modes,optimizer="grid")
    assert all(row["status"]=="complete" for row in result["comparison"]), result["comparison"]
    assert RESULT_CACHE_SCHEMA == 14
    for mode in modes:
        d=json.loads((root/"output"/mode/"dispatch_result.json").read_text(encoding="utf-8"))
        assert d["effective_valley_load_kw"]==300.
        if mode in ("M1","M2","M3"):
            for r in (x for s in d["segments"] for x in s["rows"]):
                assert r["chw_supply_c"]==pytest.approx(7+2*(550-r["load_kw"])/250)
    assert set(engine_adapter.calculate(root,modes,optimizer="grid")["reused_modes"])==set(modes)
    p["system"]["design_valley_load_kw"]=0.
    audit_export.export(p,root)
    assert not engine_adapter.calculate(root,modes,optimizer="grid")["reused_modes"]
    d=json.loads((root/"output"/"M2"/"dispatch_result.json").read_text(encoding="utf-8"))
    assert d["effective_valley_load_kw"]==55.


def test_new_peak_blank_and_clear_to_auto(tmp_path):
    app=QApplication.instance() or QApplication([])
    p=schema.blank_project("新建空峰值")
    d=SystemDialog(p,tmp_path)
    box=d.widgets["design_peak_load_kw"]
    assert box.value()==0. and not box.text().strip()
    box.setValue(120.)
    d.accept()
    assert p["system"]["design_peak_load_kw"]==120.
    assert p["system"]["design_peak_source"]=="manual"
    root=tmp_path/"load"
    (root/"input"/"Cooling Load").mkdir(parents=True)
    make_load(root/"input"/"Cooling Load"/"load.csv",datetime(2026,8,1),3,60,[10.,50.,30.])
    p["load"].update(source="import",file="load.csv",active=True)
    e=SystemDialog(p,root)
    peak=e.widgets["design_peak_load_kw"]
    assert peak.value()==120.
    peak.lineEdit().clear()
    e.accept()
    assert p["system"]["design_peak_load_kw"]==50.
    assert p["system"]["design_peak_source"]=="auto"
    d.close();e.close();app.processEvents()


def test_blank_peak_audit_resolves_actual_table(tmp_path):
    root=tmp_path/"audit";p=_plant(root)
    p["system"].update(design_peak_load_kw=0.,design_peak_source="auto")
    audit_export.export(p,root)
    assert p["system"]["design_peak_load_kw"]==550.
    result=engine_adapter.calculate(root,("M0","M2"),optimizer="grid")
    assert all(row["status"]=="complete" for row in result["comparison"])
    for mode in ("M0","M2"):
        data=json.loads((root/"output"/mode/"dispatch_result.json").read_text(encoding="utf-8"))
        assert data["effective_peak_load_kw"]==550.
