"""
PowerMonitor Pro - Instalação rápida

Instala as dependências no interpretador atual e cria o diretório `data/`.
Não sobrescreve a configuração existente.
"""

import os
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(PROJECT_ROOT, 'data', 'config.json')

DEFAULT_CONFIG = {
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
}


def install_dependencies():
    print('Instalando dependências...')
    result = subprocess.run(
        [sys.executable, '-m', 'pip', 'install', '-r',
         os.path.join(PROJECT_ROOT, 'requirements.txt')],
        cwd=PROJECT_ROOT,
    )
    if result.returncode != 0:
        print('[ERRO] pip falhou. Rode manualmente: '
              f'"{sys.executable} -m pip install -r requirements.txt"')
        return False
    return True


def create_config():
    os.makedirs(os.path.join(PROJECT_ROOT, 'data'), exist_ok=True)
    if os.path.exists(CONFIG_PATH):
        print('Configuração existente preservada em data/config.json')
        return True
    from modules.config_store import save_config
    save_config(DEFAULT_CONFIG, CONFIG_PATH)
    print('Configuração padrão criada em data/config.json')
    return True


def main():
    print('PowerMonitor Pro - Instalador')
    print('=' * 40)

    if sys.version_info < (3, 9):
        print('[ERRO] Python 3.9+ é necessário.')
        return 1

    if not install_dependencies():
        return 1
    create_config()

    print('\nInstalação concluída.')
    print('  python main.py            # interface gráfica')
    print('  python main.py --web      # dashboard no navegador')
    print('  python main.py --once     # uma amostra no terminal')
    print('  python main.py --calibrate  # calibrar com uma medição real')
    return 0


if __name__ == '__main__':
    sys.exit(main())
