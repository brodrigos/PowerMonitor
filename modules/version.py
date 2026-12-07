"""
PowerMonitor - Versão do programa

Fonte única: esta constante. O instalador (`installer/PowerMonitor.iss`) declara
a mesma versão em `#define AppVersion`, e um teste garante que as duas não
divirjam; o `--version`, o `GET /api/info` e o nome do ZIP saem daqui.
"""

__version__ = '1.0.18'


def version_string():
    return f'PowerMonitor Pro {__version__}'
