"""Automação do release: versão, notas e limpeza dos releases anteriores."""

import os
import re
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from scripts import release  # noqa: E402


class VersaoTests(unittest.TestCase):
    def test_proxima_patch(self):
        self.assertEqual(release.next_patch('1.0.17'), '1.0.18')
        self.assertEqual(release.next_patch('2.9.99'), '2.9.100')

    def test_versao_invalida(self):
        for valor in ('1.0', 'v1.0.18', '1.0.18-beta', ''):
            with self.assertRaises(ValueError):
                release.parse_version(valor)

    def test_bump_no_version_py(self):
        texto = "'''Doc.'''\n\n__version__ = '1.0.17'\nversion_string = lambda: __version__\n"
        novo = release.bump_py(texto, '1.0.18')
        self.assertIn("__version__ = '1.0.18'", novo)
        self.assertIn('version_string', novo)
        self.assertNotIn('1.0.17', novo)

    def test_bump_no_iss(self):
        texto = '; comentário\r\n#define AppVersion "1.0.17"\r\nAppName=PowerMonitor\r\n'
        novo = release.bump_iss(texto, '1.0.18')
        self.assertIn('#define AppVersion "1.0.18"', novo)
        self.assertIn('AppName=PowerMonitor', novo)
        self.assertIn('\r\n', novo, 'quebras CRLF do .iss devem ser preservadas')

    def test_bump_arquivo_sem_versao_falha(self):
        with self.assertRaises(ValueError):
            release.bump_iss('AppName=PowerMonitor', '1.0.18')

    def test_repositorio_ja_esta_sincronizado(self):
        """Rodar o script com a versão atual não muda nenhum dos dois arquivos."""
        from modules.version import __version__

        self.assertEqual(release.bump_py(release.read_text(
            os.path.join(PROJECT_ROOT, release.VERSION_PY)), __version__),
            release.read_text(os.path.join(PROJECT_ROOT, release.VERSION_PY)))
        self.assertEqual(release.bump_iss(release.read_text(
            os.path.join(PROJECT_ROOT, release.ISS)), __version__),
            release.read_text(os.path.join(PROJECT_ROOT, release.ISS)))


class NotasTests(unittest.TestCase):
    def test_notas_listam_commits_e_arquivos(self):
        notas = release.build_notes(
            '1.0.18', ['feat: preço do kWh no subtítulo', 'chore: versão 1.0.18'],
            assets=[('PowerMonitorSetup-1.0.18.exe', 50118842),
                    ('PowerMonitor-1.0.18-instalador.zip', 864921)],
            anterior='v1.0.17')
        self.assertIn('## Mudanças desde v1.0.17', notas)
        self.assertIn('- feat: preço do kWh no subtítulo', notas)
        self.assertNotIn('- chore: versão 1.0.18', notas, 'o commit da versão é ruído')
        self.assertIn('`PowerMonitorSetup-1.0.18.exe` (47.8 MB)', notas)
        self.assertIn('`PowerMonitor-1.0.18-instalador.zip` (845 KB)', notas)
        # Com anexos, os nomes aparecem uma única vez: a lista de arquivos
        # basta, sem a linha final repetindo instalador e portátil.
        self.assertNotIn('**Instalador:**', notas)
        self.assertEqual(notas.count('PowerMonitorSetup-1.0.18.exe'), 1)
        self.assertEqual(notas.count('PowerMonitor-1.0.18-instalador.zip'), 1)

    def test_notas_sem_anexos_indicam_os_nomes_esperados(self):
        notas = release.build_notes('1.0.19', ['fix: algo'])
        self.assertNotIn('## Arquivos', notas)
        self.assertTrue(notas.strip().endswith(
            '**Instalador:** `PowerMonitorSetup-1.0.19.exe` · '
            '**portátil:** `PowerMonitor-1.0.19-instalador.zip`'))

    def test_notas_sem_commits_nao_mente(self):
        notas = release.build_notes('1.0.18', [], anterior='1.0.17')
        self.assertIn('Nenhuma mudança registrada', notas)

    def test_texto_extra_fica_no_topo(self):
        notas = release.build_notes('1.0.18', ['fix: algo'], extra='Destaque desta versão.')
        self.assertTrue(notas.startswith('Destaque desta versão.'))
        self.assertIn('- fix: algo', notas)


class LimpezaTests(unittest.TestCase):
    def test_remove_todos_menos_o_novo(self):
        releases = [{'id': 3, 'tag_name': 'v1.0.18'},
                    {'id': 2, 'tag_name': 'v1.0.17'},
                    {'id': 1, 'tag_name': 'v1.0.16'}]
        sobrando = release.releases_to_remove(releases, 'v1.0.18')
        self.assertEqual([r['tag_name'] for r in sobrando], ['v1.0.17', 'v1.0.16'])

    def test_so_havia_o_novo(self):
        self.assertEqual(release.releases_to_remove([{'tag_name': 'v1.0.18'}], 'v1.0.18'), [])


class WorkflowDoReleaseTests(unittest.TestCase):
    def test_workflow_publica_por_tag_e_anexa_os_dois_arquivos(self):
        with open(os.path.join(PROJECT_ROOT, '.github', 'workflows', 'release.yml'),
                  encoding='utf-8') as handle:
            texto = handle.read()
        self.assertRegex(texto, r"tags:\s*\['v\*'\]")
        self.assertIn('PowerMonitorSetup-*.exe', texto)
        self.assertIn('PowerMonitor-*-instalador.zip', texto)


if __name__ == '__main__':
    unittest.main()
