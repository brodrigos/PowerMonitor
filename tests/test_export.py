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


if __name__ == '__main__':
    unittest.main()
