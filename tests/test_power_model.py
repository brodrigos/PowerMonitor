"""Testes do modelo de potência (sem hardware, sem GUI).

Executar: python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.power_model import (  # noqa: E402
    PowerModel,
    fit_calibration,
    psu_efficiency,
)


def make_model(**overrides):
    profile = {
        'cpu': {'name': 'CPU de teste', 'tdp_watts': 100.0},
        'gpu': {'name': 'GPU de teste', 'tdp_watts': 200.0, 'integrated': False},
        'ram_gb': 16.0,
        'ssd_count': 1,
        'hdd_count': 0,
        'fan_count': 3,
        'psu': {'watts': 550.0, 'rating': 'gold'},
        'monitor_watts': 0.0,
    }
    for key, value in overrides.items():
        if isinstance(value, dict):
            profile.setdefault(key, {}).update(value)
        else:
            profile[key] = value
    return PowerModel(profile)


class PsuEfficiencyTests(unittest.TestCase):
    def test_peak_near_half_load(self):
        self.assertAlmostEqual(psu_efficiency('gold', 0.5), 0.90, places=2)

    def test_worse_at_low_load(self):
        self.assertLess(psu_efficiency('bronze', 0.10), psu_efficiency('bronze', 0.50))

    def test_monotonic_in_rating(self):
        self.assertLess(psu_efficiency('bronze', 0.5), psu_efficiency('platinum', 0.5))

    def test_alias_and_unknown_rating(self):
        self.assertEqual(psu_efficiency('80+ Gold', 0.5), psu_efficiency('gold', 0.5))
        self.assertGreater(psu_efficiency('marca desconhecida', 0.5), 0.7)


class PowerEstimateTests(unittest.TestCase):
    def test_idle_is_not_zero(self):
        estimate = make_model().estimate(cpu_percent=0.0, gpu_percent=0.0)
        self.assertGreater(estimate['cpu_watts'], 0.0)
        self.assertGreater(estimate['ac_watts'], 20.0)

    def test_monotonic_with_load(self):
        model = make_model()
        powers = [model.estimate(cpu_percent=load, gpu_percent=0)['ac_watts']
                  for load in (0, 25, 50, 75, 100)]
        self.assertEqual(powers, sorted(powers))

    def test_full_load_reaches_cpu_tdp(self):
        model = make_model()
        model._gpu_watts = lambda *args, **kwargs: (0.0, 'none')  # isola a CPU
        estimate = model.estimate(cpu_percent=100.0)
        self.assertGreaterEqual(estimate['cpu_watts'], 95.0)
        self.assertLessEqual(estimate['cpu_watts'], 105.0)

    def test_ac_is_higher_than_dc_through_psu(self):
        estimate = make_model().estimate(cpu_percent=80, gpu_percent=90)
        self.assertGreater(estimate['ac_watts'], estimate['dc_watts'])
        self.assertLess(estimate['psu_efficiency'], 1.0)

    def test_measured_values_take_precedence(self):
        model = make_model()
        estimate = model.estimate(cpu_percent=10, cpu_package_watts=42.0,
                                  gpu_percent=10, gpu_watts=55.0)
        self.assertEqual(estimate['cpu_watts'], 42.0)
        self.assertEqual(estimate['gpu_watts'], 55.0)
        self.assertEqual(estimate['sources'], {'cpu': 'rapl', 'gpu': 'sensor'})
        self.assertEqual(estimate['confidence'], 'alta')

    def test_integrated_gpu_adds_nothing_when_package_measured(self):
        model = make_model(gpu={'tdp_watts': 0.0, 'integrated': True})
        estimate = model.estimate(cpu_percent=50, cpu_package_watts=30.0, gpu_percent=60)
        self.assertEqual(estimate['gpu_watts'], 0.0)

    def test_monitor_watts_added_on_top(self):
        base = make_model().estimate(cpu_percent=50)['ac_watts']
        with_monitor = make_model(monitor_watts=30.0).estimate(cpu_percent=50)['ac_watts']
        self.assertAlmostEqual(with_monitor - base, 30.0, places=1)

    def test_battery_skips_psu_losses(self):
        model = make_model()
        on_ac = model.estimate(cpu_percent=50)['ac_watts']
        on_battery = model.estimate(cpu_percent=50, on_battery=True)['ac_watts']
        self.assertLess(on_battery, on_ac)


class CalibrationTests(unittest.TestCase):
    def test_fit_recovers_linear_correction(self):
        truth = [(60.0, 82.0), (150.0, 190.0), (300.0, 370.0)]
        fit = fit_calibration(truth)
        self.assertIsNotNone(fit)
        self.assertAlmostEqual(fit['scale'], 1.2, delta=0.02)
        self.assertAlmostEqual(fit['offset_watts'], 10.0, delta=3.0)
        self.assertGreater(fit['r2'], 0.99)

    def test_fit_needs_two_points(self):
        self.assertIsNone(fit_calibration([(100.0, 120.0)]))

    def test_calibration_applied_to_estimate(self):
        model = make_model()
        reference = model.estimate(cpu_percent=50)['ac_watts']
        model.set_calibration(1.10, 5.0)
        calibrated = model.estimate(cpu_percent=50)['ac_watts']
        self.assertAlmostEqual(calibrated, reference * 1.10 + 5.0, places=1)
        self.assertTrue(model.estimate(cpu_percent=50)['calibrated'])


if __name__ == '__main__':
    unittest.main()
