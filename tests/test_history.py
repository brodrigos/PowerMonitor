"""Histórico persistido em SQLite: dois processos (GUI + serviço) na mesma pasta."""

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
    return {'timestamp': timestamp, 'total_power_watts': watts}


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'consumption_history.db')

    def monitor(self):
        return PowerMonitor({'storage_file': self.path, 'max_records': 100,
                             'persist_every': 1})

    def stored(self, monitor=None):
        monitor = monitor or self.monitor()
        monitor.store.ensure()
        return monitor.store.load_samples()

    def stored_energy(self):
        connection = sqlite3.connect(self.path)
        try:
            row = connection.execute("SELECT value FROM meta WHERE key='energy_kwh'").fetchone()
            return json.loads(row[0]) if row else 0.0
        finally:
            connection.close()

    def test_dois_processos_nao_apagam_as_amostras_um_do_outro(self):
        interface = self.monitor()
        servico = self.monitor()

        interface.add_records([_record('2026-12-07T10:00:00', 10.0)])
        servico.add_records([_record('2026-12-07T10:00:03', 20.0)])
        interface.add_records([_record('2026-12-07T10:00:06', 30.0)])

        stamps = [record['timestamp'] for record in self.stored()]
        self.assertEqual(stamps, ['2026-12-07T10:00:00',
                                  '2026-12-07T10:00:03',
                                  '2026-12-07T10:00:06'])

    def test_energia_nao_regride_quando_um_processo_salva_por_cima(self):
        interface = self.monitor()
        servico = self.monitor()

        interface.energy_kwh = 1.5
        interface._save_history()
        servico._save_history()

        self.assertAlmostEqual(self.stored_energy(), 1.5, places=6)

    def test_a_mesma_amostra_nao_e_gravada_duas_vezes(self):
        monitor = self.monitor()
        record = _record('2026-12-07T10:00:00', 10.0)

        monitor.add_records([record])
        monitor.add_records([record])

        self.assertEqual(len(self.stored()), 1)

    def test_max_records_limita_o_banco_mesmo_com_dois_processos(self):
        interface = self.monitor()
        servico = self.monitor()
        for monitor in (interface, servico):
            monitor.config['max_records'] = 2

        interface.add_records([_record('2026-12-07T10:00:00', 1.0),
                               _record('2026-12-07T10:00:03', 2.0)])
        servico.add_records([_record('2026-12-07T10:00:06', 3.0)])

        stamps = [record['timestamp'] for record in self.stored()]
        self.assertEqual(stamps, ['2026-12-07T10:00:03', '2026-12-07T10:00:06'])

    def test_migra_o_json_antigo_e_preserva_o_arquivo(self):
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
        self.assertAlmostEqual(monitor.get_statistics()['total_energy_kwh'], 2.5, places=6)
        self.assertAlmostEqual(monitor.get_monthly_summary()[0]['energy_kwh'], 2.5, places=6)
        # O dia não existia no arquivo antigo: é reconstruído da amostra.
        self.assertEqual(monitor.get_daily_summary()[0]['date'], '2026-11-30')

    def test_migracao_completa_o_mes_das_amostras_retidas(self):
        legacy = os.path.join(self.directory.name, 'consumption_history.json')
        payload = {
            'version': 3,
            'energy_kwh': 1.0,
            'monthly': {'2026-11': {'month': '2026-11', 'energy_kwh': 1.0, 'samples': 5,
                                    'power_sum': 500.0, 'max_power_watts': 120.0,
                                    'min_power_watts': 90.0, 'temp_sum': 250.0,
                                    'temp_count': 5, 'seconds': 600.0}},
            'records': [_record('2026-12-01T10:00:00', 100.0)],
        }
        with open(legacy, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)

        monitor = self.monitor()
        monitor._load_history()

        months = {item['month']: item for item in monitor.get_monthly_summary()}
        # Novembro vem do arquivo (não é reescrito pelas amostras retidas)...
        self.assertAlmostEqual(months['2026-11']['energy_kwh'], 1.0, places=6)
        self.assertEqual(months['2026-11']['samples'], 5)
        # ...e dezembro, que só existe nas amostras, ganha o seu total.
        self.assertEqual(months['2026-12']['samples'], 1)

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

    def test_retencao_apaga_amostras_mas_preserva_os_totais(self):
        monitor = self.monitor()      # retenção automática desligada neste teste
        agora = datetime.now()
        velho = (agora - timedelta(days=90)).isoformat(timespec='seconds')
        recente = (agora - timedelta(hours=1)).isoformat(timespec='seconds')
        monitor.add_records([_record(velho, 100.0), _record(recente, 100.0)])
        months_before = {item['month']: item['energy_kwh']
                         for item in monitor.get_monthly_summary()}

        removed = monitor.prune(30, vacuum=False)

        self.assertEqual(removed['samples'], 1)
        stamps = [record['timestamp'] for record in monitor.store.load_samples()]
        self.assertEqual(stamps, [recente])
        # Os relatórios continuam completos: vêm dos buckets, não das amostras.
        months_after = {item['month']: item['energy_kwh']
                        for item in monitor.get_monthly_summary()}
        self.assertEqual(months_before, months_after)
        self.assertTrue(len(months_after) >= 2)

    def test_sem_retencao_nao_apaga_nada(self):
        monitor = self.monitor(retention_days=0)
        monitor.add_records([_record('2020-01-01T00:00:00', 10.0)])

        self.assertEqual(monitor.prune(), {'samples': 0, 'alerts': 0, 'vacuumed': False})
        self.assertEqual(len(monitor.store.load_samples()), 1)

    def test_retencao_roda_sozinha_no_maximo_uma_vez_por_dia(self):
        monitor = self.monitor(retention_days=30)
        antigo = (datetime.now() - timedelta(days=90)).isoformat(timespec='seconds')
        monitor.add_records([_record(antigo, 50.0)])     # salva e aplica a retenção

        self.assertEqual(monitor.store.load_samples(), [])
        self.assertTrue(monitor.store.get_meta('last_prune'))

    def test_prune_devolve_espaco_ao_sistema(self):
        monitor = self.monitor()
        antigo = (datetime.now() - timedelta(days=90)).isoformat(timespec='seconds')
        monitor.add_records([_record(antigo, 50.0)])

        removed = monitor.prune(30, vacuum=True)

        self.assertTrue(removed['vacuumed'])
        self.assertEqual(monitor.store.count_samples(), 0)


if __name__ == '__main__':
    unittest.main()
