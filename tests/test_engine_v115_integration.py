"""Engine integration: project roots, GUI grading and explicit B rebuilding."""
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from app.domain import schema
from app.services import engine_adapter, engine_task, performance_service
from app.ui.device_dialog import NUMBER_FIELDS
from app.services.audit_export import PARAM_ROWS


def quality(available=True):
    return {'model_quality': {'review_required': True, 'downgrade_available': available,
        'chillers': {'CH-01': {'source_file':'test.xlsx','reasons':['four C methods failed']}}}}


def task(monkeypatch,tmp_path,answer,available=True):
    events=[];calculate=Mock()
    def run(root,*args,**kwargs):
        folder=Path(root)/'output';folder.mkdir()
        (folder/'mode_comparison.json').write_text(json.dumps({'version':'V11.11'}))
        calculate(root,*args,**kwargs)
    monkeypatch.setattr(engine_adapter,'audit',lambda root:quality(available))
    monkeypatch.setattr(engine_adapter,'calculate',run)
    monkeypatch.setattr(engine_task,'_emit',events.append)
    monkeypatch.setattr('sys.stdin',io.StringIO(answer))
    code=engine_task.main(['--root',str(tmp_path),'--modes','M0,M1'])
    return code,events,calculate


def test_task_confirmation_rebuilds_b_instead_of_accepting_c(monkeypatch,tmp_path):
    code,events,calculate=task(monkeypatch,tmp_path,'2\n')
    assert code==0
    assert calculate.call_args.kwargs['model_decision']=='downgrade_to_b'
    prompt=next(e for e in events if e['event']=='decision_required')
    assert prompt['reasons']['CH-01']['downgrade_available'] is True


@pytest.mark.parametrize('answer',['','1\n','yes\n'])
def test_task_default_is_stop(monkeypatch,tmp_path,answer):
    code,events,calculate=task(monkeypatch,tmp_path,answer)
    assert code==0 and events[-1]['event']=='cancelled'
    calculate.assert_not_called()


def test_incomplete_c_failure_cannot_offer_downgrade(monkeypatch,tmp_path):
    code,events,calculate=task(monkeypatch,tmp_path,'2\n',available=False)
    assert code==2 and events[-1]['event']=='error'
    assert all(e['event']!='decision_required' for e in events)
    calculate.assert_not_called()


def test_api_preserves_external_project_root(tmp_path,monkeypatch):
    root=tmp_path/'工程';(root/'config').mkdir(parents=True)
    settings=json.loads((engine_adapter.ENGINE_ROOT/'config/input_paths.json').read_text(encoding='utf-8'))
    (root/'config/input_paths.json').write_text(json.dumps(settings))
    called=Mock(return_value={})
    monkeypatch.setattr(engine_adapter,'preflight',called)
    engine_adapter.audit(root)
    assert called.call_args.args[0].root==root.resolve()


def test_legacy_optimizer_setting_loads_as_lionopt():
    project = schema.blank_project("旧工程")
    project["run"]["optimizer"] = "twincool"
    schema.normalize(project)
    assert project["run"]["optimizer"] == "lionOPT"


def test_gui_dense_chiller_precheck_remains_c(tmp_path):
    import csv
    path=tmp_path/'synthetic.csv'
    with path.open('w',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['冷冻水出水温度','冷却水出水温度','部分负荷率','COP','冷却水进水温度'])
        writer.writerows((t1,inlet+5*p,p*100,7.,inlet)
            for t1 in (6.,7.,8.,9.,10.) for inlet in (26.,28.,30.,32.,34.)
            for p in (.2,.3,.4,.5,.6,.8,1.))
    assert performance_service.validate(path,'chiller')['grade']=='C'


def test_highest_frequency_is_not_a_gui_or_export_setting():
    for kind in ('chw_pump','cw_pump','tower'):
        assert not any(row[0] in {'最高运行频率','最高风机频率'} for row in NUMBER_FIELDS[kind])
        assert not any(row[0] in {'最高运行频率','最高风机频率'} for row in PARAM_ROWS[kind])
    assert schema.blank_project('new')['project']['engine']=='V11.11'


def test_missing_max_frequency_does_not_fail_schema_validation():
    from app.services import project_store
    root=Path(__file__).resolve().parents[1]/'projects/示例工程'
    project=project_store.open_project(root)
    assert all(not any(key in device.get('params',{}) for key in ('最高运行频率','最高风机频率'))
               for device in project['devices'])
    schema.validate(project,root)


def test_downgrade_dialog_defaults_to_stopping(monkeypatch):
    from app.ui.main_window import MainWindow
    app=QApplication.instance() or QApplication([])
    box_info={}
    def execute(box):
        box_info['default']=box.defaultButton().text()
        box_info['buttons']=[button.text() for button in box.buttons()]
        return 0
    monkeypatch.setattr(QMessageBox,'exec',execute)
    window=MainWindow()
    try:
        window._on_decision_required({'CH':{'reasons':['failed'], 'downgrade_available':True}})
        assert box_info['default']=='停止计算'
        assert '确认降为B级并重建' in box_info['buttons']
        assert window._decision_accepted is False
    finally:
        window.dirty=False;window.close()


def test_effective_peak_takes_imported_load_maximum():
    """峰值负荷分母取设计峰值与导入负荷最大值的较大者。"""
    from engine.runner import effective_peak_load
    segments=[[{'load_kw':800.0},{'load_kw':1200.0}]]
    low={'by_row':{6:1000.0}}
    assert effective_peak_load(low,segments)==(1000.0,1200.0)
    assert low['by_row'][6]==1200.0
    high={'by_row':{6:3000.0}}
    assert effective_peak_load(high,segments)==(3000.0,3000.0)
    assert high['by_row'][6]==3000.0
