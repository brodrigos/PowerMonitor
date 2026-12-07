"""Testes de modules/paths.py (caminhos de dados e recursos)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_marcador_do_instalador_define_a_pasta_de_dados(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'data_dir.txt').write_text(
                '[dados]\npasta=C:\\Program Files\\PowerMonitor\\data\n',
                encoding='utf-8')
            with mock.patch.object(paths, 'app_dir', return_value=directory):
                self.assertEqual(paths.data_dir(),
                                 'C:\\Program Files\\PowerMonitor\\data')

    def test_marcador_sem_pasta_cai_no_padrao(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'data_dir.txt').write_text('[dados]\n', encoding='utf-8')
            with mock.patch.object(paths, 'app_dir', return_value=directory):
                self.assertEqual(paths.data_dir(), os.path.join(directory, 'data'))

    def test_variavel_de_ambiente_tem_precedencia_sobre_o_marcador(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'data_dir.txt').write_text(
                '[dados]\npasta=/do/instalador\n', encoding='utf-8')
            os.environ['POWERMONITOR_DATA_DIR'] = '/do/ambiente'
            with mock.patch.object(paths, 'app_dir', return_value=directory):
                self.assertEqual(paths.data_dir(), '/do/ambiente')


class ResourceDirTests(unittest.TestCase):
    def test_codigo_fonte_usa_a_raiz_do_projeto(self):
        self.assertFalse(paths.is_frozen())
        self.assertEqual(paths.app_dir(), str(PROJECT_ROOT))
        self.assertEqual(paths.resource_dir(), str(PROJECT_ROOT))


if __name__ == '__main__':
    unittest.main()
