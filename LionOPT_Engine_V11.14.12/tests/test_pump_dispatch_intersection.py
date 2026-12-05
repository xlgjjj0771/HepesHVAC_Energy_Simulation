"""Regression: all pump dispatch paths use the shared verified solver."""
import unittest
from engine.models.pump_lookup import solve_pump

class TestPumpDispatchIntersection(unittest.TestCase):
    def setUp(self):
        self.pump = dict(id='P1', model_grade='B', points=[(50.,30.,5.),(100.,25.,10.),(150.,15.,15.)], operating_flow_m3h_50hz=[50.,150.], efficiency_points=[(50.,.7,0.),(100.,.8,0.),(150.,.7,0.)], 是否采用变频水泵='是', 最低运行频率=30., 变频专用电机='是')
    def test_valve_controlled_equilibrium(self):
        point=solve_pump(self.pump,100.,20.)
        self.assertIsNotNone(point)
        self.assertTrue(point['system_intersection_verified'])
        self.assertGreaterEqual(point['head_m'],20.-0.03)
    def test_unfeasible_head(self):
        self.assertIsNone(solve_pump(self.pump,100.,100.))
    def test_unfeasible_flow(self):
        self.assertIsNone(solve_pump(self.pump,200.,20.))
