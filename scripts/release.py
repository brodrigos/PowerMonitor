"""Publica uma versão do PowerMonitor com um único comando.

É o fluxo que era repetido à mão a cada release:

1. valida a versão (X.Y.Z, ainda não publicada) e a árvore de trabalho;
2. atualiza a versão em `modules/version.py` e `installer/PowerMonitor.iss`;
3. roda a suíte de testes local antes de qualquer push;
4. faz commit, cria a tag anotada e empurra `main` e a tag;
5. espera o workflow `instalador` da tag terminar (testes Linux e Windows,
   executáveis, Inno Setup, ZIP e anexos do release);
6. escreve as notas do release: commits desde a versão anterior, arquivos
   anexados e, opcionalmente, um texto extra (`--notes arquivo.md`);
7. remove os releases e as tags anteriores, para sobrar **uma única versão
   baixável**;
8. confere pela API que restou exatamente um release e uma tag.

Uso:

    python scripts/release.py                  # próxima patch: 1.0.17 -> 1.0.18
    python scripts/release.py 1.1.0            # versão explícita
    python scripts/release.py --dry-run        # mostra tudo, não altera nada
    python scripts/release.py --notes notas.md # texto extra no topo das notas

Credenciais: `GITHUB_TOKEN` ou `github_token` no ambiente (nunca é impresso).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REPO = 'brodrigos/PowerMonitor'
VERSION_PY = os.path.join('modules', 'version.py')
ISS = os.path.join('installer', 'PowerMonitor.iss')
VERSION_RE = re.compile(r'^\d+\.\d+\.\d+$')
TAG_PREFIX = 'v'
# O `layout` também roda em pushes de tag (ele observa `index.html` e
# `vendor/**`), então a busca por runs da tag encontra mais de um. Só este
# workflow monta e anexa os arquivos do release; esperar pelo outro poderia
# travar o script ou liberar o release antes dos anexos existirem.
WORKFLOW_NAME = 'instalador'
WORKFLOW_FILE = 'release.yml'
# Commit do próprio script não entra nas notas: ele só repete o número.
RUIDO = re.compile(r'^chore: vers[ãa]o\b', re.IGNORECASE)


# --------------------------------------------------------------------------
# Versão e arquivos
# --------------------------------------------------------------------------
def parse_version(text):
    """Devolve (maior, menor, correção) ou levanta ValueError."""
    texto = str(text).strip()
    if not VERSION_RE.match(texto):
        raise ValueError('versão deve ser X.Y.Z (ex.: 1.0.18), recebi %r' % texto)
    return tuple(int(parte) for parte in texto.split('.'))


def next_patch(version):
    maior, menor, correcao = parse_version(version)
    return '%d.%d.%d' % (maior, menor, correcao + 1)


def bump_py(text, version):
    """Troca `__version__ = '...'` mantendo o resto do arquivo intacto."""
    novo, trocas = re.subn(r"(__version__\s*=\s*)'[^']*'", r"\g<1>'%s'" % version, text)
    if trocas != 1:
        raise ValueError("esperava exatamente um __version__ em modules/version.py")
    return novo


def bump_iss(text, version):
    """Troca `#define AppVersion "..."` mantendo o resto do .iss intacto."""
    novo, trocas = re.subn(r'(#define\s+AppVersion\s+)"[^"]*"', r'\g<1>"%s"' % version, text)
    if trocas != 1:
        raise ValueError('esperava exatamente um AppVersion em installer/PowerMonitor.iss')
    return novo


def read_text(path):
    # newline='' preserva as quebras de linha exatas (o .iss está em CRLF).
    with open(path, encoding='utf-8', newline='') as handle:
        return handle.read()


def write_text(path, text):
    with open(path, 'w', encoding='utf-8', newline='') as handle:
        handle.write(text)


def apply_version(version, root=PROJECT_ROOT):
    """Atualiza os dois arquivos da versão e devolve os caminhos alterados."""
    alterados = []
    for relativo, funcao in ((VERSION_PY, bump_py), (ISS, bump_iss)):
        caminho = os.path.join(root, relativo)
        atual = read_text(caminho)
        novo = funcao(atual, version)
        if novo != atual:
            write_text(caminho, novo)
            alterados.append(relativo)
    return alterados


# --------------------------------------------------------------------------
# Notas do release
# --------------------------------------------------------------------------
def format_bytes(tamanho):
    if tamanho >= 1024 * 1024:
        return '%.1f MB' % (tamanho / (1024.0 * 1024.0))
    return '%.0f KB' % (tamanho / 1024.0)


def build_notes(version, commits, assets=(), extra='', anterior=None):
    """Monta o corpo do release em Markdown.

    `commits` são os assuntos (uma linha) desde o release anterior; `assets`
    são os anexos publicados pelo workflow; `extra` é o texto do `--notes`.
    """
    linhas = []
    if extra.strip():
        linhas += [extra.strip(), '']
    if anterior:
        linhas += ['## Mudanças desde %s' % anterior, '']
    else:
        linhas += ['## Mudanças', '']
    uteis = [c.strip() for c in commits if c.strip() and not RUIDO.match(c.strip())]
    if uteis:
        linhas += ['- ' + assunto for assunto in uteis]
    else:
        linhas.append('- Nenhuma mudança registrada desde a versão anterior.')
    linhas.append('')
    if assets:
        # Com anexos, os nomes já aparecem na lista abaixo dos botões de
        # download: repetir numa linha final só duplicava o mesmo texto.
        linhas += ['## Arquivos', '']
        linhas += ['- `%s` (%s)' % (nome, format_bytes(tamanho)) for nome, tamanho in assets]
    else:
        linhas.append('**Instalador:** `PowerMonitorSetup-%s.exe` · '
                      '**portátil:** `PowerMonitor-%s-instalador.zip`' % (version, version))
    return '\n'.join(linhas).strip() + '\n'


def releases_to_remove(releases, keep_tag):
    """Releases que precisam sair para sobrar só a versão nova."""
    return [r for r in releases if r.get('tag_name') != keep_tag]


def is_release_workflow(run):
    """O run é do workflow que publica os anexos do release?"""
    nome = (run.get('name') or '').strip()
    caminho = (run.get('path') or '').replace('\\', '/')
    return (nome == WORKFLOW_NAME or caminho == WORKFLOW_FILE
            or caminho.endswith('/' + WORKFLOW_FILE))


# --------------------------------------------------------------------------
# GitHub
# --------------------------------------------------------------------------
class GitHub:
    def __init__(self, repo=DEFAULT_REPO, token=None, base='https://api.github.com'):
        self.repo = repo
        self.token = token
        self.base = base.rstrip('/')

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'powermonitor-release',
            'X-GitHub-Api-Version': '2022-11-28',
        }
        if self.token:
            headers['Authorization'] = 'token ' + self.token
        if data is not None:
            headers['Content-Type'] = 'application/json'
        url = '%s/repos/%s%s' % (self.base, self.repo, path)
        pedido = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(pedido, timeout=30) as resposta:
                corpo = resposta.read().decode('utf-8')
                return resposta.status, (json.loads(corpo) if corpo.strip() else None)
        except urllib.error.HTTPError as erro:
            return erro.code, erro.read().decode('utf-8', 'replace')[:500]

    def get(self, path):
        status, corpo = self.request('GET', path)
        if status >= 300:
            raise SystemExit('GitHub GET %s falhou (%s): %s' % (path, status, corpo))
        return corpo

    def releases(self):
        return self.get('/releases?per_page=100')

    def tags(self):
        return [item['ref'].replace('refs/tags/', '') for item in self.get('/git/refs/tags')]

    def patch_release(self, release_id, campos):
        status, corpo = self.request('PATCH', '/releases/%s' % release_id, campos)
        if status >= 300:
            raise SystemExit('não consegui escrever as notas do release (%s): %s'
                             % (status, corpo))
        return corpo

    def delete_release(self, release_id, tag):
        status, corpo = self.request('DELETE', '/releases/%s' % release_id)
        if status not in (200, 204):
            raise SystemExit('não consegui remover o release %s (%s): %s'
                             % (tag, status, corpo))

    def delete_tag(self, tag):
        status, corpo = self.request('DELETE', '/git/refs/tags/%s' % tag)
        if status not in (200, 204, 422):  # 422: a tag já não existia
            raise SystemExit('não consegui remover a tag %s (%s): %s' % (tag, status, corpo))

    def workflow_run(self, sha, tag):
        runs = self.get('/actions/runs?event=push&per_page=50').get('workflow_runs', [])
        for run in runs:
            if (run.get('head_sha') == sha and run.get('head_branch') == tag
                    and is_release_workflow(run)):
                return run
        return None

    def await_workflow(self, sha, tag, timeout=1800, interval=15, log=print):
        limite = time.monotonic() + timeout
        while True:
            run = self.workflow_run(sha, tag)
            if run and run.get('status') == 'completed':
                log('  CI %s: %s' % (run['id'], run.get('conclusion')))
                if run.get('conclusion') != 'success':
                    raise SystemExit('o workflow da tag %s falhou: %s'
                                     % (tag, run.get('html_url')))
                return run
            if time.monotonic() >= limite:
                raise SystemExit('o workflow da tag %s não terminou em %d s: %s'
                                 % (tag, timeout, (run or {}).get('html_url', 'não encontrado')))
            time.sleep(interval)


# --------------------------------------------------------------------------
# Git e testes
# --------------------------------------------------------------------------
def git(*args, check=True, capture=True, env=None):
    processo = subprocess.run(['git'] + list(args), cwd=PROJECT_ROOT, text=True, env=env,
                              stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.STDOUT if capture else None)
    if check and processo.returncode != 0:
        raise SystemExit('git %s falhou:\n%s' % (' '.join(args), processo.stdout or ''))
    return (processo.stdout or '').strip()


def git_push(args, token, log=print):
    """Push usando o token do ambiente sem colocá-lo na linha de comando."""
    env = dict(os.environ)
    comando = ['git']
    if token:
        env['GITHUB_TOKEN'] = token
        # Ajudante expande a variável dentro do shell do git: o token não
        # aparece em `ps` nem em `git remote -v`.
        comando += ['-c', 'credential.helper=!f() { '
                          'echo "username=x-access-token"; '
                          'echo "password=$GITHUB_TOKEN"; }; f']
    comando += list(args)
    log('$ ' + ' '.join(['git'] + list(args)))
    processo = subprocess.run(comando, cwd=PROJECT_ROOT, env=env)
    if processo.returncode != 0:
        raise SystemExit('git %s falhou' % ' '.join(args))


def run_tests(log=print):
    log('$ python -m unittest discover -s tests')
    processo = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'],
                              cwd=PROJECT_ROOT, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    saida = processo.stdout or ''
    for linha in saida.splitlines():
        if linha.startswith(('Ran ', 'OK', 'FAILED', 'ERROR')):
            log('  ' + linha)
    if processo.returncode != 0:
        print(saida[-4000:], file=sys.stderr)
        raise SystemExit('a suíte de testes falhou; nada foi publicado')


def commits_since(previous_tag):
    """Assuntos dos commits desde o release anterior (tag local, se existir)."""
    if previous_tag and git('tag', '-l', previous_tag):
        return git('log', '--no-merges', '--pretty=format:%s',
                   '%s..HEAD' % previous_tag).splitlines()
    return git('log', '--no-merges', '--pretty=format:%s', '-20').splitlines()


def delete_local_tag(tag):
    """Remove a tag do clone local, se ainda existir depois do remoto."""
    if git('tag', '-l', tag):
        git('tag', '-d', tag)
        return True
    return False


def previous_tag(releases, keep_tag):
    for release in releases:
        tag = release.get('tag_name')
        if tag and tag != keep_tag:
            return tag
    return None


# --------------------------------------------------------------------------
# Fluxo principal
# --------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(description='Publica um release do PowerMonitor.')
    parser.add_argument('version', nargs='?', help='versão X.Y.Z (padrão: próxima patch)')
    parser.add_argument('--repo', default=DEFAULT_REPO, help='dono/repositório no GitHub')
    parser.add_argument('--notes', help='arquivo Markdown com texto extra para o topo das notas')
    parser.add_argument('--dry-run', action='store_true', help='mostra o plano sem alterar nada')
    parser.add_argument('--skip-tests', action='store_true', help='pula a suíte local (não recomendado)')
    parser.add_argument('--ci-timeout', type=int, default=1800,
                        help='segundos de espera pelo workflow da tag (padrão: 1800)')
    args = parser.parse_args(argv)

    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('github_token')
    if not token and not args.dry_run:
        raise SystemExit('defina GITHUB_TOKEN (ou github_token) para publicar')
    api = GitHub(args.repo, token)

    atual = read_text(os.path.join(PROJECT_ROOT, VERSION_PY))
    achado = re.search(r"__version__\s*=\s*'([^']+)'", atual)
    if not achado:
        raise SystemExit('não encontrei __version__ em modules/version.py')
    versao_atual = achado.group(1)

    versao = args.version or next_patch(versao_atual)
    parse_version(versao)
    if parse_version(versao) <= parse_version(versao_atual):
        raise SystemExit('a versão %s precisa ser maior que a atual (%s)' % (versao, versao_atual))
    tag = TAG_PREFIX + versao

    sujo = git('status', '--porcelain')
    if sujo and not args.dry_run:
        raise SystemExit('há mudanças não commitadas:\n%s' % sujo)

    releases = api.releases()
    if any(r.get('tag_name') == tag for r in releases) or tag in api.tags():
        raise SystemExit('%s já está publicada' % tag)

    anterior = previous_tag(releases, tag)
    commits = commits_since(anterior)
    extra = read_text(args.notes) if args.notes else ''
    remover = releases_to_remove(releases, tag)
    notas = build_notes(versao, commits, extra=extra, anterior=anterior)

    print('versão: %s -> %s (%s)' % (versao_atual, versao, tag))
    print('anterior: %s' % (anterior or '—'))
    print('releases que serão removidos: %s' %
          (', '.join(r['tag_name'] for r in remover) if remover else 'nenhum'))
    print('--- notas ---')
    print(notas)

    if args.dry_run:
        print('--- dry-run: nada foi alterado ---')
        return 0

    if not args.skip_tests:
        run_tests()
    alterados = apply_version(versao)
    print('versão atualizada em: %s' % ', '.join(alterados))

    git('add', VERSION_PY, ISS)
    git('commit', '-m', 'chore: versão %s' % versao)
    git('tag', '-a', tag, '-m', 'PowerMonitor Pro %s' % versao)
    git_push(['push', 'origin', 'HEAD:main'], token)
    git_push(['push', 'origin', tag], token)
    sha = git('rev-parse', 'HEAD')

    print('aguardando o CI da tag %s…' % tag)
    api.await_workflow(sha, tag, timeout=args.ci_timeout)

    releases = api.releases()
    release = next((r for r in releases if r.get('tag_name') == tag), None)
    if not release:
        raise SystemExit('o workflow terminou mas não criou o release %s' % tag)
    assets = [(a['name'], a.get('size') or 0) for a in release.get('assets', [])]
    if not assets:
        raise SystemExit('o release %s foi criado sem arquivos anexados' % tag)

    notas = build_notes(versao, commits, assets=assets, extra=extra, anterior=anterior)
    api.patch_release(release['id'], {'name': 'PowerMonitor Pro %s' % versao,
                                     'body': notas, 'make_latest': 'true'})
    print('notas escritas no release %s' % tag)

    for antigo in remover:
        api.delete_release(antigo['id'], antigo['tag_name'])
        api.delete_tag(antigo['tag_name'])
        # Sem isso a tag antiga ficava só no clone local, apontando para um
        # release que não existe mais no GitHub.
        local = delete_local_tag(antigo['tag_name'])
        print('removido: release e tag remota %s%s'
              % (antigo['tag_name'], ' (e tag local)' if local else ''))

    restantes = api.releases()
    tags = api.tags()
    if [r.get('tag_name') for r in restantes] != [tag] or tags != [tag]:
        raise SystemExit('esperava só %s; releases=%s tags=%s'
                         % (tag, [r.get('tag_name') for r in restantes], tags))
    print('publicado: %s — %s' % (tag, ', '.join(nome for nome, _ in assets)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
