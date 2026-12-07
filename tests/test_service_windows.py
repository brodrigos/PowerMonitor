"""
Testes do serviço do Windows sem pywin32.

O pywin32 só existe no Windows, então aqui os módulos `win32*` são substituídos
por stubs. O que interessa testar é o contrato com o pywin32:

- `HandleCommandLine` usa getopt sem modo GNU, então opções precisam vir ANTES
  do comando (`--startup auto install`); passar `install --startup auto` faz o
  pywin32 imprimir o uso e sair sem instalar nada — foi o bug do instalador;
- código de erro do pywin32 tem que chegar ao chamador (o .bat decide por ele);
- instalar/remover/iniciar exige Administrador, com mensagem clara;
- executável congelado iniciado pelo SCM (sem argumentos) despacha o serviço.
"""

import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICE_FILE = PROJECT_ROOT / 'service_windows.py'


class FakeFramework:
    def __init__(self, args=None):
        self.args = args


def make_stubs(handler, status=(0, 4), status_error=None):
    """Cria os módulos win32* falsos e devolve o registro de chamadas."""
    calls = {'argv': [], 'dispatch': []}

    win32service = types.ModuleType('win32service')
    win32service.SERVICE_STOPPED = 1
    win32service.SERVICE_START_PENDING = 2
    win32service.SERVICE_STOP_PENDING = 3
    win32service.SERVICE_RUNNING = 4
    win32service.SERVICE_PAUSED = 7

    win32event = types.ModuleType('win32event')
    win32event.WAIT_OBJECT_0 = 0
    win32event.CreateEvent = lambda *args, **kwargs: object()
    win32event.SetEvent = lambda event: None
    win32event.WaitForSingleObject = lambda event, timeout: 0

    servicemanager = types.ModuleType('servicemanager')
    servicemanager.LogInfoMsg = lambda message: None
    servicemanager.LogErrorMsg = lambda message: None
    servicemanager.Initialize = lambda: calls['dispatch'].append('Initialize')
    servicemanager.PrepareToHostSingle = lambda cls: calls['dispatch'].append('PrepareToHostSingle')
    servicemanager.StartServiceCtrlDispatcher = lambda: calls['dispatch'].append('StartServiceCtrlDispatcher')

    def query(name):
        if status_error is not None:
            raise status_error
        return status

    win32serviceutil = types.ModuleType('win32serviceutil')
    win32serviceutil.ServiceFramework = FakeFramework
    win32serviceutil.QueryServiceStatus = query

    def fake_handle(cls, serviceClassString=None, argv=None, **kwargs):
        calls['argv'].append(list(argv or []))
        return handler()

    win32serviceutil.HandleCommandLine = fake_handle

    return {
        'calls': calls,
        'modules': {
            'win32service': win32service,
            'win32event': win32event,
            'servicemanager': servicemanager,
            'win32serviceutil': win32serviceutil,
        },
    }


