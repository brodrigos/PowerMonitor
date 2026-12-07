"""Alertas gravados no SQLite: histórico entre reinícios e resultado do webhook."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.alert_system import AlertSystem  # noqa: E402
from modules.power_monitor import PowerMonitor  # noqa: E402
from modules.storage import HistoryStore  # noqa: E402


def _sample(watts=400.0, temperature=50.0):
    return {
        'total_power_watts': watts,
        'cpu_power': {'cpu_percent': 10.0, 'cpu_temp': temperature},
        'ram_usage': {'ram_percent': 20.0},
    }


class AlertStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, 'history.db')
        self.store = HistoryStore(self.path)

    def system(self, webhook=None, sender=None):
        config = {'max_power_watts': 250.0, 'power_sustained_samples': 1,
                  'alert_cooldown': 0,
                  'webhook': webhook or {'url': '', 'format': 'generic'}}
        return AlertSystem(config, sender=sender, background=False, store=self.store)

    def test_alerta_fica_gravado_com_o_estado_do_webhook(self):
        enviados = []
        system = self.system({'url': 'http://hook', 'format': 'generic'},
                             sender=lambda url, payload, timeout: enviados.append(url))

        system.evaluate(_sample(watts=400.0))

        alerts = self.store.load_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['type'], 'power_high')
        self.assertIn('400', alerts[0]['message'])
        self.assertEqual(alerts[0]['webhook'], {'status': 'sent', 'error': None})
        self.assertEqual(enviados, ['http://hook'])

    def test_falha_no_webhook_fica_no_historico(self):
        def sender(url, payload, timeout):
            raise OSError('sem rede')

        system = self.system({'url': 'http://hook', 'format': 'slack'}, sender=sender)

        system.evaluate(_sample())

        alert = self.store.load_alerts()[0]
        self.assertEqual(alert['webhook']['status'], 'failed')
        self.assertIn('sem rede', alert['webhook']['error'])

    def test_sem_webhook_marca_como_ignorado(self):
        self.system().evaluate(_sample())

        self.assertEqual(self.store.load_alerts()[0]['webhook']['status'], 'skipped')

    def test_historico_sobrevive_a_nova_instancia(self):
        self.system().evaluate(_sample(watts=400.0))

        outro = AlertSystem({'webhook': {'url': ''}}, background=False, store=self.store)

        self.assertEqual(len(outro.get_alerts()), 0, 'memória começa vazia')
        self.assertEqual(len(outro.history(10)), 1, 'histórico vem do banco')
        self.assertEqual(outro.status()['stored'], 1)

    def test_monitor_grava_e_le_os_alertas(self):
        monitor = PowerMonitor({'storage_file': self.path, 'sample_interval': 86400})

        # O padrão exige 3 amostras seguidas acima do limite (power_sustained_samples).
        for _ in range(3):
            monitor.alert_system.evaluate(_sample(watts=400.0))

        self.assertIs(monitor.alert_system.store, monitor.store)
        alerts = monitor.get_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['type'], 'power_high')
        self.assertEqual(monitor.info()['storage']['alerts'], 1)

    def test_retencao_apaga_alertas_antigos(self):
        antigo = (datetime.now() - timedelta(days=90)).isoformat(timespec='seconds')
        self.store.insert_alert({'timestamp': antigo, 'type': 'power_high',
                                 'message': 'antigo', 'severity': 'warning'}, 'skipped')
        self.system().evaluate(_sample())

        removed = self.store.prune(alerts_before=(datetime.now() - timedelta(days=30))
                                   .isoformat(timespec='seconds'))

        self.assertEqual(removed['alerts'], 1)
        self.assertIn('Consumo', self.store.load_alerts()[0]['message'])


if __name__ == '__main__':
    unittest.main()
