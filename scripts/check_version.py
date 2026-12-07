"""Confere que a tag, `modules/version.py` e o instalador dizem o mesmo número.

Roda no workflow de release antes de montar os instaladores: uma tag
`v1.0.19` publicada com o app dizendo 1.0.18 gera um release que não combina
com `--version` nem com `GET /api/info`.

Uso:
    python scripts/check_version.py               # lê GITHUB_REF_NAME do ambiente
    python scripts/check_version.py v1.0.19       # tag explícita
    python scripts/check_version.py --ref-type branch   # só mostra e sai
"""

import argparse
import os
import re
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_PY = os.path.join(PROJECT_ROOT, 'modules', 'version.py')
ISS = os.path.join(PROJECT_ROOT, 'installer', 'PowerMonitor.iss')
VERSION_RE = re.compile(r'^\d+\.\d+\.\d+$')


def read_version(path=VERSION_PY):
    with open(path, encoding='utf-8') as handle:
        found = re.search(r"^__version__\s*=\s*'([^']+)'", handle.read(), re.MULTILINE)
    if not found:
        raise ValueError('__version__ não encontrado em %s' % path)
    return found.group(1)


def read_installer(path=ISS):
    with open(path, encoding='utf-8') as handle:
        found = re.search(r'#define\s+AppVersion\s+"([^"]+)"', handle.read())
    if not found:
        raise ValueError('AppVersion não encontrado em %s' % path)
    return found.group(1)


def check(tag, version, installer):
    """Lista dos problemas encontrados (vazia quando está tudo coerente)."""
    problemas = []
    if not VERSION_RE.match(str(version or '')):
        problemas.append('version.py não está em X.Y.Z: %r' % version)
    if str(tag or '') != 'v%s' % version:
        problemas.append('a tag %r não corresponde a v%s' % (tag, version))
    if str(installer or '') != str(version or ''):
        problemas.append('o instalador declara %s e o app %s' % (installer, version))
    return problemas


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag', nargs='?', default=os.environ.get('GITHUB_REF_NAME', ''))
    parser.add_argument('--ref-type', default=os.environ.get('GITHUB_REF_TYPE', 'tag'))
    parser.add_argument('--version-file', default=VERSION_PY)
    parser.add_argument('--installer-file', default=ISS)
    args = parser.parse_args(argv)

    # `workflow_dispatch` roda numa branch, onde o nome não é versão.
    if args.ref_type != 'tag':
        print('ref %r não é tag; nada a comparar' % args.tag)
        return 0

    try:
        version = read_version(args.version_file)
        installer = read_installer(args.installer_file)
    except (OSError, ValueError) as exc:
        sys.exit('não consegui ler a versão: %s' % exc)

    print('tag=%s version.py=%s instalador=%s' % (args.tag, version, installer))
    problemas = check(args.tag, version, installer)
    if problemas:
        sys.exit('\n'.join(['versão inconsistente:'] + problemas))
    print('versão consistente: v%s' % version)
    return 0


if __name__ == '__main__':
    sys.exit(main())
