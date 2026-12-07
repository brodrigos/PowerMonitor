"""
Monta o ZIP do instalador portátil do PowerMonitor.

O ZIP contém o projeto no commit atual (via `git archive`) com `instalar.bat` e
`desinstalar.bat` na raiz, que é o que o usuário executa depois de extrair.

Uso:
    python installer/make_zip.py                 # versão lida do .iss
    python installer/make_zip.py --version 1.0.3

Saída: installer/Output/PowerMonitor-<versão>-instalador.zip
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import zipfile

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(PROJECT_ROOT, 'installer', 'Output')
ISS_PATH = os.path.join(PROJECT_ROOT, 'installer', 'PowerMonitor.iss')


def version_from_iss():
    with open(ISS_PATH, 'r', encoding='utf-8') as handle:
        match = re.search(r'#define\s+AppVersion\s+"([^"]+)"', handle.read())
    if not match:
        raise SystemExit('Não encontrei "#define AppVersion" em installer/PowerMonitor.iss')
    return match.group(1)


def git_archive(prefix):
    command = ['git', 'archive', '--format=zip', f'--prefix={prefix}', 'HEAD']
    result = subprocess.run(command, cwd=PROJECT_ROOT, capture_output=True)
    if result.returncode != 0:
        raise SystemExit('git archive falhou: ' + result.stderr.decode(errors='replace'))
    return result.stdout


def build_zip(version):
    prefix = f'PowerMonitor-{version}/'
    archive = git_archive(prefix)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    destination = os.path.join(OUTPUT_DIR, f'PowerMonitor-{version}-instalador.zip')

    with zipfile.ZipFile(io.BytesIO(archive)) as source, \
            zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        # Os .bat que o usuário executa ficam na raiz; copiados do disco para
        # preservar as quebras de linha (o cmd.exe é sensível a isso).
        for name in ('instalar.bat', 'desinstalar.bat'):
            path = os.path.join(PROJECT_ROOT, 'installer', name)
            with open(path, 'rb') as handle:
                target.writestr(prefix + name, handle.read())

    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default=None,
                        help='versão do pacote (padrão: AppVersion do .iss)')
    options = parser.parse_args(argv)

    version = options.version or version_from_iss()
    version = version.lstrip('v')
    destination = build_zip(version)
    size = os.path.getsize(destination)
    print(f'{os.path.relpath(destination, PROJECT_ROOT)} ({size / 1024:.0f} KB)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
