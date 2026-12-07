"""Calibração automática: só aplica com amostra, spread, R² e ganho suficientes."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.auto_calibration import AutoCalibrator  # noqa: E402
from modules.power_monitor import PowerMonitor  # noqa: E402


def _pairs(count, scale=1.2, offset=5.0, start=40.0, step=2.0):
    points = []
    for index in range(count):
        model = start + index * step
        points.append((model, model * scale + offset))
    return points


class AutoCalibratorTests(unittest.TestCase):
    def calibrator(self, **overrides):
        config = {'min_pairs': 10, 'min_r2': 0.9, 'min_gain': 0.05,
                  'min_spread_watts': 40.0, 'max_pairs': 500}
        config.update(overrides)
        return AutoCalibrator(config)

    def test_sem_pares_suficientes_nao_propoe(self):
        calibrator = self.calibrator()
        for model, measured in _pairs(5):
            calibrator.add_pair(model, measured)

        self.assertIsNone(calibrator.propose({'scale': 1.0, 'offset_watts': 0.0}))

    def test_sem_variedade_de_carga_nao_propoe(self):
        calibrator = self.calibrator()
        for index in range(20):
            # 20 pares, mas todos entre 40 e 45 W: uma reta instável.
            calibrator.add_pair(40.0 + index * 0.2, 40.0 + index * 0.2)

        self.assertIsNone(calibrator.propose({'scale': 1.0, 'offset_watts': 0.0}))

    def test_ajuste_bom_e_proposto(self):
        calibrator = self.calibrator()
        for model, measured in _pairs(60):
            calibrator.add_pair(model, measured)

        proposal = calibrator.propose({'scale': 1.0, 'offset_watts': 0.0})

        self.assertIsNotNone(proposal)
        self.assertAlmostEqual(proposal['scale'], 1.2, places=2)
        self.assertAlmostEqual(proposal['offset_watts'], 5.0, places=2)
        self.assertGreater(proposal['r2'], 0.99)
        self.assertGreater(proposal['gain'], 0.5)

    def test_ruido_alto_nao_propoe(self):
        calibrator = self.calibrator()
        for index in range(60):
            model = 40.0 + index * 2.0
            measured = (model * 1.2 + 5.0) * (2.0 if index % 2 else 0.2)
            calibrator.add_pair(model, measured)

        self.assertIsNone(calibrator.propose({'scale': 1.0, 'offset_watts': 0.0}))

    def test_calibracao_atual_melhor_que_o_ajuste_nao_e_trocada(self):
        calibrator = self.calibrator()
        for model, measured in _pairs(60):
            calibrator.add_pair(model, measured)

        # Já calibrado exatamente: ganho zero.
        self.assertIsNone(calibrator.propose({'scale': 1.2, 'offset_watts': 5.0}))

    def test_pares_invalidos_sao_ignorados(self):
        calibrator = self.calibrator()

        self.assertIsNone(calibrator.add_pair('abc', 10))
        self.assertIsNone(calibrator.add_pair(-1.0, 10))
        self.assertIsNone(calibrator.add_pair(0.0, 10))
        self.assertEqual(calibrator.pairs, [])

    def test_limite_de_pares_mantem_os_mais_recentes(self):
        calibrator = self.calibrator(max_pairs=5)
        for index in range(9):
            calibrator.add_pair(40.0 + index, 40.0 + index)

        self.assertEqual(len(calibrator.pairs), 5)
        self.assertAlmostEqual(calibrator.pairs[-1][0], 48.0, places=3)

    def test_respeita_o_intervalo_minimo_entre_aplicacoes(self):
        calibrator = self.calibrator(apply_every=3600)

        self.assertTrue(calibrator.can_apply(1000.0, None))
        self.assertFalse(calibrator.can_apply(1200.0, 1000.0))
        self.assertTrue(calibrator.can_apply(5000.0, 1000.0))


class MonitorCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def monitor(self, pairs_config=None):
        monitor = PowerMonitor({
            'storage_file': os.path.join(self.directory.name, 'calibracao.db'),
            'auto_calibration': pairs_config or {}})
        self.addCleanup(monitor.store.close)
        return monitor

    def test_estimativa_expoe_a_potencia_crua(self):
        monitor = self.monitor()
        monitor.model.set_calibration(1.5, 10.0)

        estimate = monitor.model.estimate(cpu_percent=50.0)

        self.assertIn('ac_watts_raw', estimate)
        self.assertLess(estimate['ac_watts_raw'], estimate['ac_watts'])

    def test_feed_aplica_quando_as_travas_sao_atingidas(self):
        applied = []
        monitor = self.monitor({'min_pairs': 10, 'min_r2': 0.9, 'min_gain': 0.05,
                                'min_spread_watts': 40.0})
        monitor.calibration_sink = applied.append

        for index in range(60):
            raw = 40.0 + index * 3.0
            monitor._feed_calibration({'ac_watts_raw': raw},
                                      raw * 1.1 + 2.0)

        self.assertEqual(len(applied), 1)
        self.assertAlmostEqual(applied[0]['scale'], 1.1, places=2)
        self.assertAlmostEqual(applied[0]['offset_watts'], 2.0, places=2)
        self.assertEqual(applied[0]['source'], 'smart_plug')
        self.assertAlmostEqual(monitor.model.calibration['scale'], 1.1, places=2)

    def test_erro_ao_persistir_nao_quebra_a_coleta(self):
        monitor = self.monitor({'min_pairs': 10, 'min_r2': 0.9, 'min_gain': 0.05,
                                'min_spread_watts': 40.0})

        def sink(calibration):
            raise OSError('disco cheio')

        monitor.calibration_sink = sink
        for index in range(60):
            raw = 40.0 + index * 3.0
            monitor._feed_calibration({'ac_watts_raw': raw}, raw * 1.1 + 2.0)

        self.assertIn('disco cheio', monitor.calibrator.last_error)
        self.assertAlmostEqual(monitor.model.calibration['scale'], 1.1, places=2)


if __name__ == '__main__':
    unittest.main()
