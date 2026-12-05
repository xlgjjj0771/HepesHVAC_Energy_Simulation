"""V11.1 real-input M4 dispatch smoke test."""
import unittest
from engine.io.config import InputPaths, load_plant
from engine.io.load_generate import read_intervals
from engine.dispatch.control_strategies import schedule_strategy


class TestM4RealInput(unittest.TestCase):
    def test_real_input_short_window(self):
        paths = InputPaths.from_project()
        plant = load_plant(paths)
        segments, _ = read_intervals(paths.cooling_load_workbook)
        self.assertEqual(len(segments[0]), 720)
        sample = segments[0][8:11]
        result = schedule_strategy([sample], plant, 'M4', 'milp_pso')
        self.assertEqual(len(result['segments'][0]['rows']), len(sample))
        self.assertIn(result['status'], ('complete', 'partial', 'infeasible'))