class ServiceWindowsTests(unittest.TestCase):
    def load_service(self, handler=lambda: 0, status=(0, 1), status_error=None):
        """Importa service_windows.py com stubs de pywin32."""
        stubs = make_stubs(handler, status=status, status_error=status_error)
        replaced = {}
        for name, module in stubs['modules'].items():
            replaced[name] = sys.modules.get(name)
            sys.modules[name] = module
        self.addCleanup(self._restore, replaced)

        spec = importlib.util.spec_from_file_location('service_windows_under_test', SERVICE_FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(module.HAS_PYWIN32)
        return module, stubs['calls']

    @staticmethod
    def _restore(replaced):
        for name, original in replaced.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    def test_install_manda_opcoes_antes_do_comando(self):
        module, calls = self.load_service()
        module.is_admin = lambda: True
        module._service_state = lambda: None      # ainda não instalado
        module.store_web_settings = lambda host, port: calls.setdefault('config', []).append((host, port))

        self.assertEqual(module.main(['install', '--host', '0.0.0.0', '--port', '8080']), 0)

        argv = calls['argv'][0]
        self.assertEqual(argv[0], sys.argv[0])
        self.assertEqual(argv[1:], ['--startup', 'auto', 'install'])
        self.assertEqual(calls['config'], [('0.0.0.0', 8080)])

    def test_start_espera_o_servico_ficar_pronto(self):
        module, calls = self.load_service(status=(0, 1))  # parado
        module.is_admin = lambda: True

        module.main(['start'])

        self.assertEqual(calls['argv'][0][1:],
                         ['--wait', str(module.START_TIMEOUT_SECONDS), 'start'])

    def test_stop_espera_o_servico_encerrar(self):
        module, calls = self.load_service()
        module.is_admin = lambda: True

        module.main(['stop'])

        self.assertEqual(calls['argv'][0][1:],
                         ['--wait', str(module.STOP_TIMEOUT_SECONDS), 'stop'])

    def test_install_com_servico_ja_instalado_nao_reinstala(self):
        # Atualização: o serviço já aponta para este executável; reinstalar
        # geraria ERROR_SERVICE_EXISTS e um falso erro no instalador.
        module, _ = self.load_service()
        module.is_admin = lambda: True
        module._service_state = lambda: 4
        calls = {'argv': []}
        module._run = lambda arguments: calls['argv'].append(arguments) or 7
        module.store_web_settings = lambda host=None, port=None: None

        self.assertEqual(module.main(['install']), 0)
        self.assertEqual(calls['argv'], [])

    def test_start_nao_falha_quando_o_wait_estoura_mas_o_servico_subiu(self):
        # Sequência: parado na checagem inicial, em execução na rechecagem.
        module, _ = self.load_service()
        module.is_admin = lambda: True
        estados = iter([1, 4])  # SERVICE_STOPPED, SERVICE_RUNNING
        module._service_state = lambda: next(estados)
        module._run = lambda arguments: 5  # pywin32 estourou o --wait

        self.assertEqual(module.main(['start']), 0)

    def test_start_com_servico_ja_rodando_nao_e_erro(self):
        module, calls = self.load_service(status=(0, 4))  # em execução
        module.is_admin = lambda: True

        self.assertEqual(module.main(['start']), 0)
        self.assertEqual(calls['argv'], [])

    def test_start_sem_servico_instalado_orienta_instalar(self):
        module, calls = self.load_service(status_error=RuntimeError('não existe'))
        module.is_admin = lambda: True

        self.assertEqual(module.main(['start']), 1)
        self.assertEqual(calls['argv'], [])

    def test_admin_e_exigido_em_todas_as_acoes_de_controle(self):
        module, calls = self.load_service()
        module.is_admin = lambda: False

        for action in ('install', 'start', 'stop', 'restart', 'remove'):
            with self.subTest(action=action):
                self.assertEqual(module.main([action]), 1)
        self.assertEqual(calls['argv'], [])

    def test_sem_admin_nao_chama_o_pywin32(self):
        module, calls = self.load_service()
        module.is_admin = lambda: False

        self.assertEqual(module.main(['install']), 1)
        self.assertEqual(calls['argv'], [])

    def test_codigo_de_erro_do_pywin32_chega_ao_chamador(self):
        module, _ = self.load_service(handler=lambda: 5)
        module.is_admin = lambda: True

        self.assertEqual(module.main(['stop']), 5)

    def test_system_exit_do_pywin32_vira_codigo(self):
        def handler():
            raise SystemExit(2)

        module, _ = self.load_service(handler=handler)
        module.is_admin = lambda: True

        self.assertEqual(module.main(['remove']), 2)

    def test_status_nao_exige_admin(self):
        module, calls = self.load_service(status=(0, 4))
        module.is_admin = lambda: False

        self.assertEqual(module.main(['status']), 0)
        self.assertEqual(calls['argv'], [])

    def test_status_parado_devolve_erro(self):
        # o instalador decide por esse código se anuncia sucesso
        module, _ = self.load_service(status=(0, 1))
        module.is_admin = lambda: False

        self.assertEqual(module.main(['status']), 1)

    def test_status_sem_servico_instalado_devolve_erro(self):
        module, _ = self.load_service(status_error=RuntimeError('não existe'))
        module.is_admin = lambda: False

        self.assertEqual(module.main(['status']), 1)

    def test_comando_desconhecido_falha(self):
        module, calls = self.load_service()

        self.assertEqual(module.main(['foo']), 1)
        self.assertEqual(calls['argv'], [])

    def test_congelado_sem_argumentos_despacha_o_servico(self):
        module, calls = self.load_service()
        sys.frozen = True
        self.addCleanup(sys.__dict__.pop, 'frozen', None)

        self.assertEqual(module.main([]), 0)
        self.assertEqual(calls['dispatch'],
                         ['Initialize', 'PrepareToHostSingle', 'StartServiceCtrlDispatcher'])

    def test_mensagens_do_console_cabem_em_cp1252(self):
        # O console do Windows usa cp1252; um "→" (fora dessa tabela) derrubou
        # o workflow com UnicodeEncodeError antes deste teste existir.
        module, _ = self.load_service()

        for mensagem in (module._usage(), module._admin_hint(),
                        module.SERVICE_DESCRIPTION, module.SERVICE_DISPLAY_NAME):
            with self.subTest(mensagem=mensagem[:40]):
                mensagem.encode('cp1252')

    def test_porta_do_ambiente_tem_precedencia(self):
        module, _ = self.load_service()
        os.environ['POWERMONITOR_PORT'] = '8123'
        self.addCleanup(os.environ.pop, 'POWERMONITOR_PORT', None)

        host, port, verbose = module.web_settings()

        self.assertEqual(port, 8123)
        self.assertEqual(host, '127.0.0.1')
        self.assertFalse(verbose)


if __name__ == '__main__':
    unittest.main()
