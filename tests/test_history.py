"""Histórico persistido: dois processos (GUI + serviço) na mesma pasta."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules.power_monitor import PowerMonitor  # noqa: E402


def _record(timestamp, watts):
    return {'timestamp': timestamp, 'cpu_power_watts': watts}


class HistoryMergeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'consumption_history.json')

    def monitor(self):
        return PowerMonitor({
            'storage_file': self.path,
            'max_records': 100,
            'persist_every': 1,
        })

    def read_records(self):
        with open(self.path, encoding='utf-8') as handle:
            return json.load(handle)['records']

    def test_dois_processos_nao_apagam_as_amostras_um_do_outro(self):
        interface = self.monitor()
        servico = self.monitor()

        interface.history.append(_record('2026-12-07T10:00:00', 10.0))
        interface._save_history()

        servico.history.append(_record('2026-12-07T10:00:03', 20.0))
        servico._save_history()

        interface.history.append(_record('2026-12-07T10:00:06', 30.0))
        interface._save_history()

        stamps = [record['timestamp'] for record in self.read_records()]
        self.assertEqual(stamps, ['2026-12-07T10:00:00',
                                  '2026-12-07T10:00:03',
                                  '2026-12-07T10:00:06'])

    def test_energia_nao_regride_quando_um_processo_salva_por_cima(self):
        interface = self.monitor()
        servico = self.monitor()

        interface.energy_kwh = 1.5
        interface._save_history()
        servico._save_history()

        with open(self.path, encoding='utf-8') as handle:
            self.assertAlmostEqual(json.load(handle)['energy_kwh'], 1.5, places=6)

    def test_salvar_nao_deixa_arquivo_temporario(self):
        monitor = self.monitor()
        monitor.history.append(_record('2026-12-07T10:00:00', 10.0))
        monitor._save_history()

        leftovers = [name for name in os.listdir(self.directory.name)
                     if name.endswith('.tmp')]
        self.assertEqual(leftovers, [])

    def test_max_records_limita_o_arquivo_mesmo_com_dois_processos(self):
        self.path = os.path.join(self.directory.name, 'pequeno.json')
        interface = self.monitor()
        interface.config['max_records'] = 2
        servico = self.monitor()
        servico.config['max_records'] = 2

        interface.history.extend([_record('2026-12-07T10:00:00', 1.0),
                                  _record('2026-12-07T10:00:03', 2.0)])
        interface._save_history()
        servico.history.append(_record('2026-12-07T10:00:06', 3.0))
        servico._save_history()

        stamps = [record['timestamp'] for record in self.read_records()]
        self.assertEqual(stamps, ['2026-12-07T10:00:03', '2026-12-07T10:00:06'])


if __name__ == '__main__':
    unittest.main()
