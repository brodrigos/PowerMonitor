"""
PowerMonitor Pro - serviço do Windows

O serviço roda exatamente o que `python main.py --web` roda: o servidor HTTP
com o dashboard, a API e o coletor de potência em background. Não há interface
gráfica (o Tkinter não funciona dentro do serviço, que não tem sessão de
usuário); a interface gráfica continua no executável normal.

Uso, num prompt **como Administrador**, na pasta do executável:

    PowerMonitorService.exe install                 # início automático
    PowerMonitorService.exe install --host 0.0.0.0  # acessível na rede
    PowerMonitorService.exe install --port 8080 --startup manual
    PowerMonitorService.exe start
    PowerMonitorService.exe status
    PowerMonitorService.exe stop
    PowerMonitorService.exe remove
    PowerMonitorService.exe debug                   # primeiro plano (Ctrl+C)

Host e porta ficam em `data/config.json`, na chave `web`; as variáveis de
ambiente `POWERMONITOR_HOST` e `POWERMONITOR_PORT` têm precedência. Sem nada
disso o serviço escuta em `0.0.0.0:9090`: o dashboard atende outro PC na mesma
rede e pelo Tailscale. `--host 127.0.0.1` restringe a esta máquina.

Detalhe do pywin32 que já mordeu: `HandleCommandLine` usa `getopt` sem modo GNU,
então as opções (`--startup`, `--wait`) precisam vir **antes** do comando —
`service_windows.py --startup auto install`, não `install --startup auto`.
Este módulo já monta a linha nessa ordem.
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import logging.handlers
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

SERVICE_NAME = 'PowerMonitorService'
SERVICE_DISPLAY_NAME = 'PowerMonitor Pro'
SERVICE_DESCRIPTION = ('Dashboard de consumo eletrico do PC: serve o dashboard e a '
                       'API HTTP em http://localhost:9090 e, na rede, pelo IP da '
                       'maquina (host e porta em data/config.json).')
SERVICE_COMMANDS = ('stop', 'restart', 'remove', 'debug')
ADMIN_COMMANDS = ('install', 'start', 'stop', 'restart', 'remove')
START_TIMEOUT_SECONDS = 30
STOP_TIMEOUT_SECONDS = 20

try:  # pywin32 só existe no Windows
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil

    HAS_PYWIN32 = True
except ImportError:  # prazo: o caminho sem pywin32 só roda fora do Windows
    HAS_PYWIN32 = False


def is_admin():
    """True quando o processo está elevado (UAC)."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def web_settings():
    """Host, porta e verbose do servidor, com precedência para o ambiente."""
    from modules.config_store import load_config

    web = load_config().get('web') or {}
    host = os.environ.get('POWERMONITOR_HOST') or web.get('host') or '0.0.0.0'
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


def _log_event(level, message):
    """Escreve no Event Log sem derrubar o serviço se a origem não existir.

    `servicemanager.Log*Msg` pode falhar (ou até derrubar o interpretador em
    versões com bug no pywin32); o arquivo de log é a fonte de verdade.
    """
    try:
        {'info': servicemanager.LogInfoMsg,
         'error': servicemanager.LogErrorMsg}[level](message)
    except Exception:  # pragma: no cover - observável só no Windows
        pass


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
            _log_event('info', f'{SERVICE_NAME}: iniciando em {host}:{port}')
            logger.info('serviço iniciando em %s:%s', host, port)
            try:
                from server import PowerMonitorServer

                self.server = PowerMonitorServer(host, port, verbose=verbose).start()
                logger.info('dashboard disponível em http://%s:%s', host, port)
                _log_event('info', f'{SERVICE_NAME}: dashboard em http://{host}:{port}')
                while not self._stop_requested:
                    if win32event.WaitForSingleObject(
                            self.hWaitStop, 1000) == win32event.WAIT_OBJECT_0:
                        break
            except Exception:
                logger.exception('falha ao iniciar o servidor')
                _log_event('error',
                           f'{SERVICE_NAME}: falha ao iniciar (veja data/logs/service.log)')
                raise
            finally:
                if self.server is not None:
                    self.server.stop()
                logger.info('serviço encerrado')
                _log_event('info', f'{SERVICE_NAME}: encerrado')


def dispatch_as_service():
    """Executado pelo SCM quando o .exe congelado é chamado sem argumentos.

    Sem isso o processo apenas imprime o uso e termina, e o Windows reporta
    "o serviço iniciou e parou" mesmo com o serviço instalado corretamente.
    """
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(PowerMonitorWindowsService)
    servicemanager.StartServiceCtrlDispatcher()


def _usage():
    return (
        f'{SERVICE_DISPLAY_NAME} - serviço do Windows\n\n'
        '  install [--host H] [--port P] [--startup auto|manual|disabled]\n'
        '  start | stop | restart | remove | debug | status\n\n'
        'Exemplos:\n'
        '  PowerMonitorService.exe install\n'
        '  PowerMonitorService.exe install --host 0.0.0.0 --port 8080\n'
        '  PowerMonitorService.exe status\n\n'
        'install/start/stop/remove exigem um prompt como Administrador.\n'
        'Opcional: POWERMONITOR_HOST / POWERMONITOR_PORT no ambiente do serviço\n'
        'têm precedência sobre data/config.json.'
    )


