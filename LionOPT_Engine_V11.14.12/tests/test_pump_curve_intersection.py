import unittest
from engine.models.pump_lookup import solve_curve_intersection


class TestPumpCurveIntersection(unittest.TestCase):
    def setUp(self):
        self.pump = dict(id="P1", model_grade="B", points=[(50., 30., 5.), (100., 25., 10.), (150., 15., 15.)],
                         operating_flow_m3h_50hz=[50., 150.], efficiency_points=[(50., .7, 0.), (100., .8, 0.), (150., .7, 0.)],
                         是否采用变频水泵="是", 最低运行频率=30.,
                         变频专用电机="是")

    def test_intersection(self):
        result = solve_curve_intersection(self.pump, 1., 5., .002)
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["flow_m3h"], 100., places=5)
        self.assertAlmostEqual(result["head_m"], 25., places=5)

    def test_variable_speed(self):
        result = solve_curve_intersection(self.pump, .8, 3.2, .002)
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["flow_m3h"], 80., places=5)

    def test_no_intersection(self):
        self.assertIsNone(solve_curve_intersection(self.pump, 1., 100., .002))

    def test_frequency_limit(self):
        self.assertIsNone(solve_curve_intersection(self.pump, .5, 5., .002))

    def test_no_extrapolation(self):
        self.assertIsNone(solve_curve_intersection(self.pump, 1., 0., 0.))


if __name__ == "__main__":
    unittest.main()
