"""Versão única: `modules/version.py` e o instalador precisa dizer o mesmo."""

import os
import re
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from modules.version import __version__, version_string  # noqa: E402

ISS_PATH = os.path.join(PROJECT_ROOT, 'installer', 'PowerMonitor.iss')


class VersionTests(unittest.TestCase):
    def test_versao_tem_tres_numeros(self):
        self.assertRegex(__version__, r'^\d+\.\d+\.\d+$')

    def test_instalador_declara_a_mesma_versao(self):
        with open(ISS_PATH, encoding='utf-8') as handle:
            match = re.search(r'#define\s+AppVersion\s+"([^"]+)"', handle.read())

        self.assertIsNotNone(match, 'AppVersion não encontrado no .iss')
        self.assertEqual(match.group(1), __version__)

    def test_version_string_para_o_cli(self):
        self.assertIn(__version__, version_string())


if __name__ == '__main__':
    unittest.main()
