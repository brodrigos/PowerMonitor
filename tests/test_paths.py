"""Testes de modules/paths.py (caminhos de dados e recursos)."""

import os
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules import paths  # noqa: E402


class DataDirTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop('POWERMONITOR_DATA_DIR', None)

    def test_variavel_de_ambiente_aponta_a_pasta_de_dados(self):
        os.environ['POWERMONITOR_DATA_DIR'] = os.path.join('C:\\', 'ProgramData', 'PowerMonitor')

        self.assertEqual(paths.data_dir(), os.path.join('C:\\', 'ProgramData', 'PowerMonitor'))
        self.assertEqual(paths.data_file('config.json'),
                         os.path.join('C:\\', 'ProgramData', 'PowerMonitor', 'config.json'))

    def test_sem_variavel_usa_data_ao_lado_do_app(self):
        os.environ.pop('POWERMONITOR_DATA_DIR', None)

        self.assertEqual(paths.data_dir(), os.path.join(paths.app_dir(), 'data'))

    def test_variavel_vazia_e_ignorada(self):
        os.environ['POWERMONITOR_DATA_DIR'] = ''

        self.assertEqual(paths.data_dir(), os.path.join(paths.app_dir(), 'data'))


class ResourceDirTests(unittest.TestCase):
    def test_codigo_fonte_usa_a_raiz_do_projeto(self):
        self.assertFalse(paths.is_frozen())
        self.assertEqual(paths.app_dir(), str(PROJECT_ROOT))
        self.assertEqual(paths.resource_dir(), str(PROJECT_ROOT))


if __name__ == '__main__':
    unittest.main()
