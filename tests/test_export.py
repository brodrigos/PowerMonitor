"""Exportação: CSV/JSON para arquivo e para memória (rota /api/export)."""

import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.data_exporter import HEADERS, DataExporter  # noqa: E402

RECORDS = [
    {'timestamp': '2026-12-01T10:00:00', 'total_power_watts': 120.0, 'dc_watts': 100.0,
     'accuracy': 'baixa', 'cpu_percent': 10.0, 'gpu_percent': 0.0, 'ram_percent': 30.0,
     'cpu_temp': 55.0},
    {'timestamp': '2026-12-01T10:00:03', 'total_power_watts': 130.0, 'dc_watts': 110.0,
     'accuracy': 'baixa', 'cpu_percent': 12.0, 'gpu_percent': 0.0, 'ram_percent': 31.0,
     'cpu_temp': None, 'measured_watts': 128.5},
]


class ExportTests(unittest.TestCase):
    def test_csv_na_memoria(self):
        buffer = io.StringIO()

        self.assertTrue(DataExporter().export_to_csv(buffer, data=RECORDS))

        lines = buffer.getvalue().strip().splitlines()
        self.assertEqual(lines[0], ','.join(HEADERS))
        self.assertEqual(len(lines), 1 + len(RECORDS))
        self.assertIn('Medido na tomada (W)', lines[0])
        self.assertIn('128.5', lines[2])

    def test_json_na_memoria(self):
        buffer = io.StringIO()

        self.assertTrue(DataExporter().export_to_json(buffer, data=RECORDS))

        self.assertEqual(json.loads(buffer.getvalue()), RECORDS)

    def test_arquivo_continua_funcionando(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'saida.csv')

        self.assertTrue(DataExporter().export_to_csv(path, data=RECORDS))

        with open(path, encoding='utf-8') as handle:
            self.assertIn('2026-12-01T10:00:03', handle.read())

    def test_sem_dados_devolve_false(self):
        exporter = DataExporter()

        self.assertFalse(exporter.export_to_csv(io.StringIO(), data=[]))
        self.assertIn('Nenhum dado', exporter.last_error)


class FilterRecordsTests(unittest.TestCase):
    """Intervalo da exportação (`/api/export?start=&end=`)."""

    def setUp(self):
        # Import local: `server` carrega psutil e o monitor, e o teste é do filtro.
        from server import filter_records

        self.filter_records = filter_records
        self.records = [
            {'timestamp': '2026-11-30T23:59:59', 'total_power_watts': 1.0},
            {'timestamp': '2026-12-01T00:00:00', 'total_power_watts': 2.0},
            {'timestamp': '2026-12-02T12:00:00', 'total_power_watts': 3.0},
            {'timestamp': '2026-12-03T00:00:00', 'total_power_watts': 4.0},
        ]

    def stamps(self, records):
        return [record['timestamp'] for record in records]

    def test_intervalo_inclusivo_nos_dois_extremos(self):
        selected = self.filter_records(self.records, start='2026-12-01', end='2026-12-02')

        self.assertEqual(self.stamps(selected),
                         ['2026-12-01T00:00:00', '2026-12-02T12:00:00'])

    def test_apenas_inicio(self):
        selected = self.filter_records(self.records, start='2026-12-02')

        self.assertEqual(len(selected), 2)

    def test_apenas_fim(self):
        selected = self.filter_records(self.records, end='2026-12-01')

        self.assertEqual(len(selected), 2)

    def test_dias_zero_devolve_tudo(self):
        self.assertEqual(len(self.filter_records(self.records, days=0)), 4)

    def test_dias_limita_pela_data_atual(self):
        from datetime import datetime, timedelta

        recente = (datetime.now() - timedelta(hours=2)).isoformat(timespec='seconds')
        antigo = (datetime.now() - timedelta(days=40)).isoformat(timespec='seconds')
        records = [{'timestamp': antigo}, {'timestamp': recente}]

        selected = self.filter_records(records, days=30)

        self.assertEqual(self.stamps(selected), [recente])

    def test_intervalo_vence_days(self):
        selected = self.filter_records(self.records, days=1, start='2026-11-30',
                                       end='2026-11-30')

        self.assertEqual(self.stamps(selected), ['2026-11-30T23:59:59'])


if __name__ == '__main__':
    unittest.main()
