"""
PowerMonitor Pro - serviço do Windows

O serviço roda exatamente o que `python main.py --web` roda: o servidor HTTP
com o dashboard, a API e o coletor de potência em background. Não há interface
gráfica (o Tkinter não funciona dentro do serviço, que não tem sessão de
usuário); a interface gráfica continua no executável normal.

Uso, num prompt **como Administrador**, na pasta do executável:

    PowerMonitorService.exe install                    # início automático
    PowerMonitorService.exe install --host 0.0.0.0     # acessível na rede
    PowerMonitorService.exe install --port 8080 --startup demand
    PowerMonitorService.exe start
    PowerMonitorService.exe stop
    PowerMonitorService.exe remove
    PowerMonitorService.exe debug                      # primeiro plano (Ctrl+C)

Host e porta ficam em `data/config.json`, na chave `web`; as variáveis de
ambiente `POWERMONITOR_HOST` e `POWERMONITOR_PORT` têm precedência. Sem nada
disso o serviço escuta em `127.0.0.1:9090`, ou seja, só nesta máquina.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

SERVICE_NAME = 'PowerMonitorService'
SERVICE_DISPLAY_NAME = 'PowerMonitor Pro'
SERVICE_DESCRIPTION = ('Dashboard de consumo eletrico do PC: serve o dashboard e a '
                       'API HTTP em http://127.0.0.1:9090 '
                       '(host e porta em data/config.json).')
SERVICE_COMMANDS = ('install', 'start', 'stop', 'restart', 'remove', 'debug')

try:  # pywin32 só existe no Windows
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil

    HAS_PYWIN32 = True
except ImportError:  # pragma: no cover - o caminho sem pywin32 só roda fora do Windows
    HAS_PYWIN32 = False


def web_settings():
    """Host, porta e verbose do servidor, com precedência para o ambiente."""
    from modules.config_store import load_config

    web = load_config().get('web') or {}
    host = os.environ.get('POWERMONITOR_HOST') or web.get('host') or '127.0.0.1'
    try:
        port = int(os.environ.get('POWERMONITOR_PORT') or web.get('port') or 9090)
    except (TypeError, ValueError):
        port = 9090
    return host, port, bool(web.get('verbose', False))


def store_web_settings(host=None, port=None):
    """Grava host/porta em data/config.json antes de instalar o serviço."""
    if host is None and port is None:
        return
    from modules.config_store import update_config

    web = {}
    if host:
        web['host'] = host
    if port:
        web['port'] = int(port)
    update_config({'web': web})
    print(f'Configuração gravada em data/config.json: web = {web}')


def _logger():
    """Log em arquivo: serviço não tem console para onde escrever."""
    from modules.paths import data_dir

    directory = os.path.join(data_dir(), 'logs')
    os.makedirs(directory, exist_ok=True)
    logger = logging.getLogger('powermonitor.service')
    if not logger.handlers:
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(directory, 'service.log'),
            maxBytes=1_000_000, backupCount=2, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


if HAS_PYWIN32:

    class PowerMonitorWindowsService(win32serviceutil.ServiceFramework):
        _svc_name_ = SERVICE_NAME
        _svc_display_name_ = SERVICE_DISPLAY_NAME
        _svc_description_ = SERVICE_DESCRIPTION

        def __init__(self, args):
            win32serviceutil.ServiceFramework.__init__(self, args)
            self.hWaitStop = win32event.CreateEvent(None, 0, 0, None)
            self.server = None
            self._stop_requested = False

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            self._stop_requested = True
            win32event.SetEvent(self.hWaitStop)

        def SvcDoRun(self):
            logger = _logger()
            host, port, verbose = web_settings()
            servicemanager.LogInfoMsg(f'{SERVICE_NAME}: iniciando em {host}:{port}')
            logger.info('serviço iniciando em %s:%s', host, port)
            try:
                from server import PowerMonitorServer

                self.server = PowerMonitorServer(host, port, verbose=verbose).start()
                logger.info('dashboard disponível em http://%s:%s', host, port)
                servicemanager.LogInfoMsg(
                    f'{SERVICE_NAME}: dashboard em http://{host}:{port}')
                while not self._stop_requested:
                    if win32event.WaitForSingleObject(
                            self.hWaitStop, 1000) == win32event.WAIT_OBJECT_0:
                        break
            except Exception:
                logger.exception('falha ao iniciar o servidor')
                servicemanager.LogErrorMsg(
                    f'{SERVICE_NAME}: falha ao iniciar (veja data/logs/service.log)')
                raise
            finally:
                if self.server is not None:
                    self.server.stop()
                logger.info('serviço encerrado')
                servicemanager.LogInfoMsg(f'{SERVICE_NAME}: encerrado')


def _usage():
    return (
        f'{SERVICE_DISPLAY_NAME} - serviço do Windows\n\n'
        '  install [--host H] [--port P] [--startup auto|demand|disabled]\n'
        '  start | stop | restart | remove | debug\n\n'
        'Exemplos:\n'
        '  PowerMonitorService.exe install\n'
        '  PowerMonitorService.exe install --host 0.0.0.0 --port 8080\n'
        '  PowerMonitorService.exe start\n\n'
        'Opcional: POWERMONITOR_HOST / POWERMONITOR_PORT no ambiente do serviço\n'
        'têm precedência sobre data/config.json.'
    )


def _run(command_arguments):
    """Delega para o pywin32 (install/start/stop/remove/debug)."""
    try:
        win32serviceutil.HandleCommandLine(
            PowerMonitorWindowsService, argv=[sys.argv[0]] + list(command_arguments))
    except SystemExit as exc:  # o pywin32 termina com SystemExit
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1
    return 0


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] in ('-h', '--help'):
        print(_usage())
        return 0 if arguments else 1

    action, rest = arguments[0], arguments[1:]

    if not HAS_PYWIN32:
        print('[ERRO] Este serviço só funciona no Windows e precisa do pywin32.\n'
              '       No Windows: pip install -r requirements-windows.txt\n'
              '       Fora dele, use: python main.py --web')
        return 1

    if action == 'install':
        parser = argparse.ArgumentParser(prog=f'{SERVICE_NAME} install')
        parser.add_argument('--host', help='interface de escuta (padrão: 127.0.0.1)')
        parser.add_argument('--port', type=int, help='porta (padrão: 9090)')
        parser.add_argument('--startup', default='auto',
                            choices=('auto', 'demand', 'disabled'),
                            help='tipo de inicialização no Windows (padrão: auto)')
        options = parser.parse_args(rest)
        store_web_settings(options.host, options.port)
        return _run(['install', '--startup', options.startup])

    if action in SERVICE_COMMANDS:
        return _run([action])

    print(f'Comando desconhecido: {action}\n')
    print(_usage())
    return 1


if __name__ == '__main__':
    sys.exit(main())
