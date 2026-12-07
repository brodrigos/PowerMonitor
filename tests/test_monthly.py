"""Relatório mensal: energia acumulada por mês (gráfico de barras do dashboard)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules.power_monitor import PowerMonitor  # noqa: E402


def _record(timestamp, watts, temperature=None):
    return {
        'timestamp': timestamp,
        'total_power_watts': watts,
        'cpu_percent': 10.0,
        'gpu_percent': 0.0,
        'ram_percent': 30.0,
        'cpu_temp': temperature,
        'accuracy': 'baixa',
    }


class MonthlySummaryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.monitor = PowerMonitor({
            'storage_file': os.path.join(self.directory.name, 'history.json'),
            'sample_interval': 86400,       # lacuna tolerada: 4 dias
        })

    def test_energia_e_medias_por_mes(self):
        self.monitor.history = [
            _record('2026-10-30T12:00:00', 100.0, 50.0),
            _record('2026-10-31T12:00:00', 200.0, 70.0),
            _record('2026-11-01T12:00:00', 0.0, None),
        ]

        summary = self.monitor.get_monthly_summary()

        self.assertEqual([item['month'] for item in summary], ['2026-10', '2026-11'])
        outubro, novembro = summary

        # 24 h a 150 W em média (trapézio entre 100 W e 200 W) = 3,6 kWh.
        self.assertAlmostEqual(outubro['energy_kwh'], 3.6, places=6)
        self.assertAlmostEqual(outubro['avg_power_watts'], 150.0, places=2)
        self.assertAlmostEqual(outubro['max_power_watts'], 200.0, places=2)
        self.assertAlmostEqual(outubro['min_power_watts'], 100.0, places=2)
        self.assertAlmostEqual(outubro['avg_cpu_temp'], 60.0, places=1)
        self.assertEqual(outubro['samples'], 2)
        self.assertAlmostEqual(outubro['hours'], 24.0, places=2)

        # O intervalo entre 31/10 e 01/11 conta no mês da amostra mais nova:
        # 24 h a 100 W em média (200 W -> 0 W) = 2,4 kWh.
        self.assertAlmostEqual(novembro['energy_kwh'], 2.4, places=6)
        self.assertAlmostEqual(novembro['avg_power_watts'], 0.0, places=2)
        self.assertIsNone(novembro['avg_cpu_temp'])
        self.assertEqual(novembro['samples'], 1)

    def test_lacuna_maior_que_o_limite_nao_vira_energia(self):
        self.monitor.config['sample_interval'] = 3     # lacuna tolerada: 12 s
        self.monitor.history = [
            _record('2026-11-30T23:59:50', 300.0),
            _record('2026-12-01T00:10:00', 300.0),
        ]

        summary = self.monitor.get_monthly_summary()

        self.assertEqual([item['month'] for item in summary], ['2026-11', '2026-12'])
        self.assertEqual(sum(item['energy_kwh'] for item in summary), 0.0)

    def test_limitacao_aos_meses_mais_recentes(self):
        self.monitor.history = [
            _record('2026-09-01T00:00:00', 10.0),
            _record('2026-10-01T00:00:00', 20.0),
            _record('2026-11-01T00:00:00', 30.0),
        ]

        summary = self.monitor.get_monthly_summary(months=2)

        self.assertEqual([item['month'] for item in summary], ['2026-10', '2026-11'])

    def test_timestamps_invalidos_sao_ignorados(self):
        self.monitor.history = [
            _record('2026-11-01T00:00:00', 10.0),
            {'timestamp': 'ontem', 'total_power_watts': 999.0},
            {'total_power_watts': 999.0},
            _record('2026-11-01T00:00:10', 20.0),
        ]

        summary = self.monitor.get_monthly_summary()

        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]['samples'], 2)
        self.assertAlmostEqual(summary[0]['max_power_watts'], 20.0, places=2)

    def test_historico_vazio_devolve_lista_vazia(self):
        self.assertEqual(self.monitor.get_monthly_summary(), [])


if __name__ == '__main__':
    unittest.main()
