"""Histórico em SQLite: somente agregados de hora, dia e mês.

A tabela `samples` existe apenas para migrar bancos antigos; depois da
migração ela fica vazia. Os testes abaixo verificam justamente que nenhuma
amostra crua é gravada e que os agregados sobrevivem a reinícios e retenção.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules.power_monitor import PowerMonitor  # noqa: E402


def _record(timestamp, watts):
    return {'timestamp': timestamp, 'total_power_watts': watts,
            'cpu_percent': 10.0, 'gpu_percent': 0.0, 'ram_percent': 20.0,
            'cpu_temp': None}


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'consumption_history.db')

    def monitor(self, **overrides):
        config = {'storage_file': self.path, 'max_records': 100,
                  'persist_every': 1}
        config.update(overrides)
        return PowerMonitor(config)

    def stored_hours(self, monitor=None):
        monitor = monitor or self.monitor()
        monitor.store.ensure()
        return monitor.store.load_buckets('hour')

    def stored_energy(self):
        connection = sqlite3.connect(self.path)
        try:
            row = connection.execute("SELECT value FROM meta WHERE key='energy_kwh'").fetchone()
            return json.loads(row[0]) if row else 0.0
        finally:
            connection.close()

    def test_dois_processos_agregam_horas_diferentes_sem_apagar_um_ao_outro(self):
        interface = self.monitor()
        servico = self.monitor()

        interface.add_records([_record('2026-12-07T10:00:00', 10.0)])
        servico.add_records([_record('2026-12-07T12:00:00', 20.0)])

        self.assertEqual(sorted(self.stored_hours()), ['2026-12-07T10', '2026-12-07T12'])
        self.assertEqual(interface.store.count_samples(), 0)
        self.assertEqual(servico.store.count_samples(), 0)

    def test_energia_nao_regride_quando_um_processo_salva_por_cima(self):
        interface = self.monitor()
        servico = self.monitor()

        interface.energy_kwh = 1.5
        interface._save_history()
        servico._save_history()

        self.assertAlmostEqual(self.stored_energy(), 1.5, places=6)

    def test_nao_grava_amostras_cruas_e_agrega_por_hora(self):
        monitor = self.monitor()
        monitor.add_records([
            _record('2026-12-07T10:00:00', 10.0),
            _record('2026-12-07T10:00:03', 20.0),
            _record('2026-12-07T10:00:06', 30.0),
        ])

        hours = self.stored_hours(monitor)
        self.assertEqual(list(hours), ['2026-12-07T10'])
        self.assertEqual(hours['2026-12-07T10']['samples'], 3)
        self.assertAlmostEqual(hours['2026-12-07T10']['power_sum'], 60.0, places=6)
        self.assertEqual(monitor.store.load_samples(), [])
        self.assertEqual(monitor.store.status()['raw_samples'], 0)

    def test_max_records_limita_as_horas_e_nao_os_relatorios(self):
        monitor = self.monitor(max_records=2)
        monitor.add_records([
            _record('2026-12-07T10:00:00', 1.0),
            _record('2026-12-07T11:00:00', 2.0),
            _record('2026-12-07T12:00:00', 3.0),
        ])

        self.assertEqual(sorted(self.stored_hours(monitor)),
                         ['2026-12-07T11', '2026-12-07T12'])
        self.assertEqual(monitor.get_daily_summary()[0]['samples'], 3)
        self.assertEqual(monitor.get_statistics()['total_samples'], 3)
        self.assertEqual(monitor.store.status()['samples'], 3)
        self.assertEqual(monitor.store.load_samples(), [])

    def test_migra_banco_antigo_com_amostras_cruas_e_apaga_as_linhas(self):
        monitor = self.monitor()
        monitor.store.save(records=[
            _record('2026-12-07T10:00:00', 100.0),
            _record('2026-12-07T10:00:10', 200.0),
        ])
        self.assertEqual(monitor.store.count_samples(), 2)

        reaberto = self.monitor()
        reaberto._load_history()

        self.assertEqual(reaberto.store.load_samples(), [])
        self.assertEqual(reaberto.store.status()['raw_samples'], 0)
        self.assertEqual(len(reaberto.get_history()), 1)
        self.assertEqual(reaberto.get_history()[0]['samples'], 2)
        self.assertEqual(reaberto.get_daily_summary()[0]['samples'], 2)
        self.assertEqual(reaberto.get_monthly_summary()[0]['samples'], 2)
        self.assertEqual(reaberto.get_statistics()['total_samples'], 2)

    def test_migra_o_json_antigo_agregando_e_preserva_o_arquivo(self):
        legacy = os.path.join(self.directory.name, 'consumption_history.json')
        payload = {
            'version': 3,
            'energy_kwh': 2.5,
            'monthly': {'2026-11': {'month': '2026-11', 'energy_kwh': 2.5, 'samples': 10,
                                    'power_sum': 1000.0, 'max_power_watts': 120.0,
                                    'min_power_watts': 80.0, 'temp_sum': 500.0,
                                    'temp_count': 10, 'seconds': 3600.0}},
            'records': [_record('2026-11-30T10:00:00', 100.0)],
        }
        with open(legacy, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)

        monitor = self.monitor()
        monitor._load_history()

        self.assertTrue(os.path.exists(legacy), 'o JSON antigo não deve ser apagado')
        self.assertEqual(len(monitor.get_history()), 1)
        self.assertEqual(monitor.store.load_samples(), [])
        self.assertAlmostEqual(monitor.get_statistics()['total_energy_kwh'], 2.5, places=6)
        self.assertAlmostEqual(monitor.get_monthly_summary()[0]['energy_kwh'], 2.5, places=6)
        # O dia não existia no arquivo antigo: é reconstruído da amostra.
        self.assertEqual(monitor.get_daily_summary()[0]['date'], '2026-11-30')

    def test_json_antigo_e_importado_uma_vez_so(self):
        legacy = os.path.join(self.directory.name, 'consumption_history.json')
        payload = {'version': 3, 'energy_kwh': 1.0,
                   'records': [_record('2026-11-30T10:00:00', 100.0)]}
        with open(legacy, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)

        monitor = self.monitor()
        monitor._load_history()
        self.assertTrue(monitor.store.get_meta('migrated_from'))
        # A retenção (ou o limite de horas) apaga a hora antiga...
        monitor.store.prune(hours_before='2100-01-01T00')
        self.assertEqual(monitor.store.load_buckets('hour'), {})

        # ...e um novo início não pode reimportar o JSON e ressuscitá-la.
        reaberto = self.monitor()
        reaberto._load_history()

        self.assertEqual(reaberto.store.load_buckets('hour'), {})
        self.assertTrue(os.path.exists(legacy), 'o JSON antigo não deve ser apagado')

    def test_storage_file_json_aponta_para_o_banco_e_para_o_legado(self):
        monitor = PowerMonitor({'storage_file': os.path.join(self.directory.name, 'h.json')})

        self.assertTrue(monitor.db_path.endswith('h.db'))
        self.assertEqual(monitor.legacy_storage_file,
                         os.path.join(self.directory.name, 'h.json'))

    def test_sem_dados_o_banco_e_criado_vazio(self):
        monitor = self.monitor()
        monitor._load_history()

        self.assertEqual(monitor.get_history(), [])
        self.assertEqual(monitor.get_monthly_summary(), [])
        self.assertEqual(monitor.get_daily_summary(), [])
        self.assertEqual(monitor.energy_kwh, 0.0)

    def test_banco_nao_fica_aberto_depois_das_operacoes(self):
        """No Windows, um handle aberto impede apagar/mover a pasta de dados.

        Cada operação abre e fecha a própria conexão: aqui isso é provado
        removendo o banco (e o -wal/-shm) com o monitor ainda vivo, que é o
        que falha com `PermissionError: [WinError 32]` se a conexão ficar
        guardada entre as chamadas.
        """
        monitor = self.monitor()
        monitor.add_records([_record('2026-01-01T00:00:00', 90.0)])
        monitor.get_daily_summary(1)
        monitor.store.status()

        for name in os.listdir(self.directory.name):
            os.remove(os.path.join(self.directory.name, name))
        self.assertEqual(os.listdir(self.directory.name), [])


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'history.db')

    def monitor(self, retention_days=0):
        return PowerMonitor({'storage_file': self.path, 'max_records': 100,
                             'persist_every': 1, 'retention_days': retention_days})

    def test_retencao_apaga_horas_mas_preserva_dia_e_mes(self):
        monitor = self.monitor()      # retenção automática desligada neste teste
        agora = datetime.now()
        velho = (agora - timedelta(days=90)).isoformat(timespec='seconds')
        recente = (agora - timedelta(hours=1)).isoformat(timespec='seconds')
        monitor.add_records([_record(velho, 100.0), _record(recente, 100.0)])
        months_before = {item['month']: item['energy_kwh']
                         for item in monitor.get_monthly_summary()}

        removed = monitor.prune(30, vacuum=False)

        self.assertEqual(removed['hours'], 1)
        self.assertEqual(len(monitor.get_history()), 1)
        # Os relatórios continuam completos: vêm dos baldes de dia/mês.
        months_after = {item['month']: item['energy_kwh']
                        for item in monitor.get_monthly_summary()}
        self.assertEqual(months_before, months_after)
        self.assertTrue(len(months_after) >= 2)

    def test_sem_retencao_nao_apaga_nada(self):
        monitor = self.monitor(retention_days=0)
        monitor.add_records([_record('2020-01-01T00:00:00', 10.0)])

        self.assertEqual(monitor.prune(),
                         {'hours': 0, 'alerts': 0, 'vacuumed': False})
        self.assertEqual(len(monitor.get_history()), 1)

    def test_retencao_roda_sozinha_no_maximo_uma_vez_por_dia(self):
        monitor = self.monitor(retention_days=30)
        antigo = (datetime.now() - timedelta(days=90)).isoformat(timespec='seconds')
        monitor.add_records([_record(antigo, 50.0)])     # salva e aplica a retenção

        self.assertEqual(monitor.get_history(), [])
        self.assertEqual(monitor.store.count_samples(), 0)
        self.assertTrue(monitor.store.get_meta('last_prune'))

    def test_prune_devolve_espaco_ao_sistema(self):
        monitor = self.monitor()
        antigo = (datetime.now() - timedelta(days=90)).isoformat(timespec='seconds')
        monitor.add_records([_record(antigo, 50.0)])

        removed = monitor.prune(30, vacuum=True)

        self.assertTrue(removed['vacuumed'])
        self.assertEqual(monitor.store.count_samples(), 0)
        self.assertEqual(monitor.store.load_buckets('hour'), {})


if __name__ == '__main__':
    unittest.main()
