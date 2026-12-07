"""Fluxo de release contra um GitHub falso: CI, notas, remoção e guarda de versão."""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from scripts import check_version, release  # noqa: E402


class _FakeGitHub(BaseHTTPRequestHandler):
    """Servidor mínimo com o estado que o `GitHub` do script consulta."""

    state = {}
    protocol_version = 'HTTP/1.1'

    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        state = self.state
        if parsed.path.endswith('/actions/runs'):
            runs = [dict(item) for item in state.get('runs') or [state['run']]]
            for run in runs:
                run.setdefault('id', 42)
                run.setdefault('html_url', 'http://fake/run/42')
                run.setdefault('name', 'instalador')
                run.setdefault('path', '.github/workflows/release.yml')
            return self._json({'workflow_runs': runs})
        if parsed.path.endswith('/releases'):
            return self._json(state['releases'])
        if parsed.path.endswith('/git/refs/tags'):
            return self._json([{'ref': 'refs/tags/' + tag} for tag in state['tags']])
        if parsed.path.endswith('/releases/latest'):
            return self._json(state['releases'][0] if state['releases'] else {})
        return self._json({'error': 'rota desconhecida', 'path': parsed.path}, status=404)

    def do_PATCH(self):
        length = int(self.headers.get('Content-Length') or 0)
        payload = json.loads(self.rfile.read(length) or b'{}')
        self.state.setdefault('patched', []).append(
            {'path': self.path, 'payload': payload})
        return self._json(dict(payload, id=1, tag_name='v1.0.19'))

    def do_DELETE(self):
        self.state.setdefault('deleted', []).append(self.path)
        self.send_response(204)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *args):
        pass


