"""M0 fixed-auxiliary overrides, M1 inheritance and M0-aligned comparisons."""
from copy import deepcopy
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine.io.config import InputPaths,load_plant
from engine.io.load_generate import read_intervals
from engine.dispatch.control_strategies import (MODES,mode_plant,fixed_mode,input_issues,
    initial_states,choose,overload_setpoints,overload_search_plant,schedule_strategy)
from engine.dispatch.flow_allocation import header_chillers
from engine.runner import compare_results,run_modes


class M0Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths=InputPaths.from_project();cls.plant=load_plant(cls.paths)

    def test_registered_and_overrides_do_not_mutate_other_modes(self):
        self.assertIn('M0',MODES)
        before=deepcopy(self.plant)
        p=mode_plant(self.plant,'M0')
        self.assertEqual(p['strategy_controls']['M0']['chw_supply_fixed_c'],self.plant['by_row'][10])
        self.assertEqual(p['strategy_controls']['M0']['cw_delta_c'],5.)
        self.assertEqual(p['strategy_controls']['M0']['cw_inlet_rule'],'湿球温度+最小逼近度')
        self.assertEqual(p['chw_flow_control']['mode'],'负荷-流量模型')
        self.assertAlmostEqual(p['chw_flow_control']['alpha'],.32)
        for key,d in p['equipment'].items():
            if d['kind'] in {'冷冻水泵','冷却水泵'}:self.assertEqual(d['是否采用变频水泵'],'否')
            if d['kind']=='冷却塔':self.assertEqual(d['风机是否变频'],'否')
            if d['kind']!='主机':
                self.assertEqual(self.plant['equipment'][key],before['equipment'][key])

    def test_forced_controls_cannot_be_replaced_by_strategy_values(self):
        p=deepcopy(self.plant)
        p['strategy_controls']['M0']={'chw_supply_fixed_c':9.,'cw_delta_c':9.,'cw_inlet_rule':40.}
        p=mode_plant(p,'M0')
        self.assertEqual(p['strategy_controls']['M0']['chw_supply_fixed_c'],self.plant['by_row'][10])
        self.assertEqual(p['strategy_controls']['M0']['cw_delta_c'],5.)

    def test_overload_raises_m0_supply_and_keeps_fixed_frequency_flow_mode(self):
        p=mode_plant(self.plant,'M0')
        capacity=sum(d['额定制冷量'] for d in p['equipment'].values() if d['kind']=='主机')
        s=overload_setpoints({'load_kw':10000.},p)
        q=overload_search_plant(p,'M0',s)
        self.assertAlmostEqual(s['overload_supply_c'],p['by_row'][10]*(10000./capacity)**1.5)
        self.assertGreater(s['overload_supply_c'],p['by_row'][10])
        self.assertEqual(q['strategy_controls']['M0']['chw_supply_fixed_c'],s['overload_supply_c'])
        self.assertEqual(q['strategy_controls']['M0']['cw_delta_c'],5.)
        self.assertEqual(q['chw_flow_control']['mode'],'负荷-流量模型')
        self.assertEqual(q['by_row'][6],s['available_capacity_kw'])
        for d in q['equipment'].values():
            if d['kind']=='主机':
                self.assertGreaterEqual(d['model_runtime_bounds']['t1_c'][1],s['overload_supply_c'])
            if d['kind'] in {'冷冻水泵','冷却水泵'}:
                self.assertEqual(d['是否采用变频水泵'],'否')

    def test_cooling_delta_target_five_keeps_m1_feasibility_search(self):
        p=mode_plant(self.plant,'M0')
        groups=[d for d in p['equipment'].values() if d['kind']=='主机']
        with patch('engine.dispatch.control_strategies._fixed_mode_with_settings',return_value=None) as trial:
            fixed_mode({'load_kw':1500.},groups,[500.]*3,p,'M0',initial_states(p))
        self.assertTrue(trial.called)
        values=[c.args[3]['strategy_controls']['M0']['cw_delta_c'] for c in trial.call_args_list]
        self.assertEqual(values[0],5.)
        self.assertTrue(all(0<v<=p['by_row'][17] for v in values))
        self.assertEqual(p['strategy_controls']['M0']['cw_delta_c'],5.)

    def test_m0_supply_follows_configured_lower_bound(self):
        p=deepcopy(self.plant);p['by_row'][10]=8.
        self.assertEqual(mode_plant(p,'M0')['strategy_controls']['M0']['chw_supply_fixed_c'],8.)
        self.assertFalse(any('安全边界' in issue for issue in input_issues(p,'M0')))
        p['by_row'][10]=9.5
        self.assertTrue(any('安全边界' in issue for issue in input_issues(p,'M0')))

    def test_header_allocation_includes_off_chillers_like_m1(self):
        p=mode_plant(self.plant,'M0');p['topology']={**p['topology'],'paired_pump':'公共母管自由组合'}
        chillers=[d for d in p['equipment'].values() if d['kind']=='主机']
        self.assertEqual(len(header_chillers(chillers[:1],p,'paired_pump')),len(chillers))

    def test_m0_initial_staging_uses_m1_priority(self):
        p=mode_plant(self.plant,'M0');states=initial_states(p)
        ids=[d['id'] for d in p['equipment'].values() if d['kind']=='主机']
        def candidate(active):
            return {'chillers':active,'duty':1.,'running_energy_kwh':1.,'chw_pumps':{},'cw_pumps':{},'towers':{},'flags':[]}
        choices=[candidate(ids[:1]),candidate(ids)]
        with patch('engine.dispatch.control_strategies.transition',return_value=(states,[])), \
             patch('engine.dispatch.control_strategies.startup_full_power_kw',return_value=0.):
            selected=choose(choices,p,states,{'hours':1.},'M0')
        self.assertEqual(selected[1]['chillers'],ids)

    def result(self,energies,warn=()):
        rows=[{'time':str(i),'hours':1.,'interval_energy_kwh':e,**({'warning':{'message':'bad'}} if i in warn else {})}
              for i,e in enumerate(energies)]
        return {'segments':[{'rows':rows}],'warnings':[],'status':'complete',
                'total_energy_kwh':sum(energies),'valid_intervals':len(rows)-len(warn)}

    def test_comparison_uses_aligned_m0_energy(self):
        rows,keys=compare_results({'M0':self.result([10.,20.,30.]),'M1':self.result([8.,16.,12.],(2,))})
        self.assertEqual(len(keys),2)
        self.assertEqual(rows[1]['aligned_m0_energy_kwh'],30.)
        self.assertAlmostEqual(rows[1]['saving_vs_m0_pct'],20.)
        self.assertEqual(rows[0]['saving_vs_m0_pct'],0.)
        self.assertNotIn('saving_vs_m1_pct',rows[1])

    def test_missing_or_zero_baseline_does_not_fall_back_to_m1(self):
        for results in ({'M1':self.result([8.])}, {'M0':self.result([0.]),'M1':self.result([8.])}):
            rows,_=compare_results(results)
            self.assertIsNone(rows[-1]['saving_vs_m0_pct'])

    def test_comparison_request_automatically_adds_m0(self):
        with TemporaryDirectory() as directory:
            paths=SimpleNamespace(root=Path(directory),cooling_load_workbook=self.paths.cooling_load_workbook)
            with patch('engine.runner.load_plant',return_value=self.plant), \
                 patch('engine.runner.resolve_model_decision',return_value=({},'passed')), \
                 patch('engine.runner.read_intervals',return_value=([[{'hours':1.}]],[])), \
                 patch('engine.runner.schedule_strategy',side_effect=RuntimeError('first mode')) as scheduled:
                with self.assertRaisesRegex(RuntimeError,'first mode'):run_modes(paths,('M1','M2'))
            self.assertEqual(scheduled.call_args.args[2],'M0')

    def test_explicit_single_mode_is_not_expanded(self):
        with TemporaryDirectory() as directory:
            paths=SimpleNamespace(root=Path(directory),cooling_load_workbook=self.paths.cooling_load_workbook)
            with patch('engine.runner.load_plant',return_value=self.plant), \
                 patch('engine.runner.resolve_model_decision',return_value=({},'passed')), \
                 patch('engine.runner.read_intervals',return_value=([[{'hours':1.}]],[])), \
                 patch('engine.runner.schedule_strategy',side_effect=RuntimeError('single')) as scheduled:
                with self.assertRaisesRegex(RuntimeError,'single'):run_modes(paths,('M1',))
            self.assertEqual(scheduled.call_args.args[2],'M1')

    def test_real_operating_point_obeys_m0_controls(self):
        from engine.models.power_models import tower_min_approach_c
        segments,_=read_intervals(self.paths.cooling_load_workbook,minimum_hours=.25)
        row=next(r for s in segments for r in s if r['load_kw']>0)
        result=schedule_strategy([[row]],deepcopy(self.plant),'M0')
        self.assertEqual(result['valid_intervals'],1)
        actual=result['segments'][0]['rows'][0]
        self.assertEqual(actual['chw_supply_c'],self.plant['by_row'][10])
        self.assertEqual(actual['cw_delta_target_c'],5.)
        self.assertAlmostEqual(actual['cw_inlet_target_c'],row['wet_bulb_c']+
            tower_min_approach_c(row['wet_bulb_c'],self.plant['tower_capacity_ratio']))
        self.assertAlmostEqual(actual['chw_branch_flow_m3h'],self.plant['by_row'][18]*
            (row['load_kw']/self.plant['by_row'][6])**.32)
        self.assertTrue(all(isclose(p['frequency_hz'],50.) for side in ('chw_pumps','cw_pumps','towers')
                            for p in actual[side].values()))


if __name__=='__main__':unittest.main()
