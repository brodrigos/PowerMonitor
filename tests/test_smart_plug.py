"""Tomada inteligente: leitura de watts em Shelly/Tasmota/genérico, sem rede."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.smart_plug import SmartPlug, parse_power  # noqa: E402


class ParserTests(unittest.TestCase):
    def test_shelly_gen2(self):
        payload = json.dumps({'switch:0': {'output': True, 'apower': 42.7}})
        self.assertAlmostEqual(parse_power(payload, 'shelly'), 42.7, places=3)

    def test_shelly_gen1(self):
        payload = json.dumps({'meters': [{'power': 12.5, 'total': 100}]})
        self.assertAlmostEqual(parse_power(payload, 'shelly'), 12.5, places=3)

    def test_tasmota(self):
        payload = json.dumps({'StatusSNS': {'ENERGY': {'Power': 87, 'Voltage': 220}}})
        self.assertAlmostEqual(parse_power(payload, 'tasmota'), 87.0, places=3)

    def test_generico_com_chave_conhecida(self):
        self.assertAlmostEqual(parse_power(json.dumps({'data': {'watts': 33.3}})), 33.3, places=3)
        self.assertAlmostEqual(parse_power(json.dumps({'ActivePower': 55})), 55.0, places=3)

    def test_numero_puro_e_virgula_decimal(self):
        self.assertAlmostEqual(parse_power('64.5'), 64.5, places=3)
        self.assertAlmostEqual(parse_power('64,5 W'), 64.5, places=3)

    def test_resposta_sem_potencia(self):
        self.assertIsNone(parse_power(json.dumps({'online': True}), 'shelly'))
        self.assertIsNone(parse_power('erro', 'tasmota'))


class _FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SmartPlugTests(unittest.TestCase):
    def build(self, watts_sequence, interval=30.0):
        self.calls = []
        self.clock = _FakeClock()
        sequence = list(watts_sequence)

        def fetcher(url, timeout):
            self.calls.append(url)
            value = sequence[min(len(self.calls) - 1, len(sequence) - 1)]
            if isinstance(value, Exception):
                raise value
            return json.dumps({'switch:0': {'apower': value}})

        plug = SmartPlug({'enabled': True, 'url': 'http://plug/status',
                          'type': 'shelly', 'interval': interval},
                         fetcher=fetcher, clock=self.clock)
        return plug

    def test_le_e_respeita_o_intervalo(self):
        plug = self.build([10.0, 20.0], interval=30.0)

        first = plug.sample()
        self.assertTrue(first['fresh'])
        self.assertAlmostEqual(first['watts'], 10.0, places=3)

        self.clock.now += 5
        second = plug.sample()
        self.assertFalse(second['fresh'])
        self.assertAlmostEqual(second['watts'], 10.0, places=3)
        self.assertEqual(len(self.calls), 1)

        self.clock.now += 40
        third = plug.sample()
        self.assertTrue(third['fresh'])
        self.assertAlmostEqual(third['watts'], 20.0, places=3)

    def test_erro_de_rede_nao_derruba_a_coleta(self):
        plug = self.build([OSError('sem rota')])

        state = plug.sample()

        self.assertFalse(state['fresh'])
        self.assertIsNone(state['watts'])
        self.assertIn('OSError', state['error'])
        self.assertIn('OSError', plug.status()['last_error'])

    def test_desligada_nao_faz_requisicao(self):
        plug = SmartPlug({'enabled': False, 'url': 'http://plug/status'},
                         fetcher=lambda url, timeout: self.fail('não deveria ler'))

        state = plug.sample()

        self.assertFalse(state['enabled'])
        self.assertFalse(state['fresh'])
        self.assertFalse(plug.status()['enabled'])

    def test_sem_url_nao_esta_habilitada(self):
        self.assertFalse(SmartPlug({'enabled': True, 'url': ''}).enabled)


if __name__ == '__main__':
    unittest.main()
