"""Totais diários e custo da energia (preço do kWh em qualquer moeda)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules.power_monitor import PowerMonitor  # noqa: E402


def _record(timestamp, watts):
    return {'timestamp': timestamp, 'total_power_watts': watts, 'cpu_temp': None,
            'cpu_percent': 5.0, 'gpu_percent': 0.0, 'ram_percent': 20.0}


class DailyTotalsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, 'history.db')

    def monitor(self, **overrides):
        config = {'storage_file': self.path, 'sample_interval': 86400}
        config.update(overrides)
        return PowerMonitor(config)

    def _ingest(self, monitor, records):
        for record in records:
            monitor._register_buckets(record)
            monitor.history.append(record)
            monitor._pending.append(record)
            monitor._last_record = record

    def test_diario_separa_por_dia(self):
        monitor = self.monitor()
        self._ingest(monitor, [
            _record('2026-12-01T23:00:00', 100.0),
            _record('2026-12-02T00:00:00', 300.0),
            _record('2026-12-02T01:00:00', 100.0),
        ])

        summary = monitor.get_daily_summary()

        self.assertEqual([item['date'] for item in summary], ['2026-12-01', '2026-12-02'])
        # O primeiro dia só tem a amostra inicial: a energia do intervalo entre
        # 23:00 e 00:00 é contada no dia da amostra mais nova (12-02).
        self.assertAlmostEqual(summary[0]['energy_kwh'], 0.0, places=6)
        # 1 h a 200 W (100 -> 300) + 1 h a 200 W (300 -> 100) = 0,4 kWh.
        self.assertAlmostEqual(summary[1]['energy_kwh'], 0.4, places=6)
        self.assertEqual(summary[1]['samples'], 2)

    def test_diario_limitado_aos_ultimos_dias(self):
        monitor = self.monitor()
        self._ingest(monitor, [
            _record('2026-11-28T12:00:00', 10.0),
            _record('2026-11-29T12:00:00', 10.0),
            _record('2026-11-30T12:00:00', 10.0),
        ])

        self.assertEqual([item['date'] for item in monitor.get_daily_summary(days=2)],
                         ['2026-11-29', '2026-11-30'])

    def test_diario_persiste_e_mes_e_dia_convivem(self):
        monitor = self.monitor()
        self._ingest(monitor, [
            _record('2026-12-01T23:00:00', 100.0),
            _record('2026-12-02T00:00:00', 100.0),
        ])
        monitor._save_history()

        reaberto = self.monitor()
        reaberto._load_history()

        self.assertEqual([item['date'] for item in reaberto.get_daily_summary()],
                         ['2026-12-01', '2026-12-02'])
        self.assertEqual([item['month'] for item in reaberto.get_monthly_summary()],
                         ['2026-12'])
        self.assertAlmostEqual(reaberto.get_monthly_summary()[0]['energy_kwh'],
                               sum(item['energy_kwh'] for item in reaberto.get_daily_summary()),
                               places=6)

    def test_stats_trazem_o_dia_atual(self):
        monitor = self.monitor()
        self._ingest(monitor, [_record('2026-12-02T00:00:00', 100.0)])

        today = monitor.get_statistics()['today']

        self.assertEqual(len(today['date']), 10)
        self.assertIn('energy_kwh', today)
        self.assertIsNone(today['cost'])       # ainda sem preço do kWh


class CostTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, 'history.db')

    def monitor(self, cost=None):
        config = {'storage_file': self.path, 'sample_interval': 86400}
        if cost is not None:
            config['cost'] = cost
        return PowerMonitor(config)

    def _ingest(self, monitor, records):
        for record in records:
            monitor._register_buckets(record)
            monitor.history.append(record)
            monitor._pending.append(record)
            monitor._last_record = record

    def test_padrao_e_usd_e_sem_preco(self):
        monitor = self.monitor()

        self.assertEqual(monitor.currency, {'code': 'USD', 'symbol': '$'})
        self.assertEqual(monitor.price_per_kwh, 0.0)
        self.assertIsNone(monitor.get_statistics()['total_cost'])

    def test_custo_em_outra_moeda(self):
        monitor = self.monitor()
        cost = monitor.set_cost(0.25, 'EUR', '')

        self.assertEqual(cost['currency'], {'code': 'EUR', 'symbol': '€'})
        self._ingest(monitor, [
            _record('2026-12-01T23:00:00', 100.0),
            _record('2026-12-02T00:00:00', 100.0),
        ])

        # 0,1 kWh a 0,25 EUR/kWh = 0,025 EUR (o intervalo todo no dia 2).
        self.assertAlmostEqual(monitor.get_monthly_summary()[0]['cost'], 0.025, places=6)
        self.assertAlmostEqual(monitor.get_daily_summary()[0]['cost'], 0.0, places=6)
        self.assertAlmostEqual(monitor.get_daily_summary()[1]['cost'], 0.025, places=6)
        # O total da sessão usa o contador vitalício (`energy_kwh`), que o
        # coletor soma em `_accumulate_energy` — aqui ele é informado à mão.
        monitor.energy_kwh = 0.1
        self.assertAlmostEqual(monitor.get_statistics()['total_cost'], 0.025, places=6)
        self.assertEqual(monitor.get_statistics()['currency']['code'], 'EUR')

    def test_moeda_sem_simbolo_usa_o_padrao_do_codigo(self):
        monitor = self.monitor()

        self.assertEqual(monitor.set_cost(1.0, 'BRL', '')['currency'],
                         {'code': 'BRL', 'symbol': 'R$'})
        self.assertEqual(monitor.set_cost(1.0, 'JPY', '')['currency'],
                         {'code': 'JPY', 'symbol': '¥'})
        # Código fora do ISO 4217 cai para USD em vez de quebrar a formatação.
        self.assertEqual(monitor.set_cost(1.0, 'reais', '')['currency']['code'], 'USD')

    def test_custo_vem_da_configuracao(self):
        monitor = self.monitor(cost={'price_per_kwh': 0.5,
                                     'currency': {'code': 'gbp', 'symbol': ''}})

        self.assertEqual(monitor.currency, {'code': 'GBP', 'symbol': '£'})
        self.assertAlmostEqual(monitor._cost(2.0), 1.0, places=6)

    def test_preco_negativo_nao_inventa_valor(self):
        monitor = self.monitor()
        monitor.set_cost(-3.0, 'USD', '')

        self.assertEqual(monitor.price_per_kwh, 0.0)
        self.assertIsNone(monitor._cost(1.0))

    def test_mudar_o_preco_nao_reescreve_o_custo_ja_contabilizado(self):
        """Cada intervalo entra no preço da sua época, não no preço atual."""
        monitor = self.monitor()
        monitor.set_cost(0.25, 'EUR', '')
        self._ingest(monitor, [
            _record('2026-12-01T23:00:00', 100.0),
            _record('2026-12-02T00:00:00', 100.0),
        ])
        # 0,1 kWh a 0,25 EUR/kWh.
        self.assertAlmostEqual(monitor.get_monthly_summary()[0]['cost'], 0.025, places=6)

        monitor.set_cost(0.50, 'EUR', '')
        self._ingest(monitor, [_record('2026-12-02T01:00:00', 100.0)])

        # O intervalo novo (1 h a 100 W = 0,1 kWh) entra a 0,50 EUR; o anterior
        # continua valendo 0,025 EUR mesmo com o preço já em 0,50.
        monthly = monitor.get_monthly_summary()[0]
        self.assertAlmostEqual(monthly['cost'], 0.075, places=6)
        self.assertEqual(monthly['currency'], 'EUR')
        self.assertAlmostEqual(monitor.get_daily_summary()[1]['cost'], 0.075, places=6)

    def test_custo_por_periodo_sobrevive_ao_reinicio(self):
        monitor = self.monitor()
        monitor.set_cost(0.30, 'EUR', '')
        self._ingest(monitor, [
            _record('2026-12-01T23:00:00', 100.0),
            _record('2026-12-02T00:00:00', 100.0),
        ])
        monitor._save_history()

        reaberto = self.monitor()
        reaberto._load_history()
        reaberto.set_cost(0.90, 'EUR', '')      # preço novo só vale daqui para frente

        self.assertAlmostEqual(reaberto.get_monthly_summary()[0]['cost'], 0.03, places=6)
        self.assertAlmostEqual(reaberto.get_daily_summary()[1]['cost'], 0.03, places=6)

    def test_periodo_sem_custo_gravado_usa_o_preco_atual(self):
        """Buckets de banco antigo (sem currency) mantêm o cálculo anterior."""
        monitor = self.monitor()
        monitor.set_cost(0.4, 'USD', '')
        antigo = {'key': '2026-01', 'energy_kwh': 2.0, 'samples': 4, 'power_sum': 400.0,
                  'max_power_watts': 120.0, 'min_power_watts': 80.0, 'temp_sum': 0.0,
                  'temp_count': 0, 'seconds': 3600.0, 'cost': 0.0, 'currency': None}

        self.assertAlmostEqual(monitor._bucket_cost(antigo, 2.0), 0.8, places=6)
        # Período com moeda gravada ignora o preço atual.
        novo = dict(antigo, currency='EUR', cost=0.5)
        self.assertAlmostEqual(monitor._bucket_cost(novo, 2.0), 0.5, places=6)

    def test_total_usa_o_custo_dos_meses_quando_ele_existe(self):
        monitor = self.monitor()
        monitor.set_cost(0.25, 'EUR', '')
        self._ingest(monitor, [
            _record('2026-12-01T23:00:00', 100.0),
            _record('2026-12-02T00:00:00', 100.0),
        ])
        monitor.energy_kwh = 0.1
        monitor.set_cost(9.99, 'EUR', '')

        # O total continua sendo o custo real dos períodos, não 0,1 × 9,99.
        self.assertAlmostEqual(monitor.get_statistics()['total_cost'], 0.025, places=6)


if __name__ == '__main__':
    unittest.main()
