"""
PowerMonitor Pro - Empacotamento com PyInstaller

A versão anterior gerava um .spec com parâmetros que não existem no PyInstaller
atual (`noquery_reuse`, `kernel`, `lint`, `privileges_required`...) e com o
argumento `icon` repetido em EXE, o que faz o build falhar com SyntaxError.
Aqui o comando é direto e o resultado é verificado.
"""

import os
import shutil
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
APP_NAME = 'PowerMonitor'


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
        '--noconfirm', '--clean', '--windowed',
        '--name', APP_NAME,
        '--add-data', f'index.html{separator}.',
        # Chart.js embutido (dashboard sem CDN): `vendor/` vai para a mesma
        # pasta embutida, de onde `server.py` o serve em /vendor/.
        '--add-data', f'vendor{separator}vendor',
        '--collect-submodules', 'modules',
        '--hidden-import', 'psutil',
        os.path.join(PROJECT_ROOT, 'main.py'),
    ]
    print('Executando:', ' '.join(command))
    result = subprocess.run(command, cwd=PROJECT_ROOT)
    if result.returncode != 0:
        print('[ERRO] Build falhou.')
        return False
    print(f'\nExecutável em dist/{APP_NAME}/')
    print('Para uma interface sem console, use --windowed (já aplicado). '
          'O dashboard web continua disponível com "main.exe --web".')
    return True


def main():
    print('PowerMonitor Pro - Empacotamento')
    print('=' * 40)
    if not ensure_pyinstaller():
        print('[ERRO] Não foi possível instalar o PyInstaller.')
        return 1
    return 0 if build() else 1


if __name__ == '__main__':
    sys.exit(main())
