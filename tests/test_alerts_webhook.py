"""Alertas: painel na API e notificação por webhook, sem tocar na rede."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.alert_system import AlertSystem  # noqa: E402


def _sample(watts=400.0, temperature=50.0):
    return {
        'total_power_watts': watts,
        'cpu_power': {'cpu_percent': 10.0, 'cpu_temp': temperature},
        'ram_usage': {'ram_percent': 20.0},
    }


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.sent = []

    def sender(self, url, payload, timeout):
        self.sent.append((url, payload, timeout))

    def system(self, webhook):
        return AlertSystem({'max_power_watts': 250.0, 'power_sustained_samples': 1,
                            'alert_cooldown': 0, 'webhook': webhook},
                           sender=self.sender, background=False)

    def test_generico_envia_texto_e_severidade(self):
        system = self.system({'url': 'http://hook', 'format': 'generic'})

        system.evaluate(_sample(watts=400.0))

        self.assertEqual(len(self.sent), 1)
        url, payload, _timeout = self.sent[0]
        self.assertEqual(url, 'http://hook')
        self.assertIn('400', payload['text'])
        self.assertEqual(payload['severity'], 'warning')
        self.assertEqual(payload['source'], 'powermonitor')

    def test_discord_usa_content(self):
        system = self.system({'url': 'http://discord', 'format': 'discord'})

        system.evaluate(_sample(temperature=95.0))

        _url, payload, _timeout = self.sent[0]
        self.assertIn('content', payload)
        self.assertNotIn('text', payload)

    def test_slack_usa_text(self):
        system = self.system({'url': 'http://slack', 'format': 'slack'})

        system.evaluate(_sample())

        _url, payload, _timeout = self.sent[0]
        self.assertEqual(set(payload), {'text'})

    def test_telegram_monta_a_url_do_bot(self):
        system = self.system({'format': 'telegram', 'telegram_bot_token': 'T0KEN',
                              'telegram_chat_id': '123'})

        system.evaluate(_sample())

        url, payload, _timeout = self.sent[0]
        self.assertEqual(url, 'https://api.telegram.org/botT0KEN/sendMessage')
        self.assertEqual(payload['chat_id'], '123')

    def test_telegram_sem_token_nao_envia(self):
        system = self.system({'format': 'telegram', 'url': 'http://hook'})

        system.evaluate(_sample())

        self.assertEqual(self.sent, [])

    def test_sem_url_nao_envia(self):
        system = self.system({'url': '', 'format': 'generic'})

        system.evaluate(_sample())

        self.assertEqual(self.sent, [])

    def test_falha_no_envio_fica_registrada(self):
        def sender(url, payload, timeout):
            raise OSError('sem rede')

        system = AlertSystem({'max_power_watts': 250.0, 'power_sustained_samples': 1,
                              'webhook': {'url': 'http://hook', 'format': 'generic'}},
                             sender=sender, background=False)

        system.evaluate(_sample())

        self.assertIn('sem rede', system.last_webhook_error)
        self.assertEqual(system.status()['webhook']['last_error'],
                         system.last_webhook_error)

    def test_cooldown_evita_rajada(self):
        system = AlertSystem({'max_power_watts': 250.0, 'power_sustained_samples': 1,
                              'alert_cooldown': 300,
                              'webhook': {'url': 'http://hook', 'format': 'generic'}},
                             sender=self.sender, background=False)

        system.evaluate(_sample())
        system.evaluate(_sample())

        self.assertEqual(len(system.get_alerts()), 1)
        self.assertEqual(len(self.sent), 1)

    def test_status_mostra_o_webhook_configurado(self):
        self.assertTrue(self.system({'url': 'http://hook', 'format': 'slack'})
                        .status()['webhook']['configured'])
        self.assertFalse(self.system({'url': '', 'format': 'slack'})
                         .status()['webhook']['configured'])


if __name__ == '__main__':
    unittest.main()
