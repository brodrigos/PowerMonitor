"""
PowerMonitor - Caminhos de dados e recursos

Rodando do código-fonte, `__file__` aponta para o repositório. Num executável
do PyInstaller, `__file__` cai dentro da pasta temporária (`sys._MEIPASS`), que
é apagada ao fechar o programa: histórico, configuração e logs gravados lá se
perdem, e o `index.html` embutido fica em outro lugar.

Aqui a separação fica explícita:

- `app_dir()`      -> pasta gravável (ao lado do .exe, ou a raiz do projeto);
- `resource_dir()` -> pasta de arquivos embutidos somente leitura (index.html);
- `data_dir()`     -> `data/` na pasta gravável.
"""

from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_frozen():
    """True quando o código está empacotado (PyInstaller, cx_Freeze, ...)."""
    return bool(getattr(sys, 'frozen', False))


def app_dir():
    """Pasta gravável: a do executável quando congelado, senão a do projeto."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return PROJECT_ROOT


def resource_dir():
    """Pasta onde estão os arquivos embutidos somente leitura."""
    bundled = getattr(sys, '_MEIPASS', None)
    if bundled:
        return bundled
    return PROJECT_ROOT


def data_dir():
    r"""Pasta de dados persistentes (não cria o diretório; quem grava cria).

    `POWERMONITOR_DATA_DIR` permite apontar a interface e o serviço para a
    mesma pasta: o instalador do Windows usa isso para que TDP, calibração e
    histórico configurados na GUI valham também para o serviço, que fica numa
    subpasta (`{app}\service`) e sem isso gravaria em outro lugar.
    """
    override = os.environ.get('POWERMONITOR_DATA_DIR')
    if override:
        return override
    marcador = _data_dir_marker()
    if marcador:
        return marcador
    return os.path.join(app_dir(), 'data')


def _data_dir_marker():
    r"""Lê `data_dir.txt` (gravado pelo instalador) ao lado do executável.

    O serviço do Windows fica em `{app}\service`, mas deve usar o mesmo
    `{app}\data` da interface. O instalador escreve essa pasta neste arquivo
    [dados]/pasta=..., e a ausência do arquivo mantém o padrão (instalação
    portátil, código-fonte).
    """
    caminho = os.path.join(app_dir(), 'data_dir.txt')
    try:
        with open(caminho, 'r', encoding='utf-8') as handle:
            for linha in handle:
                if linha.strip().lower().startswith('pasta='):
                    return linha.split('=', 1)[1].strip().strip('"') or None
    except OSError:
        return None
    return None


def data_file(name):
    """Caminho de um arquivo dentro de `data/`."""
    return os.path.join(data_dir(), name)
