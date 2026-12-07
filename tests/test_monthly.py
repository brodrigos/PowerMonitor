"""Relatório mensal: energia acumulada por mês, persistida junto do histórico."""

import json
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


def _ingest(monitor, records):
    """Passa as amostras pelo mesmo caminho do coletor: totais + histórico."""
    for record in records:
        monitor._register_buckets(record)
        monitor.history.append(record)
        monitor._pending.append(record)
        monitor._last_record = record


class MonthlySummaryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'history.db')

    def monitor(self, **overrides):
        config = {
            'storage_file': self.path,
            'sample_interval': 86400,       # lacuna tolerada: 4 dias
        }
        config.update(overrides)
        return PowerMonitor(config)

    def stored_months(self, monitor):
        monitor.store.ensure()
        return monitor.store.load_buckets('month')

    def test_energia_e_medias_por_mes(self):
        monitor = self.monitor()
        _ingest(monitor, [
            _record('2026-10-30T12:00:00', 100.0, 50.0),
            _record('2026-10-31T12:00:00', 200.0, 70.0),
            _record('2026-11-01T12:00:00', 0.0, None),
        ])

        summary = monitor.get_monthly_summary()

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
        monitor = self.monitor(sample_interval=3)     # lacuna tolerada: 12 s
        _ingest(monitor, [
            _record('2026-11-30T23:59:50', 300.0),
            _record('2026-12-01T00:10:00', 300.0),
        ])

        summary = monitor.get_monthly_summary()

        self.assertEqual([item['month'] for item in summary], ['2026-11', '2026-12'])
        self.assertEqual(sum(item['energy_kwh'] for item in summary), 0.0)

    def test_limitacao_aos_meses_mais_recentes(self):
        monitor = self.monitor()
        _ingest(monitor, [
            _record('2026-09-01T00:00:00', 10.0),
            _record('2026-10-01T00:00:00', 20.0),
            _record('2026-11-01T00:00:00', 30.0),
        ])

        summary = monitor.get_monthly_summary(months=2)

        self.assertEqual([item['month'] for item in summary], ['2026-10', '2026-11'])

    def test_timestamps_invalidos_sao_ignorados(self):
        monitor = self.monitor()
        _ingest(monitor, [
            _record('2026-11-01T00:00:00', 10.0),
            {'timestamp': 'ontem', 'total_power_watts': 999.0},
            {'total_power_watts': 999.0},
            _record('2026-11-01T00:00:10', 20.0),
        ])

        summary = monitor.get_monthly_summary()

        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]['samples'], 2)
        self.assertAlmostEqual(summary[0]['max_power_watts'], 20.0, places=2)
        self.assertAlmostEqual(summary[0]['min_power_watts'], 10.0, places=2)

    def test_historico_vazio_devolve_lista_vazia(self):
        self.assertEqual(self.monitor().get_monthly_summary(), [])

    def test_totais_sobrevivem_ao_limite_de_amostras(self):
        monitor = self.monitor(max_records=2)
        _ingest(monitor, [
            _record('2026-10-31T12:00:00', 100.0),
            _record('2026-10-31T12:00:10', 200.0),
            _record('2026-10-31T12:00:20', 300.0),
        ])
        monitor._save_history()

        # O banco só guarda as 2 amostras mais recentes...
        self.assertEqual(len(self.stored_months(monitor)), 1)
        self.assertEqual(len(monitor.store.load_samples()), 2)
        esperado = monitor.get_monthly_summary()

        # ...mas o total do mês continua inteiro depois de reabrir o app.
        reaberto = self.monitor(max_records=2)
        reaberto._load_history()

        self.assertEqual(len(reaberto.get_history()), 2)
        self.assertEqual(reaberto.get_monthly_summary(), esperado)
        outubro = reaberto.get_monthly_summary()[0]
        self.assertEqual(outubro['samples'], 3)
        # 10 s a 150 W + 10 s a 250 W (trapézio) = 0,001111 kWh.
        self.assertAlmostEqual(outubro['energy_kwh'], 4000.0 / 3_600_000.0, places=6)

    def test_arquivo_antigo_sem_totais_mensais_e_reconstruido(self):
        legacy = os.path.join(self.directory.name, 'consumption_history.json')
        payload = {
            'version': 2,
            'energy_kwh': 0.0,
            'records': [
                _record('2026-11-30T23:00:00', 100.0),
                _record('2026-12-01T00:00:00', 300.0),
            ],
        }
        with open(legacy, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)

        monitor = self.monitor()
        monitor._load_history()

        summary = monitor.get_monthly_summary()
        self.assertEqual([item['month'] for item in summary], ['2026-11', '2026-12'])
        # 1 h a 200 W em média = 0,2 kWh, contada no mês da amostra mais nova.
        self.assertAlmostEqual(summary[1]['energy_kwh'], 0.2, places=6)

    def test_dois_processos_nao_apagam_os_meses_um_do_outro(self):
        interface = self.monitor()
        _ingest(interface, [
            _record('2026-10-01T00:00:00', 100.0),
            _record('2026-10-01T01:00:00', 100.0),
        ])
        interface._save_history()

        servico = self.monitor()
        _ingest(servico, [
            _record('2026-12-01T00:00:00', 100.0),
            _record('2026-12-01T01:00:00', 100.0),
        ])
        servico._save_history()

        interface._save_history()

        self.assertEqual(sorted(self.stored_months(interface)), ['2026-10', '2026-12'])

    def test_limpar_historico_limpa_os_totais_mensais(self):
        monitor = self.monitor()
        _ingest(monitor, [
            _record('2026-10-01T00:00:00', 100.0),
            _record('2026-10-01T01:00:00', 100.0),
        ])
        monitor._save_history()

        monitor.reset_history()

        self.assertEqual(self.stored_months(monitor), {})
        self.assertEqual(monitor.store.load_samples(), [])
        self.assertEqual(monitor.get_monthly_summary(), [])
        self.assertEqual(monitor.get_daily_summary(), [])

    def test_importacao_de_csv_nao_move_o_cursor_das_amostras_vivas(self):
        monitor = self.monitor()
        _ingest(monitor, [
            _record('2026-12-01T10:00:00', 100.0),
            _record('2026-12-01T10:00:10', 100.0),
        ])

        # CSV de outubro chega depois das amostras vivas de dezembro.
        monitor.add_records([
            _record('2026-10-01T00:00:00', 10.0),
            _record('2026-10-01T01:00:00', 20.0),
        ])
        _ingest(monitor, [_record('2026-12-01T10:00:20', 100.0)])

        dezembro = monitor.get_monthly_summary()[-1]
        self.assertEqual(dezembro['month'], '2026-12')
        # Dois intervalos de 10 s a 100 W (0,000556 kWh no total), medidos a
        # partir da amostra viva e não da última importada (outubro).
        self.assertAlmostEqual(dezembro['energy_kwh'], 2000.0 / 3_600_000.0, places=6)


if __name__ == '__main__':
    unittest.main()
