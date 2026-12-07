"""
PowerMonitor - Tomada inteligente como referência de medição

O projeto estima a potência da tomada sem equipamento de medição. Quando existe
uma tomada inteligente na mesma rede (Shelly, Tasmota, ESPHome ou qualquer
aparelho que devolva um JSON com a potência), ela é a melhor referência
possível para **calibrar** o modelo em vez de apenas conferi-lo à mão pelo
`--calibrate`.

Este módulo só faz uma coisa: ler a potência em watts de uma URL HTTP local,
tolerando os formatos mais comuns e falhando em silêncio (sem derrubar a
coleta). Quem transforma as leituras em calibração é
`modules/auto_calibration.py`.

Configuração (`data/config.json`):

    "plug": {
      "enabled": true,
      "type": "shelly",              // shelly | tasmota | generic
      "url": "http://192.168.0.50/status",
      "timeout": 3.0,
      "interval": 30.0               // segundos entre leituras
    }
"""

from __future__ import annotations

import json
import re
from datetime import datetime

DEFAULT_PLUG = {
    'enabled': False,
    'type': 'shelly',
    'url': '',
    'timeout': 3.0,
    'interval': 30.0,
}

# Chaves procuradas quando o formato não é reconhecido (busca em profundidade).
POWER_KEYS = ('apower', 'power', 'watts', 'active_power', 'power_watts',
              'Power', 'ActivePower', 'current_power')

MAX_DEPTH = 6
MAX_ITEMS = 25


def _as_watts(value):
    try:
        watts = float(value)
    except (TypeError, ValueError):
        return None
    return watts if watts >= 0 else None


def _find_key(node, keys, depth=0):
    """Primeiro valor numérico com um dos nomes procurados, em qualquer nível."""
    if depth > MAX_DEPTH:
        return None
    if isinstance(node, dict):
        for key in keys:
            if key in node:
                watts = _as_watts(node[key])
                if watts is not None:
                    return watts
        for value in list(node.values())[:MAX_ITEMS]:
            watts = _find_key(value, keys, depth + 1)
            if watts is not None:
                return watts
    elif isinstance(node, list):
        for item in node[:MAX_ITEMS]:
            watts = _find_key(item, keys, depth + 1)
            if watts is not None:
                return watts
    return None


def parse_power(text, kind='generic'):
    """Extrai watts de uma resposta HTTP (JSON ou número puro).

    Devolve `None` quando a resposta não tem potência legível.
    """
    kind = str(kind or 'generic').lower()
    payload = None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        payload = None

    if isinstance(payload, (int, float)) and not isinstance(payload, bool):
        return _as_watts(payload)
    if payload is None:
        # Texto puro, com unidade ou vírgula decimal: "64.5", "64,5 W".
        match = re.match(r'\s*([-+]?\d+(?:[.,]\d+)?)', str(text or ''))
        return _as_watts(match.group(1).replace(',', '.')) if match else None

    if kind == 'shelly':
        # Gen2 (/rpc/Shelly.GetStatus): {"switch:0": {"apower": 12.3}, ...}
        # Gen1 (/status): {"meters": [{"power": 12.3}]} ou {"emeters": [...]}
        for key, child in payload.items():
            if isinstance(key, str) and key.startswith('switch') and isinstance(child, dict):
                watts = _as_watts(child.get('apower'))
                if watts is not None:
                    return watts
        for channel in ('meters', 'emeters'):
            watts = _find_key(payload.get(channel), ('power', 'apower'))
            if watts is not None:
                return watts
        return _find_key(payload, POWER_KEYS)

    if kind == 'tasmota':
        for path in (('StatusSNS', 'ENERGY', 'Power'), ('ENERGY', 'Power')):
            node = payload
            for step in path:
                node = node.get(step) if isinstance(node, dict) else None
            watts = _as_watts(node)
            if watts is not None:
                return watts
        return _find_key(payload, POWER_KEYS)

    return _find_key(payload, POWER_KEYS)


def _http_get(url, timeout=3.0):
    """GET simples com urllib (sem dependência nova)."""
    import urllib.request

    request = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(request, timeout=float(timeout or 3.0)) as response:
        return response.read().decode('utf-8', errors='replace')


class SmartPlug:
    """Leitura periódica da potência real, com cache por `interval`."""

    def __init__(self, config=None, fetcher=None, clock=None):
        self.config = dict(DEFAULT_PLUG)
        self.config.update(config or {})
        self._fetcher = fetcher or _http_get
        self._clock = clock or (lambda: __import__('time').monotonic())
        self.last_watts = None
        self.last_read = None
        self.last_error = None
        self._last_attempt = None

    @property
    def enabled(self):
        return bool(self.config.get('enabled')) and bool(self.config.get('url'))

    @property
    def interval(self):
        try:
            return max(1.0, float(self.config.get('interval') or 30.0))
        except (TypeError, ValueError):
            return 30.0

    def update_config(self, config):
        self.config.update(config or {})

    def read(self):
        """Uma leitura imediata. Levanta exceção se a tomada não responder."""
        text = self._fetcher(self.config.get('url'), self.config.get('timeout') or 3.0)
        watts = parse_power(text, self.config.get('type'))
        if watts is None:
            raise ValueError('resposta da tomada sem potência reconhecível')
        return watts

    def sample(self, force=False):
        """Devolve `{'watts', 'fresh', 'error', 'read_at'}` respeitando `interval`.

        `fresh=True` só quando houve uma leitura nova agora — é o que evita
        alimentar a calibração com o mesmo valor várias vezes.
        """
        now = self._clock()
        state = {
            'enabled': self.enabled,
            'watts': self.last_watts,
            'fresh': False,
            'error': self.last_error,
            'read_at': self.last_read,
        }
        if not self.enabled:
            return state
        if not force and self._last_attempt is not None and now - self._last_attempt < self.interval:
            return state

        self._last_attempt = now
        try:
            watts = self.read()
        except Exception as exc:      # rede, HTTP, JSON: nunca derruba a coleta
            self.last_error = f'{type(exc).__name__}: {exc}'
            state['error'] = self.last_error
            return state

        self.last_watts = watts
        self.last_error = None
        self.last_read = datetime.now().isoformat(timespec='seconds')
        state.update({'watts': watts, 'fresh': True, 'error': None, 'read_at': self.last_read})
        return state

    def status(self):
        return {
            'enabled': self.enabled,
            'type': self.config.get('type'),
            'url': self.config.get('url') or None,
            'interval': self.interval,
            'last_watts': self.last_watts,
            'last_read': self.last_read,
            'last_error': self.last_error,
        }
