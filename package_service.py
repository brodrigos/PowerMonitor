"""
PowerMonitor Pro - executável do serviço do Windows

Gera `dist/PowerMonitorService/PowerMonitorService.exe` a partir de
`service_windows.py`. O executável instala e roda o dashboard web como serviço
(`PowerMonitorService.exe install`), sem interface gráfica.

Precisa ser executado **no Windows**: o pywin32 e o PyInstaller não produzem um
binário de serviço a partir de outro sistema operacional.
"""

import os
import shutil
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
APP_NAME = 'PowerMonitorService'

# O pywin32 importa esses módulos de forma dinâmica; sem eles o serviço sobe e
# morre com "ModuleNotFoundError" depois de instalado.
HIDDEN_IMPORTS = (
    'psutil',
    'servicemanager',
    'win32timezone',
    'win32serviceutil',
    'win32service',
    'win32event',
    'win32api',
)


def ensure_pywin32():
    if os.name != 'nt':
        print('[ERRO] O serviço do Windows só pode ser empacotado no Windows.')
        print('       Num Windows: pip install -r requirements-windows.txt')
        return False
    try:
        import win32serviceutil  # noqa: F401
    except ImportError:
        print('[ERRO] pywin32 não está instalado. Rode:')
        print('       pip install -r requirements-windows.txt')
        return False
    return True


def ensure_pyinstaller():
    if shutil.which('pyinstaller'):
        return True
    print('PyInstaller não encontrado; instalando no interpretador atual...')
    result = subprocess.run([sys.executable, '-m', 'pip', 'install', 'pyinstaller'])
    return result.returncode == 0


def build():
    separator = ';' if os.name == 'nt' else ':'
    command = [
        sys.executable, '-m', 'PyInstaller',
        '--noconfirm', '--clean', '--console',
        '--name', APP_NAME,
        '--add-data', f'index.html{separator}.',
        '--collect-submodules', 'modules',
    ]
    for module in HIDDEN_IMPORTS:
        command += ['--hidden-import', module]
    command.append(os.path.join(PROJECT_ROOT, 'service_windows.py'))

    print('Executando:', ' '.join(command))
    result = subprocess.run(command, cwd=PROJECT_ROOT)
    if result.returncode != 0:
        print('[ERRO] Build falhou.')
        return False

    exe = os.path.join('dist', APP_NAME, f'{APP_NAME}.exe')
    print(f'\nExecutável em {exe}')
    print('Passos seguintes, num prompt como Administrador:')
    print(f'  {exe} install              # instala com início automático')
    print(f'  {exe} start                # sobe agora (dashboard em http://127.0.0.1:9090)')
    print(f'  {exe} debug                # primeiro plano, para ver erros')
    print(f'  {exe} remove               # desinstala')
    print('Logs: data/logs/service.log ao lado do executável.')
    return True


def main():
    print('PowerMonitor Pro - execução como serviço do Windows')
    print('=' * 50)
    if not ensure_pywin32():
        return 1
    if not ensure_pyinstaller():
        print('[ERRO] Não foi possível instalar o PyInstaller.')
        return 1
    return 0 if build() else 1


if __name__ == '__main__':
    sys.exit(main())
