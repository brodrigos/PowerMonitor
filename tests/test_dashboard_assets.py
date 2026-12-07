"""Dashboard sem CDN: Chart.js vem de `vendor/` e o servidor entrega o arquivo.

O dashboard é a única página do produto e precisa abrir sem internet (máquina
isolada, rede restrita, executável sem rede). Um `<script src="https://...">`
quebrava a página nesses casos e ainda fazia a tela depender de terceiros.
"""

import http.client
import os
import sys
import threading
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from server import PowerMonitorHandler, _ThreadingServer  # noqa: E402

INDEX = PROJECT_ROOT / 'index.html'
VENDOR = PROJECT_ROOT / 'vendor' / 'chart.umd.min.js'
ROUTE = '/vendor/chart.umd.min.js'


class DashboardAssetsTests(unittest.TestCase):
    def test_index_nao_carrega_nada_de_fora(self):
        html = INDEX.read_text(encoding='utf-8')

        self.assertNotRegex(html, r'<script[^>]+src="https?://')
        self.assertNotIn('cdn.', html.lower())
        self.assertNotRegex(html, r'@import\s+url\(["\']?https?://')

    def test_index_aponta_para_o_chart_local(self):
        html = INDEX.read_text(encoding='utf-8')

        self.assertIn('<script src="vendor/chart.umd.min.js"></script>', html)

    def test_vendor_tem_o_bundle_do_chart_js(self):
        self.assertTrue(VENDOR.is_file(), 'vendor/chart.umd.min.js não existe')
        tamanho = VENDOR.stat().st_size
        self.assertGreater(tamanho, 150_000, 'arquivo menor que o bundle esperado')
        self.assertLess(tamanho, 400_000, 'arquivo maior que o bundle esperado')

        inicio = VENDOR.read_bytes()[:1000].decode('utf-8', 'replace')
        self.assertIn('Chart.js v4.4.0', inicio)
        self.assertIn('MIT', inicio)
        # Bundle UMD: registra Chart no escopo global.
        self.assertIn(b'window.Chart', VENDOR.read_bytes())

    def test_server_registra_a_rota_do_vendor(self):
        codigo = (PROJECT_ROOT / 'server.py').read_text(encoding='utf-8')

        self.assertIn("route == '/vendor/chart.umd.min.js'", codigo)
        self.assertIn("'application/javascript; charset=utf-8'", codigo)

    def test_http_entrega_pagina_e_script(self):
        """Sobe só o handler (sem coletor) e pede as duas rotas de verdade."""
        server = _ThreadingServer(('127.0.0.1', 0), PowerMonitorHandler)
        server.monitor = None          # / e /vendor não usam o monitor
        server.verbose = False
        server.allow_cors = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        porta = server.server_address[1]
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        for caminho, tipo in (('/', 'text/html'),
                              (ROUTE, 'application/javascript')):
            with self.subTest(rota=caminho):
                conexao = http.client.HTTPConnection('127.0.0.1', porta, timeout=10)
                try:
                    conexao.request('GET', caminho)
                    resposta = conexao.getresponse()
                    corpo = resposta.read()
                finally:
                    conexao.close()
                self.assertEqual(resposta.status, 200)
                self.assertIn(tipo, resposta.getheader('Content-Type'))
                self.assertGreater(len(corpo), 0)

        # A página servida é a mesma que aponta para o vendor (não a do CDN).
        conexao = http.client.HTTPConnection('127.0.0.1', porta, timeout=10)
        try:
            conexao.request('GET', '/')
            corpo = conexao.getresponse().read().decode('utf-8')
        finally:
            conexao.close()
        self.assertIn('vendor/chart.umd.min.js', corpo)


if __name__ == '__main__':
    unittest.main()