def _admin_hint():
    return ('\n[ERRO] Esta ação precisa de Administrador.\n'
            '       Abra o Terminal/PowerShell como Administrador e repita o comando,\n'
            '       ou clique com o botão direito em instalar.bat -> "Executar como administrador".')


def _service_state():
    """Estado do serviço, ou None quando não instalado/sem acesso."""
    try:
        return win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1]
    except Exception:
        return None


def _service_status():
    """Mostra o estado e devolve 0 só quando o serviço está em execução.

    O instalador usa esse código para não anunciar "instalado" quando o
    serviço foi criado mas morreu ao iniciar (porta ocupada, import etc.).
    """
    state = _service_state()
    if state is None:
        print(f'{SERVICE_NAME}: não instalado ou inacessível')
        return 1
    states = {
        win32service.SERVICE_RUNNING: 'em execução',
        win32service.SERVICE_STOPPED: 'parado',
        win32service.SERVICE_PAUSED: 'pausado',
        win32service.SERVICE_START_PENDING: 'iniciando',
        win32service.SERVICE_STOP_PENDING: 'parando',
    }
    print(f'{SERVICE_NAME}: {states.get(state, f"estado {state}")}')
    return 0 if state == win32service.SERVICE_RUNNING else 1


def _start():
    """Inicia o serviço tratando "já em execução" como sucesso."""
    state = _service_state()
    if state is None:
        print(f'{SERVICE_NAME}: não instalado. Rode "install" primeiro.')
        return 1
    if state == win32service.SERVICE_RUNNING:
        print(f'{SERVICE_NAME}: já está em execução')
        return 0
    code = _run(['--wait', str(START_TIMEOUT_SECONDS), 'start'])
    if code and _service_state() == win32service.SERVICE_RUNNING:
        # Em máquina lenta o --wait pode estourar depois de o SCM já ter
        # iniciado o serviço; o estado real manda mais que o timeout.
        print(f'{SERVICE_NAME}: em execução (o --wait estourou, mas o serviço subiu)')
        return 0
    return code


def _run(command_arguments):
    """Delega ao pywin32 e devolve o código de erro dele.

    O pywin32 lê opções com `getopt` sem modo GNU, então os argumentos passados
    aqui precisam ter as opções ANTES do comando.
    """
    argv = [sys.argv[0]] + list(command_arguments)
    try:
        code = win32serviceutil.HandleCommandLine(
            PowerMonitorWindowsService, argv=argv)
    except SystemExit as exc:  # usage() e afins terminam com SystemExit
        exit_code = exc.code
        if exit_code is None:
            return 0
        return exit_code if isinstance(exit_code, int) else 1
    except Exception as exc:  # pywintypes.error, OSError...
        print(f'[ERRO] {exc}')
        return 1
    return code or 0


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)

    if not HAS_PYWIN32:
        print('[ERRO] Este serviço só funciona no Windows e precisa do pywin32.\n'
              '       No Windows: pip install -r requirements-windows.txt\n'
              '       Fora dele, use: python main.py --web')
        return 1

    if not arguments:
        # Sem argumentos pode ser o SCM iniciando o executável congelado.
        if getattr(sys, 'frozen', False):
            try:
                dispatch_as_service()
                return 0
            except Exception as exc:
                print(f'[ERRO] Falha ao iniciar como serviço: {exc}')
                print('       Este executável é um serviço; instale com "install".\n')
        print(_usage())
        return 1

    action, rest = arguments[0], arguments[1:]

    if action in ('-h', '--help', 'help'):
        print(_usage())
        return 0

    if action == 'install':
        parser = argparse.ArgumentParser(prog=f'{SERVICE_NAME} install')
        parser.add_argument('--host', help='interface de escuta (padrão: 0.0.0.0, aceita a rede; '
                                           '127.0.0.1 só esta maquina)')
        parser.add_argument('--port', type=int, help='porta (padrão: 9090)')
        parser.add_argument('--startup', default='auto',
                            choices=('auto', 'manual', 'disabled'),
                            help='tipo de inicialização no Windows (padrão: auto)')
        options = parser.parse_args(rest)
        if not is_admin():
            print(_admin_hint())
            return 1
        store_web_settings(options.host, options.port)
        if '\\users\\' in (sys.executable or '').lower():
            print('[AVISO] O Python em uso fica no perfil do usuário e o serviço roda\n'
                  '        como LocalSystem. Se ele não iniciar, instale o Python para\n'
                  '        todos os usuários ou use o instalador .exe.')
        if _service_state() is not None:
            # Atualização: o serviço já aponta para este executável (mesmo
            # caminho), então reinstalar só geraria ERROR_SERVICE_EXISTS.
            print(f'{SERVICE_NAME}: já instalado (atualizando o executável)')
            return 0
        # opções antes do comando: exigência do getopt usado pelo pywin32
        return _run(['--startup', options.startup, 'install'])

    if action == 'start':
        if not is_admin():
            print(_admin_hint())
            return 1
        return _start()

    if action == 'status':
        return _service_status()

    if action in SERVICE_COMMANDS:
        if not is_admin():
            print(_admin_hint())
            return 1
        if action == 'stop':
            # Sem esperar, o processo pode continuar vivo e um `remove` logo
            # depois falha (o desinstalador apaga os arquivos em seguida).
            return _run(['--wait', str(STOP_TIMEOUT_SECONDS), 'stop'])
        return _run([action])

    print(f'Comando desconhecido: {action}\n')
    print(_usage())
    return 1


if __name__ == '__main__':
    sys.exit(main())
