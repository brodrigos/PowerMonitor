"""
PowerMonitor - Configuração persistida em um único lugar

Antes o instalador gravava `data/config.json`, a interface gravava e lia
`data/app_config.json` e o servidor não lia nenhum dos dois: as configurações
simplesmente não valiam para todos os pontos de entrada. Aqui há um caminho só.
"""

from __future__ import annotations

import json
import os

from modules.paths import data_file

# Ao rodar de um executável, `data/` fica ao lado do .exe (ver modules/paths.py)
CONFIG_PATH = data_file('config.json')

DEFAULTS = {
    'sample_interval': 3,
    'alerts': {
        'enabled': True,
        'max_power_watts': 250.0,
        'max_temperature': 85.0,
        'max_cpu_percent': 95.0,
        'max_ram_percent': 92.0,
        'alert_cooldown': 300.0,
    },
    'calibration': {'scale': 1.0, 'offset_watts': 0.0},
    'profile': {},
    # Servidor web (usado pelo serviço do Windows e por quem lê a configuração)
    'web': {'host': '127.0.0.1', 'port': 9090, 'verbose': False},
}

PROFILE_KEYS = (
    'cpu.tdp_watts',
    'gpu.tdp_watts',
    'psu.rating',
    'psu.watts',
    'monitor_watts',
    'fan_count',
    'peripherals_watts',
    'aio_pump_watts',
    'motherboard_watts',
    'ram_gb',
    'form_factor',
)


def _deep_merge(base, override):
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def load_config(path=None):
    """Lê a configuração, preenchendo com os padrões o que estiver faltando."""
    path = path or CONFIG_PATH
    config = json.loads(json.dumps(DEFAULTS))  # cópia profunda
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            stored = json.load(handle)
        if isinstance(stored, dict):
            _deep_merge(config, stored)
    except (OSError, json.JSONDecodeError):
        pass
    return config


def save_config(config, path=None):
    """Grava a configuração de forma atômica (nunca deixa o arquivo pela metade)."""
    path = path or CONFIG_PATH
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = f'{path}.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        json.dump(config, handle, indent=2, ensure_ascii=False)
    os.replace(temporary, path)
    return path


def update_config(updates, path=None):
    """Aplica mudanças parciais e salva."""
    config = load_config(path)
    _deep_merge(config, updates or {})
    save_config(config, path)
    return config


def _flatten(node, prefix=''):
    """Achata o perfil em caminhos ("cpu.tdp_watts", "psu.rating", ...).

    Desce em qualquer dicionário, inclusive em `psu`: tratá-lo como folha
    gerava a chave `psu`, que não está em PROFILE_KEYS, e potência/selo da
    fonte eram descartados ao carregar a configuração.
    """
    flat = {}
    for key, value in (node or {}).items():
        path = f'{prefix}.{key}' if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten(value, path))
        else:
            flat[path] = value
    return flat


def apply_to_monitor(monitor, config):
    """Empurra a configuração persistida para o monitor (intervalo, alertas,
    calibração e perfil de hardware)."""
    if not config:
        return monitor
    if config.get('sample_interval'):
        monitor.config['sample_interval'] = max(0.5, float(config['sample_interval']))
    if config.get('alerts') is not None and monitor.alert_system is not None:
        monitor.alert_system.update_config(config['alerts'])
    if config.get('calibration'):
        monitor.update_settings(calibration=config['calibration'])

    profile = config.get('profile') or {}
    profile_updates = {key: value for key, value in _flatten(profile).items()
                       if key in PROFILE_KEYS}
    if profile_updates:
        monitor.update_settings(profile_updates=profile_updates)
    return monitor