class ReleaseFlowTests(unittest.TestCase):
    def setUp(self):
        _FakeGitHub.state = {
            'run': {'head_sha': 'a' * 40, 'head_branch': 'v1.0.19',
                    'status': 'completed', 'conclusion': 'success'},
            'releases': [{'id': 2, 'tag_name': 'v1.0.19',
                          'assets': [{'name': 'PowerMonitorSetup-1.0.19.exe',
                                      'size': 50118842, 'state': 'uploaded'}],
                          'body': ''},
                         {'id': 1, 'tag_name': 'v1.0.18', 'assets': [], 'body': ''}],
            'tags': ['v1.0.19', 'v1.0.18'],
        }
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), _FakeGitHub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.api = release.GitHub('brodrigos/PowerMonitor', token=None, base=base)

    def test_espera_o_ci_da_tag(self):
        run = self.api.await_workflow('a' * 40, 'v1.0.19', timeout=2, interval=0,
                                      log=lambda *_: None)

        self.assertEqual(run['id'], 42)

    def test_ci_com_falha_aborta(self):
        _FakeGitHub.state['run']['conclusion'] = 'failure'

        with self.assertRaises(SystemExit) as context:
            self.api.await_workflow('a' * 40, 'v1.0.19', timeout=2, interval=0,
                                    log=lambda *_: None)

        self.assertIn('falhou', str(context.exception))

    def test_timeout_aborta_sem_mentir_sucesso(self):
        _FakeGitHub.state['run']['status'] = 'in_progress'

        with self.assertRaises(SystemExit) as context:
            self.api.await_workflow('a' * 40, 'v1.0.19', timeout=0, interval=0,
                                    log=lambda *_: None)

        self.assertIn('não terminou', str(context.exception))

    def test_espera_o_workflow_instalador_e_ignora_o_layout(self):
        # O `layout` também roda na tag e está em andamento: se ele fosse
        # escolhido, o script esperaria um job que não publica anexo nenhum.
        _FakeGitHub.state['runs'] = [
            {'id': 98, 'head_sha': 'a' * 40, 'head_branch': 'v1.0.19',
             'name': 'layout', 'path': '.github/workflows/layout.yml',
             'status': 'in_progress', 'conclusion': None},
            {'id': 99, 'head_sha': 'a' * 40, 'head_branch': 'v1.0.19',
             'name': 'instalador', 'path': '.github/workflows/release.yml',
             'status': 'completed', 'conclusion': 'success'},
        ]

        run = self.api.await_workflow('a' * 40, 'v1.0.19', timeout=2, interval=0,
                                      log=lambda *_: None)

        self.assertEqual(run['id'], 99)
        self.assertEqual(run['name'], 'instalador')

    def test_layout_sozinho_nao_vale_como_ci_do_release(self):
        _FakeGitHub.state['runs'] = [
            {'id': 98, 'head_sha': 'a' * 40, 'head_branch': 'v1.0.19',
             'name': 'layout', 'path': '.github/workflows/layout.yml',
             'status': 'completed', 'conclusion': 'success'},
        ]

        with self.assertRaises(SystemExit) as context:
            self.api.await_workflow('a' * 40, 'v1.0.19', timeout=0, interval=0,
                                    log=lambda *_: None)

        self.assertIn('não terminou', str(context.exception))

    def test_tag_local_antiga_e_apagada(self):
        chamadas = []
        original = release.git
        release.git = lambda *args, **kwargs: chamadas.append(args) or (
            'v1.0.18\n' if args == ('tag', '-l', 'v1.0.18') else '')
        self.addCleanup(setattr, release, 'git', original)

        self.assertTrue(release.delete_local_tag('v1.0.18'))
        self.assertEqual(chamadas, [('tag', '-l', 'v1.0.18'),
                                    ('tag', '-d', 'v1.0.18')])

    def test_tag_local_ausente_nao_e_apagada(self):
        chamadas = []
        original = release.git
        release.git = lambda *args, **kwargs: chamadas.append(args) or ''
        self.addCleanup(setattr, release, 'git', original)

        self.assertFalse(release.delete_local_tag('v1.0.12'))
        self.assertEqual(chamadas, [('tag', '-l', 'v1.0.12')])

    def test_outra_tag_nao_conta_como_o_ci_do_release(self):
        _FakeGitHub.state['run']['head_branch'] = 'v1.0.18'

        with self.assertRaises(SystemExit):
            self.api.await_workflow('a' * 40, 'v1.0.19', timeout=0, interval=0,
                                    log=lambda *_: None)

    def test_notas_vao_para_o_release_certo(self):
        self.api.patch_release(2, {'name': 'PowerMonitor Pro 1.0.19',
                                   'body': 'notas', 'make_latest': 'true'})

        patched = _FakeGitHub.state['patched'][0]
        self.assertTrue(patched['path'].endswith('/releases/2'))
        self.assertEqual(patched['payload']['make_latest'], 'true')

    def test_remove_release_e_tag_anteriores(self):
        anterior = release.releases_to_remove(self.api.releases(), 'v1.0.19')[0]

        self.api.delete_release(anterior['id'], anterior['tag_name'])
        self.api.delete_tag(anterior['tag_name'])

        deleted = _FakeGitHub.state['deleted']
        self.assertTrue(deleted[0].endswith('/releases/1'))
        self.assertTrue(deleted[1].endswith('/git/refs/tags/v1.0.18'))

    def test_tag_ja_publicada_seria_detectada(self):
        self.assertIn('v1.0.18', self.api.tags())
        self.assertEqual([r['tag_name'] for r in self.api.releases()],
                         ['v1.0.19', 'v1.0.18'])


class VersionGuardTests(unittest.TestCase):
    """A guarda que roda no workflow de release (`scripts/check_version.py`)."""

    def test_versao_coerente_nao_tem_problema(self):
        self.assertEqual(check_version.check('v1.0.18', '1.0.18', '1.0.18'), [])

    def test_tag_divergente(self):
        problemas = check_version.check('v1.0.20', '1.0.18', '1.0.18')

        self.assertTrue(any('tag' in problema for problema in problemas))

    def test_tag_sem_v(self):
        self.assertTrue(check_version.check('1.0.18', '1.0.18', '1.0.18'))

    def test_instalador_divergente(self):
        problemas = check_version.check('v1.0.18', '1.0.18', '1.0.17')

        self.assertTrue(any('instalador' in problema for problema in problemas))

    def test_versao_fora_do_formato(self):
        self.assertTrue(check_version.check('v1.0', '1.0', '1.0'))

    def test_repositorio_atual_e_coerente(self):
        versao = check_version.read_version()
        instalador = check_version.read_installer()

        self.assertEqual(check_version.check('v' + versao, versao, instalador), [])

    def test_workflow_usa_o_script_da_guarda(self):
        with open(os.path.join(PROJECT_ROOT, '.github', 'workflows', 'release.yml'),
                  encoding='utf-8') as handle:
            texto = handle.read()

        self.assertIn('scripts/check_version.py', texto)
        self.assertIn('pacote-linux', texto)
        self.assertIn('powermonitor_*_all.deb', texto)


if __name__ == '__main__':
    unittest.main()
