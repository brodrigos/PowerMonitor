"""Configuração e alertas pelo dashboard web (GET/POST /api/config)."""

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from modules import config_store  # noqa: E402
from modules.power_monitor import PowerMonitor  # noqa: E402
from modules.version import __version__  # noqa: E402
from server import PowerMonitorHandler, PowerMonitorServer, _ThreadingServer  # noqa: E402


class WebConfigTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = os.path.join(self.directory.name, 'config.json')
        # `update_config` resolve o caminho no momento da chamada; o patch
        # mantém o teste longe do data/config.json do projeto.
        config_path = mock.patch.object(config_store, 'CONFIG_PATH', self.config_path)
        config_path.start()
        self.addCleanup(config_path.stop)

        self.monitor = PowerMonitor({
            'storage_file': os.path.join(self.directory.name, 'history.db'),
            'sample_interval': 3,
        })
        self.monitor.set_cost(0.0, 'USD', '')
        self.monitor.alert_system.update_config({
            'webhook': {'format': 'telegram',
                        'url': 'https://discord.com/api/webhooks/segredo',
                        'telegram_bot_token': 'segredo',
                        'telegram_chat_id': '123'},
        })

        self.server = _ThreadingServer(('127.0.0.1', 0), PowerMonitorHandler)
        self.server.monitor = self.monitor
        self.server.verbose = False
        self.server.allow_cors = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, payload=None, content_type='application/json',
                headers=None):
        body = None
        headers = dict(headers or {})
        if payload is not None:
            body = json.dumps(payload)
            headers['Content-Type'] = content_type
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        data = json.loads(raw.decode('utf-8')) if raw else None
        return response.status, data

    def stored_config(self):
        with open(self.config_path, encoding='utf-8') as handle:
            return json.load(handle)

    def test_html_ja_traz_a_versao_antes_do_primeiro_fetch(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            connection.request('GET', '/')
            response = connection.getresponse()
            html = response.read().decode('utf-8')
        finally:
            connection.close()

        self.assertEqual(response.status, 200)
        self.assertIn(f'<title>PowerMonitor Pro v{__version__}</title>', html)
        self.assertIn(f'id="appVersion">v{__version__}<', html)

    def test_get_traz_versao_custo_alertas_e_sqlite(self):
        status, body = self.request('GET', '/api/config')

        self.assertEqual(status, 200)
        self.assertEqual(body['version'], __version__)
        self.assertEqual(body['cost']['currency']['code'], 'USD')
        self.assertEqual(body['cost']['price_per_kwh'], 0)
        self.assertEqual(body['storage']['engine'], 'sqlite')
        self.assertTrue(body['storage']['path'].endswith('history.db'))
        # Token do Telegram não pode voltar para o navegador; o booleano
        # permite ao formulário mostrar "configurado, deixe em branco".
        self.assertEqual(body['alerts']['webhook']['telegram_bot_token'], '')
        self.assertTrue(body['alerts']['webhook']['telegram_bot_token_set'])
        self.assertEqual(body['alerts']['webhook']['url'], '')
        self.assertTrue(body['alerts']['webhook']['url_set'])

    def test_post_salva_preco_do_kwh_perfil_e_calibracao(self):
        payload = {
            'sample_interval': 5,
            'retention_days': 7,
            'cost': {'price_per_kwh': 0.175, 'currency': 'usd'},
            'profile': {
                'cpu': {'tdp_watts': 95},
                'gpu': {'tdp_watts': 0},
                'psu': {'watts': 650, 'rating': 'gold'},
                'monitor_watts': 20,
            },
            'calibration': {'scale': 1.1, 'offset_watts': 2.0},
            'plug': {'url': '', 'type': 'shelly'},
        }

        status, body = self.request('POST', '/api/config', payload)

        self.assertEqual(status, 200, body)
        self.assertTrue(body['ok'])
        self.assertEqual(self.monitor.config['sample_interval'], 5)
        self.assertEqual(self.monitor.price_per_kwh, 0.175)
        self.assertEqual(self.monitor.currency['code'], 'USD')
        self.assertEqual(self.monitor.config['retention_days'], 7)
        self.assertEqual(self.monitor.profile['cpu']['tdp_watts'], 95)
        self.assertEqual(self.monitor.model.profile['psu']['rating'], 'gold')
        self.assertAlmostEqual(self.monitor.model.calibration['scale'], 1.1)
        self.assertAlmostEqual(self.monitor.model.calibration['offset_watts'], 2.0)

        stored = self.stored_config()
        self.assertEqual(stored['sample_interval'], 5)
        self.assertEqual(stored['cost']['price_per_kwh'], 0.175)
        self.assertEqual(stored['cost']['currency']['code'], 'USD')
        self.assertEqual(stored['profile']['cpu']['tdp_watts'], 95)
        self.assertEqual(stored['profile']['psu']['rating'], 'gold')
        self.assertEqual(stored['retention_days'], 7)

    def test_post_de_alertas_preserva_token_do_telegram_em_branco(self):
        payload = {
            'alerts': {
                'enabled': True,
                'max_power_watts': 300,
                'max_temperature': 80,
                'max_cpu_percent': 90,
                'max_ram_percent': 90,
                'alert_cooldown': 60,
                'power_sustained_samples': 2,
                'max_alerts': 100,
                'webhook': {
                    'format': 'telegram',
                    'url': '',
                    'timeout': 7,
                    'telegram_bot_token': '',
                    'telegram_chat_id': '42',
                },
            },
        }

        status, body = self.request('POST', '/api/config', payload)

        self.assertEqual(status, 200, body)
        self.assertEqual(self.monitor.alert_system.config['max_power_watts'], 300)
        self.assertEqual(self.monitor.alert_system.config['max_temperature'], 80)
        self.assertEqual(self.monitor.alert_system.config['webhook']['telegram_bot_token'],
                         'segredo')
        self.assertEqual(self.monitor.alert_system.config['webhook']['telegram_chat_id'], '42')
        stored = self.stored_config()
        self.assertEqual(stored['alerts']['webhook']['telegram_bot_token'], 'segredo')

        _, config = self.request('GET', '/api/config')
        self.assertEqual(config['alerts']['webhook']['telegram_bot_token'], '')
        self.assertTrue(config['alerts']['webhook']['telegram_bot_token_set'])

    def test_url_do_webhook_fica_mascarada_e_pode_ser_removida(self):
        _, config = self.request('GET', '/api/config')
        self.assertEqual(config['alerts']['webhook']['url'], '')
        self.assertTrue(config['alerts']['webhook']['url_set'])

        # Sem clear_url e com URL vazia, a URL atual é preservada.
        status, _ = self.request('POST', '/api/config', {
            'alerts': {'webhook': {'url': '', 'timeout': 6}},
        })
        self.assertEqual(status, 200)
        self.assertEqual(self.monitor.alert_system.config['webhook']['url'],
                         'https://discord.com/api/webhooks/segredo')

        # A remoção exige a opção explícita.
        status, _ = self.request('POST', '/api/config', {
            'alerts': {'webhook': {'url': '', 'clear_url': True}},
        })
        self.assertEqual(status, 200)
        self.assertEqual(self.monitor.alert_system.config['webhook']['url'], '')

    def test_post_rejeita_preco_negativo_e_nao_altera_o_monitor(self):
        status, body = self.request('POST', '/api/config', {
            'cost': {'price_per_kwh': -0.1, 'currency': 'USD'},
        })

        self.assertEqual(status, 400)
        self.assertIn('fields', body)
        self.assertEqual(self.monitor.price_per_kwh, 0)
        self.assertFalse(os.path.exists(self.config_path))

    def test_post_rejeita_moeda_fora_do_padrao_iso(self):
        status, body = self.request('POST', '/api/config', {
            'cost': {'price_per_kwh': 0.17, 'currency': 'US'},
        })

        self.assertEqual(status, 400)
        self.assertIn('Moeda', ' '.join(body['fields']))
        self.assertEqual(self.monitor.currency['code'], 'USD')

    def test_post_rejeita_url_de_tomada_que_nao_e_http(self):
        status, body = self.request('POST', '/api/config', {
            'plug': {'url': 'file:///etc/passwd', 'type': 'shelly'},
        })

        self.assertEqual(status, 400)
        self.assertIn('URL', ' '.join(body['fields']))
        self.assertEqual(self.monitor.plug.config['url'], '')

    def test_post_exige_json(self):
        status, body = self.request('POST', '/api/config', {'cost': {'price_per_kwh': 1}},
                                    content_type='text/plain')

        self.assertEqual(status, 400)
        self.assertIn('Content-Type', body['error'])

    def test_post_vazio_e_rejeitado(self):
        status, body = self.request('POST', '/api/config', {})

        self.assertEqual(status, 400)
        self.assertIn('Nenhuma configuração', body['error'])

    def test_cors_nao_libera_escrita_para_outra_origem(self):
        self.server.allow_cors = True
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            connection.request('OPTIONS', '/api/config', headers={
                'Origin': 'https://exemplo.invalido',
                'Access-Control-Request-Method': 'POST',
            })
            response = connection.getresponse()
            response.read()
        finally:
            connection.close()

        self.assertEqual(response.status, 204)
        self.assertEqual(response.getheader('Access-Control-Allow-Origin'), '*')
        self.assertNotIn('POST', response.getheader('Access-Control-Allow-Methods', ''))


class WebServerCollectorTests(unittest.TestCase):
    def test_servidor_web_nao_forca_uma_gravacao_por_amostra(self):
        """O dashboard grava agregados no lote padrão, não uma linha por leitura."""
        class FakeMonitor:
            def __init__(self, config, calibration_sink=None):
                self.config = config
                self.db_path = '/tmp/fake-history.db'
                self.running = False

            def run_loop(self):
                return

            def request_stop(self):
                return

            def stop(self):
                return

        with mock.patch('server.PowerMonitor', FakeMonitor), \
             mock.patch('server.apply_to_monitor'), \
             mock.patch('server.load_config', return_value={'sample_interval': 7}):
            server = PowerMonitorServer('127.0.0.1', 0)
            server.start()
            try:
                self.assertNotIn('persist_every', server.monitor.config)
                self.assertEqual(server.monitor.config['sample_interval'], 7)
            finally:
                server.stop()


class DashboardSettingsMarkupTests(unittest.TestCase):
    def test_dashboard_tem_os_botoes_preco_alertas_e_versao(self):
        html = (PROJECT_ROOT / 'index.html').read_text(encoding='utf-8')

        for needle in ('id="settingsBtn"', 'id="alertsBtn"', 'id="costSettingsBtn"',
                       'id="cfgPrice"', 'id="settingsModal"', 'id="alertsModal"',
                       'id="appVersion"', 'id="webhookClearUrl"',
                       "fetch('/api/config'", "document.title = 'PowerMonitor Pro '"):
            self.assertIn(needle, html)


if __name__ == '__main__':
    unittest.main()
